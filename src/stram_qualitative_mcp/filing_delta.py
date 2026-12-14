"""Deterministic paragraph-by-paragraph SEC filing delta (10-K / 10-Q).

Compares a company's latest 10-K against the previous 10-K (or latest 10-Q against the
comparable prior-year 10-Q) across Item 1A (Risk Factors) and MD&A using ``SequenceMatcher``.
Zero LLM summarization — exact filing paragraphs only.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any, Final, Literal

from stram_data.data_interface import DataInterface, FilingSectionsQuery, NewsQuery

from stram_qualitative_mcp.data_gateway import DataGateway

FormKind = Literal["10-K", "10-Q"]
ITEMS_BY_FORM: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "10-K": (("1A", "Risk factors"), ("7", "Management's discussion")),
    "10-Q": (("1A", "Risk factors"), ("2", "Management's discussion")),
}
HISTORY_DAYS: Final = 1500
SLICE_CHARS: Final = 8000
MAX_SLICES: Final = 6
MIN_PARAGRAPH: Final = 25
SIMILAR_THRESHOLD: Final = 0.55
MAX_CHANGES: Final = 12
SHOWN_CHARS: Final = 700
SAME_QUARTER_DAYS: Final = 45
NOT_COMPARABLE_FLAGS: Final = frozenset(
    {"not_found", "empty", "incorporated_by_reference", "parser_low_confidence"}
)
CAVEAT: Final = (
    "Compared by code, paragraph by paragraph, from the filings' own text. A reworded "
    "paragraph is shown with both versions; whether a change matters is for the reader to judge."
)


def _paragraphs(text: str) -> list[str]:
    raw = re.split(r"\n\s*\n+", text.strip())
    out: list[str] = []
    for chunk in raw:
        clean = " ".join(chunk.split())
        if len(clean) >= MIN_PARAGRAPH:
            out.append(clean)
    return out


def _pair_replaced(
    old_blk: list[str], new_blk: list[str]
) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    added: list[str] = []
    removed: list[str] = []
    changed: list[dict[str, Any]] = []
    used_new: set[int] = set()
    for o in old_blk:
        best_idx, best_ratio = -1, 0.0
        for idx, n in enumerate(new_blk):
            if idx in used_new:
                continue
            ratio = SequenceMatcher(None, o, n).ratio()
            if ratio > best_ratio:
                best_idx, best_ratio = idx, ratio
        if best_idx >= 0 and best_ratio >= SIMILAR_THRESHOLD:
            used_new.add(best_idx)
            changed.append(
                {
                    "similarity": round(best_ratio, 2),
                    "before": o[:SHOWN_CHARS],
                    "after": new_blk[best_idx][:SHOWN_CHARS],
                }
            )
        else:
            removed.append(o[:SHOWN_CHARS])
    for idx, n in enumerate(new_blk):
        if idx not in used_new:
            added.append(n[:SHOWN_CHARS])
    return added, removed, changed


def _diff_paragraphs(old_text: str, new_text: str) -> dict[str, Any]:
    old_p = _paragraphs(old_text)
    new_p = _paragraphs(new_text)
    matcher = SequenceMatcher(None, old_p, new_p, autojunk=False)
    added: list[str] = []
    removed: list[str] = []
    changed: list[dict[str, Any]] = []
    unchanged = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            unchanged += i2 - i1
        elif tag.startswith("ins"):
            added.extend(p[:SHOWN_CHARS] for p in new_p[j1:j2])
        elif tag == "delete":
            removed.extend(p[:SHOWN_CHARS] for p in old_p[i1:i2])
        elif tag == "replace":
            a, r, c = _pair_replaced(old_p[i1:i2], new_p[j1:j2])
            added.extend(a)
            removed.extend(r)
            changed.extend(c)
    return {
        "unchanged_paragraphs": unchanged,
        "added_count": len(added),
        "removed_count": len(removed),
        "changed_count": len(changed),
        "added": added[:MAX_CHANGES],
        "removed": removed[:MAX_CHANGES],
        "changed": changed[:MAX_CHANGES],
    }


def _read_item_text(
    data: DataInterface, accession: str, item: str
) -> tuple[str | None, tuple[str, ...], bool]:
    parts: list[str] = []
    flags: tuple[str, ...] = ()
    truncated = False
    offset = 0
    for _ in range(MAX_SLICES):
        res = data.get_filing_sections(
            FilingSectionsQuery(
                accessions=(accession,),
                items=(item,),
                include_text=True,
                max_chars=SLICE_CHARS,
                text_offset=offset,
                limit=5,
            )
        )
        if not res.rows:
            return None, ("not_found",), False
        row = res.rows[0]
        flags = tuple(row.quality_flags)
        if NOT_COMPARABLE_FLAGS & set(flags):
            return None, flags, False
        if row.text:
            parts.append(row.text)
        if not row.text_truncated:
            return "".join(parts), flags, False
        offset += SLICE_CHARS
        truncated = True
    return "".join(parts), flags, truncated


async def _read_item_text_async(
    gateway: DataGateway, accession: str, item: str, deadline: float
) -> tuple[str | None, tuple[str, ...], bool]:
    parts: list[str] = []
    flags: tuple[str, ...] = ()
    truncated = False
    offset = 0
    for _ in range(MAX_SLICES):
        res = await gateway.get_filing_sections(
            FilingSectionsQuery(
                accessions=(accession,),
                items=(item,),
                include_text=True,
                max_chars=SLICE_CHARS,
                text_offset=offset,
                limit=5,
            ),
            deadline_seconds=deadline,
        )
        if not res.rows:
            return None, ("not_found",), False
        row = res.rows[0]
        flags = tuple(row.quality_flags)
        if NOT_COMPARABLE_FLAGS & set(flags):
            return None, flags, False
        if row.text:
            parts.append(row.text)
        if not row.text_truncated:
            return "".join(parts), flags, False
        offset += SLICE_CHARS
        truncated = True
    return "".join(parts), flags, truncated


def _pick_pair(rows: list[Any], form: FormKind) -> tuple[Any, Any] | None:
    matching = [row for row in rows if (row.form or "").upper() == form and row.accession_number]
    if len(matching) < 2:  # noqa: PLR2004
        return None
    current = matching[0]
    cur_date = current.published_at.date()
    if form == "10-Q":
        target = cur_date - timedelta(days=365)
        prior = min(matching[1:], key=lambda r: abs((r.published_at.date() - target).days))
        if abs((prior.published_at.date() - target).days) > SAME_QUARTER_DAYS:
            prior = matching[1]
    else:
        prior = matching[1]
    return current, prior


def compute_filing_delta(
    data: DataInterface, *, symbol: str, form: FormKind = "10-K"
) -> dict[str, Any]:
    """Compare a company's latest 10-K or 10-Q against the prior comparable filing."""
    sym = symbol.strip().upper()
    today = datetime.now(UTC).date()
    filings = data.get_news(
        NewsQuery(
            tickers=(sym,),
            providers=("sec",),
            start_date=today - timedelta(days=HISTORY_DAYS),
            end_date=today,
            limit=50,
            order="published_desc",
        )
    )
    pair = _pick_pair(list(filings.rows), form)
    if pair is None:
        return {
            "symbol": sym,
            "form": form,
            "status": "unavailable",
            "reason": f"fewer than two {form} filings found for {sym}",
            "caveat": CAVEAT,
            "sections": [],
        }
    current, prior = pair
    cur_acc, prev_acc = str(current.accession_number), str(prior.accession_number)
    sections_out: list[dict[str, Any]] = []
    for item_code, label in ITEMS_BY_FORM[form]:
        cur_txt, cur_flags, cur_trunc = _read_item_text(data, cur_acc, item_code)
        prev_txt, prev_flags, prev_trunc = _read_item_text(data, prev_acc, item_code)
        if cur_txt is None or prev_txt is None:
            sections_out.append(
                {
                    "item": item_code,
                    "label": label,
                    "comparable": False,
                    "reason": ",".join(sorted(set(cur_flags) | set(prev_flags))) or "not_found",
                }
            )
            continue
        sections_out.append(
            {
                "item": item_code,
                "label": label,
                "comparable": True,
                "truncated": cur_trunc or prev_trunc,
                **_diff_paragraphs(prev_txt, cur_txt),
            }
        )
    return {
        "symbol": sym,
        "form": form,
        "status": "ok",
        "current_accession": cur_acc,
        "current_filed": current.published_at.date().isoformat(),
        "previous_accession": prev_acc,
        "previous_filed": prior.published_at.date().isoformat(),
        "caveat": CAVEAT,
        "sections": sections_out,
    }


