from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from pydantic import BaseModel
from stram_data.data_interface import (
    KgArrangementItem,
    KgCategoryCohortRow,
    KgCategoryExposureSummary,
    KgExposuresAndArrangementsResult,
    KgRelatedCompaniesResult,
    KgRelatedCompanyLink,
    KgSectorExposureResult,
    KgSectorExposureRow,
    KgSupplyChainPath,
    KgSupplyChainPathsResult,
    KgSupplyChainStep,
)

from stram_qualitative_mcp.tool_adapter import QualToolAdapter
from stram_qualitative_mcp.tool_registry import TOOL_SPECS, exported_definitions

ROOT = Path(__file__).parents[2]


def test_checked_in_tool_definitions_are_current_and_closed() -> None:
    checked_in = json.loads((ROOT / "contracts/tool_schemas.json").read_text())
    assert checked_in == exported_definitions()
    for tool in checked_in["tools"]:
        assert tool["inputSchema"]["additionalProperties"] is False
        assert tool["annotations"] == {
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
            "readOnlyHint": True,
        }
        assert len(tool["schemaHash"]) == 64


def test_every_real_result_round_trips_through_its_output_contract(
    tool_adapter: QualToolAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tool_adapter._data,
        "get_kg_related_companies",
        lambda q: KgRelatedCompaniesResult(
            symbol=q.symbol.upper(),
            source="neo4j_kg_v0_6_0",
            own_filing_links=(
                KgRelatedCompanyLink(
                    counterparty="Taiwan Semiconductor Manufacturing",
                    ticker="TSM",
                    relationship_type="EXPERIMENT_SUPPLIES",
                    concept_id="SUPPLY_ARRANGEMENT",
                    signed_weight=0.5,
                    weight_basis="structural_default",
                    filer_ticker=q.symbol.upper(),
                    accession="0001045810-26-000021",
                    direction="outbound",
                ),
            ),
            cross_filing_links=(),
            total_links=1,
            basis="synthetic fixture",
        ),
    )
    monkeypatch.setattr(
        tool_adapter._data,
        "get_kg_supply_chain_paths",
        lambda q: KgSupplyChainPathsResult(
            symbol=q.symbol.upper(),
            max_hops=q.max_hops,
            direction=q.direction,
            source="neo4j_kg_v0_6_0",
            path_count=1,
            paths=(
                KgSupplyChainPath(
                    hops=1,
                    chain=(q.symbol.upper(), "TSM"),
                    steps=(
                        KgSupplyChainStep(
                            edge="EXPERIMENT_SUPPLIES",
                            concept="SUPPLY_ARRANGEMENT",
                            weight=0.5,
                            basis="structural_default",
                            filer=q.symbol.upper(),
                            accession="0001045810-26-000021",
                        ),
                    ),
                ),
            ),
            basis="synthetic fixture",
        ),
    )
    monkeypatch.setattr(
        tool_adapter._data,
        "get_kg_sector_exposure",
        lambda q: KgSectorExposureResult(
            symbol=q.symbol.upper() if q.symbol else None,
            category=q.category,
            source="neo4j_kg_v0_6_0",
            operates_in_categories=(
                KgCategoryExposureSummary(
                    category_id="chip_manufacturers",
                    category_name="Chip & Semiconductor Manufacturers",
                    exposed_filer_count=1,
                    exposed_filers=("CRWV",),
                ),
            ),
            exposed_to_categories=(
                KgSectorExposureRow(
                    category_id="chip_manufacturers",
                    category_name="Chip & Semiconductor Manufacturers",
                    concept_id="SUPPLIER_CONCENTRATION_OBSERVATION",
                    party_slot="Chip Manufacturers",
                    weight=0.5,
                    accession="0001769628-26-000018",
                    operator_tickers=("NVDA",),
                ),
            ),
            category_cohort=(
                KgCategoryCohortRow(
                    category_id="chip_manufacturers",
                    category_name="Chip & Semiconductor Manufacturers",
                    operators=("NVDA",),
                    exposed_filers=("CRWV",),
                ),
            ),
            basis="synthetic fixture",
        ),
    )
    monkeypatch.setattr(
        tool_adapter._data,
        "get_kg_exposures_and_arrangements",
        lambda q: KgExposuresAndArrangementsResult(
            symbol=q.symbol.upper(),
            include_conditional=q.include_conditional,
            concept_id=q.concept_id,
            source="neo4j_kg_v0_6_0",
            item_count=1,
            items=(
                KgArrangementItem(
                    concept_id="DEBT_OR_CREDIT_FACILITY",
                    assertion_status="factual",
                    claim_text="DDTL credit facility",
                    financial_attributes='{"principal": "$7.6B"}',
                    accession="0001769628-26-000018",
                    doc_type="10-K",
                    filing_date="Item 8",
                    counter_party="Blackstone",
                ),
            ),
            basis="synthetic fixture",
        ),
    )
    examples: dict[str, dict[str, object]] = {
        "qual_describe_coverage": {},
        "qual_search_news": {
            "tickers": ["AAPL"],
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
        },
        "qual_get_filings": {
            "tickers": ["AAPL"],
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
        },
        "qual_get_news_timeline": {
            "tickers": ["AAPL"],
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
        },
        "qual_get_article": {"article_id": str(uuid.uuid5(uuid.NAMESPACE_URL, "held-text"))},
        "qual_get_news_feed": {"tickers": ["AAPL"], "max_age_hours": 168},
        "qual_get_filing_sections": {
            "tickers": ["AAPL", "ZZZZ"],
            "items": ["1A"],
            "include_text": True,
            "limit": 2,
        },
        "qual_get_short_interest": {
            "tickers": ["AAPL", "ZZZZ"],
            "start_date": "2026-09-01",
            "end_date": "2026-10-31",
        },
        "qual_get_insider_transactions": {
            "tickers": ["AAPL", "ZZZZ"],
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
            "include_footnotes": True,
        },
        "qual_kg_related_companies": {"symbol": "NVDA"},
        "qual_kg_supply_chain_paths": {"symbol": "NVDA", "max_hops": 2, "direction": "both"},
        "qual_kg_sector_exposure": {"symbol": "NVDA"},
        "qual_kg_exposures_and_arrangements": {"symbol": "CRWV"},
        "qual_filing_delta": {"symbol": "AAPL", "form": "10-K"},
    }

    for spec in TOOL_SPECS:
        result = tool_adapter.execute(spec.name, examples[spec.name], spec.name)
        serialized = result.model_dump(mode="json")
        validated: BaseModel = spec.output_model.model_validate(serialized)
        assert validated.model_dump(mode="json") == serialized
