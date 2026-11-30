"""End-to-end tests for stram_qualitative_mcp running over the HTTP Data Plane."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from stram_data.data_interface import (
    DataInterface,
    KgArrangementItem,
    KgCategoryCohortRow,
    KgCategoryExposureSummary,
    KgExposuresAndArrangementsQuery,
    KgExposuresAndArrangementsResult,
    KgRelatedCompaniesQuery,
    KgRelatedCompaniesResult,
    KgRelatedCompanyLink,
    KgSectorExposureQuery,
    KgSectorExposureResult,
    KgSectorExposureRow,
    KgSupplyChainPath,
    KgSupplyChainPathsQuery,
    KgSupplyChainPathsResult,
    KgSupplyChainStep,
)
from stram_data.service.app import create_app
from stram_data.service.auth import AuthenticationError, Caller

from stram_qualitative_mcp.data_client import DataPlaneClient, DataPlaneSettings
from stram_qualitative_mcp.http_backend import HttpDataBackend

LAKE = Path(__file__).parents[1] / "fixtures/news/parquet"


class _SyntheticKgDataInterface(DataInterface):
    def get_kg_related_companies(self, query: KgRelatedCompaniesQuery) -> KgRelatedCompaniesResult:
        sym = query.symbol.upper()
        return KgRelatedCompaniesResult(
            symbol=sym,
            source="neo4j_kg_v0_6_0",
            own_filing_links=(
                KgRelatedCompanyLink(
                    counterparty="Taiwan Semiconductor Manufacturing",
                    ticker="TSM",
                    relationship_type="EXPERIMENT_SUPPLIES",
                    concept_id="SUPPLY_ARRANGEMENT",
                    signed_weight=0.5,
                    weight_basis="structural_default",
                    filer_ticker=sym,
                    accession="0001045810-26-000021",
                    direction="outbound",
                ),
            ),
            cross_filing_links=(),
            total_links=1,
            basis="synthetic fixture",
        )

    def get_kg_supply_chain_paths(self, query: KgSupplyChainPathsQuery) -> KgSupplyChainPathsResult:
        sym = query.symbol.upper()
        return KgSupplyChainPathsResult(
            symbol=sym,
            max_hops=query.max_hops,
            direction=query.direction,
            source="neo4j_kg_v0_6_0",
            path_count=1,
            paths=(
                KgSupplyChainPath(
                    hops=1,
                    chain=(sym, "TSM"),
                    steps=(
                        KgSupplyChainStep(
                            edge="EXPERIMENT_SUPPLIES",
                            concept="SUPPLY_ARRANGEMENT",
                            weight=0.5,
                            basis="structural_default",
                            filer=sym,
                            accession="0001045810-26-000021",
                        ),
                    ),
                ),
            ),
            basis="synthetic fixture",
        )

    def get_kg_sector_exposure(self, query: KgSectorExposureQuery) -> KgSectorExposureResult:
        return KgSectorExposureResult(
            symbol=query.symbol.upper() if query.symbol else None,
            category=query.category,
            source="neo4j_kg_v0_6_0",
            operates_in_categories=(
                KgCategoryExposureSummary(
                    category_id="chip_manufacturers",
                    category_name="Chip & Semiconductor Manufacturers",
                    exposed_filer_count=10,
                    exposed_filers=("CRWV", "SMCI"),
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
                    operator_tickers=("NVDA", "AMD"),
                ),
            ),
            category_cohort=(
                KgCategoryCohortRow(
                    category_id="chip_manufacturers",
                    category_name="Chip & Semiconductor Manufacturers",
                    operators=("NVDA", "AMD"),
                    exposed_filers=("CRWV", "SMCI"),
                ),
            ),
            basis="synthetic fixture",
        )

    def get_kg_exposures_and_arrangements(
        self, query: KgExposuresAndArrangementsQuery
    ) -> KgExposuresAndArrangementsResult:
        return KgExposuresAndArrangementsResult(
            symbol=query.symbol.upper(),
            include_conditional=query.include_conditional,
            concept_id=query.concept_id,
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
        )


class _StubVerifier:
    def verify(self, token: str) -> Caller:
        if token != "qual-service-token":  # noqa: S105 - test fixture value
            raise AuthenticationError("bad token")
        return Caller(
            subject="qual-mcp",
            scopes=frozenset({"catalog:read", "news:read", "news:text"}),
        )


class _FakeDataPlaneTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self._app = create_app(
            _SyntheticKgDataInterface(LAKE, news_parquet_root=LAKE),
            _StubVerifier(),  # type: ignore[arg-type]
        )
        self._asgi = httpx.ASGITransport(app=self._app)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return httpx.Response(
                200,
                content=json.dumps({"access_token": "qual-service-token", "expires_in": 300}),
            )
        return await self._asgi.handle_async_request(request)


@pytest.mark.asyncio
async def test_http_data_backend_serves_qualitative_and_kg_tools(tmp_path: Path) -> None:
    secret = tmp_path / "data.secret"
    secret.write_text("dummy-client-secret-for-tests", encoding="utf-8")
    client = DataPlaneClient(
        DataPlaneSettings(
            base_url="https://data.test",  # type: ignore[arg-type]
            token_url="https://idp.test/token",  # noqa: S106  # type: ignore[arg-type]
            client_id="qual-mcp",
            client_secret_path=secret,
        ),
        transport=_FakeDataPlaneTransport(),
    )
    backend = HttpDataBackend(client)
    try:
        await backend.start()
        assert backend.ready is True

        cov = await backend.call("qual_describe_coverage", {}, "req-cov", 10.0)
        assert "providers" in cov["data"]

        rc = await backend.call("qual_kg_related_companies", {"symbol": "NVDA"}, "req-rc", 10.0)
        assert rc["data"]["total_links"] == 1
        assert rc["data"]["own_filing_links"][0]["ticker"] == "TSM"

        sp = await backend.call(
            "qual_kg_supply_chain_paths",
            {"symbol": "NVDA", "max_hops": 2, "direction": "both"},
            "req-sp",
            10.0,
        )
        assert sp["data"]["paths"][0]["chain"] == ["NVDA", "TSM"]

        se = await backend.call("qual_kg_sector_exposure", {"symbol": "NVDA"}, "req-se", 10.0)
        assert se["data"]["operates_in_categories"][0]["exposed_filer_count"] == 10

        ea = await backend.call(
            "qual_kg_exposures_and_arrangements", {"symbol": "CRWV"}, "req-ea", 10.0
        )
        assert ea["data"]["items"][0]["counter_party"] == "Blackstone"
    finally:
        await backend.close()