async def compute_filing_delta_async(
    gateway: DataGateway, *, symbol: str, form: FormKind = "10-K", deadline: float = 20.0
) -> dict[str, Any]:
    """Async version of ``compute_filing_delta`` backed by ``DataGateway``."""
    sym = symbol.strip().upper()
    today = datetime.now(UTC).date()
    filings = await gateway.get_news(
        NewsQuery(
            tickers=(sym,),
            providers=("sec",),
            start_date=today - timedelta(days=HISTORY_DAYS),
            end_date=today,
            limit=50,
            order="published_desc",
        ),
        deadline_seconds=deadline,
    )
    pair = _pick_pair(list(filings.rows), form)
    if pair is None:
        return {
            "symbol": sym,
            "form": form,
            "status": "unavailable",
            "reason": f"fewer than two {form} filings found for {sym}",
            "caveat": CAVEAT,
            "sections": [],
        }
    current, prior = pair
    cur_acc, prev_acc = str(current.accession_number), str(prior.accession_number)
    sections_out: list[dict[str, Any]] = []
    for item_code, label in ITEMS_BY_FORM[form]:
        cur_txt, cur_flags, cur_trunc = await _read_item_text_async(
            gateway, cur_acc, item_code, deadline
        )
        prev_txt, prev_flags, prev_trunc = await _read_item_text_async(
            gateway, prev_acc, item_code, deadline
        )
        if cur_txt is None or prev_txt is None:
            sections_out.append(
                {
                    "item": item_code,
                    "label": label,
                    "comparable": False,
                    "reason": ",".join(sorted(set(cur_flags) | set(prev_flags))) or "not_found",
                }
            )
            continue
        sections_out.append(
            {
                "item": item_code,
                "label": label,
                "comparable": True,
                "truncated": cur_trunc or prev_trunc,
                **_diff_paragraphs(prev_txt, cur_txt),
            }
        )
    return {
        "symbol": sym,
        "form": form,
        "status": "ok",
        "current_accession": cur_acc,
        "current_filed": current.published_at.date().isoformat(),
        "previous_accession": prev_acc,
        "previous_filed": prior.published_at.date().isoformat(),
        "caveat": CAVEAT,
        "sections": sections_out,
    }
