"""Unit tests for deterministic paragraph-by-paragraph SEC filing delta."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from stram_qualitative_mcp.filing_delta import (
    _diff_paragraphs,
    compute_filing_delta,
    compute_filing_delta_async,
)


def _filing(form: str, accession: str, year: int, month: int = 10) -> Any:
    return SimpleNamespace(
        form=form,
        accession_number=accession,
        published_at=datetime(year, month, 15, tzinfo=UTC),
    )


def _section_row(text: str | None, *, flags: tuple[str, ...] = (), truncated: bool = False) -> Any:
    return SimpleNamespace(text=text, quality_flags=flags, text_truncated=truncated)


class _FakeData:
    def __init__(self, filings: list[Any], sections: dict[tuple[str, str], list[Any]]) -> None:
        self._filings = filings
        self._sections = sections

    def get_news(self, _query: Any) -> Any:
        return SimpleNamespace(rows=self._filings)

    def get_filing_sections(self, query: Any) -> Any:
        key = (query.accessions[0], query.items[0])
        return SimpleNamespace(rows=self._sections.get(key, []))


class _FakeGateway:
    def __init__(self, filings: list[Any], sections: dict[tuple[str, str], list[Any]]) -> None:
        self._filings = filings
        self._sections = sections

    async def get_news(self, _query: Any, *, deadline_seconds: float) -> Any:
        del deadline_seconds
        return SimpleNamespace(rows=self._filings)

    async def get_filing_sections(self, query: Any, *, deadline_seconds: float) -> Any:
        del deadline_seconds
        key = (query.accessions[0], query.items[0])
        return SimpleNamespace(rows=self._sections.get(key, []))


def test_diff_paragraphs_detects_added_removed_changed_and_unchanged() -> None:
    old = (
        "This first risk factor paragraph stays completely identical between filings.\n\n"
        "Supply chain disruptions in Asia could materially impact wafer deliveries.\n\n"
        "Legacy litigation over older patent claims was disclosed in prior years."
    )
    new = (
        "This first risk factor paragraph stays completely identical between filings.\n\n"
        "Supply chain disruptions in Asia and Europe could materially impact wafer deliveries.\n\n"
        "Export controls on advanced accelerators represent a new regulatory risk."
    )
    diff = _diff_paragraphs(old, new)
    assert diff["unchanged_paragraphs"] == 1
    assert diff["changed_count"] == 1
    assert diff["added_count"] == 1
    assert diff["removed_count"] == 1


def test_compute_filing_delta_sync_and_10q_and_unavailable() -> None:
    filings = [
        _filing("10-K", "acc-2026", 2026),
        _filing("10-K", "acc-2025", 2025),
    ]
    sections = {
        ("acc-2026", "1A"): [_section_row("New risk factor paragraph with sufficient length.")],
        ("acc-2025", "1A"): [_section_row("Old risk factor paragraph with sufficient length.")],
        ("acc-2026", "7"): [_section_row(None, flags=("incorporated_by_reference",))],
        ("acc-2025", "7"): [_section_row("MD&A text here with enough characters to parse.")],
    }
    res = compute_filing_delta(_FakeData(filings, sections), symbol="NVDA", form="10-K")  # type: ignore[arg-type]
    assert res["status"] == "ok"
    assert res["sections"][0]["comparable"] is True
    assert res["sections"][1]["comparable"] is False

    unavail = compute_filing_delta(_FakeData([filings[0]], sections), symbol="NVDA", form="10-K")  # type: ignore[arg-type]
    assert unavail["status"] == "unavailable"

    q_filings = [
        _filing("10-Q", "q-2026", 2026, 8),
        _filing("10-Q", "q-2026-q1", 2026, 5),
        _filing("10-Q", "q-2025", 2025, 8),
    ]
    q_res = compute_filing_delta(_FakeData(q_filings, {}), symbol="NVDA", form="10-Q")  # type: ignore[arg-type]
    assert q_res["previous_accession"] == "q-2025"


@pytest.mark.asyncio
async def test_compute_filing_delta_async_covers_ok_and_unavailable() -> None:
    filings = [_filing("10-K", "acc-2", 2026), _filing("10-K", "acc-1", 2025)]
    sections = {
        ("acc-2", "1A"): [_section_row("Updated risk factor text with sufficient characters.")],
        ("acc-1", "1A"): [_section_row("Prior risk factor text with sufficient characters.")],
    }
    res = await compute_filing_delta_async(
        _FakeGateway(filings, sections),  # type: ignore[arg-type]
        symbol="AAPL",
        form="10-K",
    )
    assert res["status"] == "ok"
    assert res["sections"][0]["comparable"] is True
    assert res["sections"][1]["comparable"] is False

    unavail = await compute_filing_delta_async(
        _FakeGateway([], {}),  # type: ignore[arg-type]
        symbol="AAPL",
        form="10-K",
    )
    assert unavail["status"] == "unavailable"
