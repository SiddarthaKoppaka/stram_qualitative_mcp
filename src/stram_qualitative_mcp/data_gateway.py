"""Typed read-only access to the Stram Data Plane: one method per qualitative/KG route."""

from __future__ import annotations

import json
import re
from typing import Any, Final
from urllib.parse import quote

from pydantic import BaseModel, TypeAdapter, ValidationError
from stram_data.data_interface import (
    FilingSectionsQuery,
    FilingSectionsResult,
    InsiderTransactionsQuery,
    InsiderTransactionsResult,
    KgExposuresAndArrangementsQuery,
    KgExposuresAndArrangementsResult,
    KgRelatedCompaniesQuery,
    KgRelatedCompaniesResult,
    KgSectorExposureQuery,
    KgSectorExposureResult,
    KgSupplyChainPathsQuery,
    KgSupplyChainPathsResult,
    NewsCoverage,
    NewsFeedQuery,
    NewsFeedResult,
    NewsQuery,
    NewsResult,
    NewsText,
    NewsTimelineQuery,
    NewsTimelineResult,
    PolicyInfo,
    ShortInterestQuery,
    ShortInterestResult,
)

from stram_qualitative_mcp.data_client import NEWS_TEXT_SCOPE, DataPlaneClient
from stram_qualitative_mcp.errors import ToolUnavailableError

_POLICIES: Final = TypeAdapter(tuple[PolicyInfo, ...])
_INTERFACE_PATTERN: Final = r"Data Interface v(\d+)"
_VERSION_PATTERN: Final = r"^(\d+)\.(\d+)\.(\d+)"


class DataGateway:
    """The qualitative and Knowledge Graph Data Interface served over HTTP."""

    def __init__(self, client: DataPlaneClient) -> None:
        """Serve the routes through ``client``."""
        self._client = client

    async def service_versions(self) -> tuple[str, str]:
        """Return ``(service_version, interface_major)`` from the public OpenAPI document."""
        raw = await self._client.get_public("/v1/openapi.json")
        try:
            document = json.loads(raw)
            info = document["info"]
            version = str(info["version"])
            interface = re.search(_INTERFACE_PATTERN, str(info["description"]))
        except (ValueError, KeyError, TypeError):
            raise ToolUnavailableError from None
        if interface is None or re.match(_VERSION_PATTERN, version) is None:
            raise ToolUnavailableError
        return version, interface.group(1)

    async def describe_availability_policies(
        self, *, deadline_seconds: float
    ) -> tuple[PolicyInfo, ...]:
        """Describe the availability policies in force (GET /v1/policies)."""
        raw = await self._client.get_json("/v1/policies", timeout_seconds=deadline_seconds)
        return _parse(_POLICIES, raw)

    async def get_news_coverage(self, *, deadline_seconds: float) -> NewsCoverage:
        """Describe news coverage and tracked tickers (GET /v1/news/coverage)."""
        raw = await self._client.get_json("/v1/news/coverage", timeout_seconds=deadline_seconds)
        return _parse(NewsCoverage, raw)

    async def get_news(self, query: NewsQuery, *, deadline_seconds: float) -> NewsResult:
        """Query news and filings metadata (POST /v1/news/query)."""
        raw = await self._post("/v1/news/query", query, deadline_seconds)
        return _parse(NewsResult, raw)

    async def get_news_text(self, article_id: str, *, deadline_seconds: float) -> NewsText:
        """Read one article's stored text (GET /v1/news/{article_id}/text)."""
        path = f"/v1/news/{quote(article_id, safe='')}/text"
        raw = await self._client.get_json(
            path, timeout_seconds=deadline_seconds, extra_scope=NEWS_TEXT_SCOPE
        )
        return _parse(NewsText, raw)

    async def get_news_timeline(
        self, query: NewsTimelineQuery, *, deadline_seconds: float
    ) -> NewsTimelineResult:
        """Count daily articles per ticker (POST /v1/news/timeline)."""
        raw = await self._post("/v1/news/timeline", query, deadline_seconds)
        return _parse(NewsTimelineResult, raw)

    async def get_news_feed(
        self, query: NewsFeedQuery, *, deadline_seconds: float
    ) -> NewsFeedResult:
        """Poll news arriving after a cursor (POST /v1/news/feed)."""
        raw = await self._post("/v1/news/feed", query, deadline_seconds)
        return _parse(NewsFeedResult, raw)

    async def get_insider_transactions(
        self, query: InsiderTransactionsQuery, *, deadline_seconds: float
    ) -> InsiderTransactionsResult:
        """Read Form 3/4/5 insider transactions (POST /v1/insiders/transactions)."""
        raw = await self._post("/v1/insiders/transactions", query, deadline_seconds)
        return _parse(InsiderTransactionsResult, raw)

    async def get_filing_sections(
        self, query: FilingSectionsQuery, *, deadline_seconds: float
    ) -> FilingSectionsResult:
        """Read SEC 10-K/10-Q Items (POST /v1/filings/sections)."""
        raw = await self._post("/v1/filings/sections", query, deadline_seconds)
        return _parse(FilingSectionsResult, raw)

    async def get_short_interest(
        self, query: ShortInterestQuery, *, deadline_seconds: float
    ) -> ShortInterestResult:
        """Read FINRA short interest (POST /v1/short-interest)."""
        raw = await self._post("/v1/short-interest", query, deadline_seconds)
        return _parse(ShortInterestResult, raw)

    async def get_kg_related_companies(
        self, query: KgRelatedCompaniesQuery, *, deadline_seconds: float
    ) -> KgRelatedCompaniesResult:
        """Read direct 1-hop related companies (POST /v1/kg/related-companies)."""
        raw = await self._post("/v1/kg/related-companies", query, deadline_seconds)
        return _parse(KgRelatedCompaniesResult, raw)

    async def get_kg_supply_chain_paths(
        self, query: KgSupplyChainPathsQuery, *, deadline_seconds: float
    ) -> KgSupplyChainPathsResult:
        """Traverse 1-to-3 hop dependency paths (POST /v1/kg/supply-chain-paths)."""
        raw = await self._post("/v1/kg/supply-chain-paths", query, deadline_seconds)
        return _parse(KgSupplyChainPathsResult, raw)

    async def get_kg_sector_exposure(
        self, query: KgSectorExposureQuery, *, deadline_seconds: float
    ) -> KgSectorExposureResult:
        """Query sector category exposure hubs (POST /v1/kg/sector-exposure)."""
        raw = await self._post("/v1/kg/sector-exposure", query, deadline_seconds)
        return _parse(KgSectorExposureResult, raw)

    async def get_kg_exposures_and_arrangements(
        self, query: KgExposuresAndArrangementsQuery, *, deadline_seconds: float
    ) -> KgExposuresAndArrangementsResult:
        """Read Item 8 financial arrangements (POST /v1/kg/exposures-and-arrangements)."""
        raw = await self._post("/v1/kg/exposures-and-arrangements", query, deadline_seconds)
        return _parse(KgExposuresAndArrangementsResult, raw)

    async def _post(self, path: str, query: BaseModel, deadline_seconds: float) -> bytes:
        return await self._client.post_json(
            path,
            query.model_dump(mode="json"),
            timeout_seconds=deadline_seconds,
        )


def _parse[T](model: type[T] | TypeAdapter[T], raw: bytes) -> T:
    """Validate an upstream body against the reviewed model."""
    adapter: Any = model if isinstance(model, TypeAdapter) else TypeAdapter(model)
    try:
        parsed: T = adapter.validate_json(raw)
    except ValidationError:
        raise ToolUnavailableError from None
    return parsed
