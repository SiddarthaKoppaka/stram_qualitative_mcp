"""Thin delegation from validated tool contracts to the public Data Interface."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import stram_data
from pydantic import BaseModel, ValidationError
from stram_data.data_interface import (
    INTERFACE_VERSION,
    DataInterface,
    DataUnavailableError,
    FilingSectionsQuery,
    InsiderTransactionsQuery,
    InvalidQueryError,
    KgExposuresAndArrangementsQuery,
    KgRelatedCompaniesQuery,
    KgSectorExposureQuery,
    KgSupplyChainPathsQuery,
    NewsFeedQuery,
    NewsQuery,
    NewsTimelineQuery,
    NotFoundError,
    ShortInterestQuery,
)

from stram_qualitative_mcp.clean_views import clean_article, clean_filings, clean_news_search
from stram_qualitative_mcp.data_gateway import DataGateway
from stram_qualitative_mcp.errors import ToolInputError, ToolNotFoundError, ToolUnavailableError
from stram_qualitative_mcp.filing_delta import compute_filing_delta, compute_filing_delta_async
from stram_qualitative_mcp.tool_models import (
    COVERAGE_LIMITATIONS,
    HISTORY_INGESTED_FROM,
    MAX_SPAN_DAYS,
    TONE_NOTE,
    ArticleData,
    ArticleInput,
    CoverageData,
    FeedCard,
    FilingCard,
    FilingDeltaData,
    FilingDeltaInput,
    FilingsData,
    FilingsInput,
    InsiderCard,
    InsiderTransactionsData,
    InsiderTransactionsInput,
    KgExposuresAndArrangementsInput,
    KgRelatedCompaniesInput,
    KgSectorExposureInput,
    KgSupplyChainPathsInput,
    NewsCard,
    NewsFeedData,
    NewsFeedInput,
    NewsSearchData,
    NewsSearchInput,
    SectionCard,
    SectionsData,
    SectionsInput,
    ShortInterestCard,
    ShortInterestData,
    ShortInterestInput,
    TimelineData,
    TimelineInput,
    TimelineRow,
    short_interest_window,
    text_available,
)
from stram_qualitative_mcp.tool_registry import TOOLS_BY_NAME
from stram_qualitative_mcp.version import __version__


class QualToolAdapter:
    """Execute reviewed tool calls without adding news logic."""

    def __init__(self, data: DataInterface) -> None:
        self._data = data
        descriptions = [
            item.model_dump(mode="json") for item in data.describe_availability_policies()
        ]
        encoded = json.dumps(descriptions, sort_keys=True, separators=(",", ":")).encode()
        self._policy_version = hashlib.sha256(encoded).hexdigest()[:16]

    @property
    def policy_version(self) -> str:
        return self._policy_version

    def execute(self, tool_name: str, arguments: object, request_id: str) -> BaseModel:
        spec = TOOLS_BY_NAME.get(tool_name)
        if spec is None:
            raise ToolInputError from None
        try:
            request = spec.input_model.model_validate(arguments)
            # The view selects the response shape only; the Data Interface never sees it.
            data = self._dispatch(tool_name, request)
            # Warnings come from the raw result, so both views carry the same ones.
            warnings = _warnings(data)
            if isinstance(request, ShortInterestInput) and isinstance(data, ShortInterestData):
                warnings = (*warnings, *_short_interest_warnings(request, data))
            if getattr(request, "view", "raw") == "clean":
                data = _clean(data, request)
            envelope = spec.output_model.model_validate(
                {
                    "tool_version": __version__,
                    "stram_data_version": stram_data.__version__,
                    "interface_version": INTERFACE_VERSION,
                    "policy_version": self._policy_version,
                    "request_id": request_id,
                    "data": data,
                    "warnings": warnings,
                }
            )
        except (ValidationError, InvalidQueryError) as error:
            raise ToolInputError from error
        except NotFoundError as error:
            raise ToolNotFoundError from error
        except DataUnavailableError as error:
            raise ToolUnavailableError from error
        return envelope

    def _dispatch(self, tool_name: str, request: BaseModel) -> BaseModel:
        if tool_name == "qual_describe_coverage":
            return self._coverage()
        handlers: tuple[tuple[type[BaseModel], Callable[[Any], BaseModel]], ...] = (
            (NewsSearchInput, self._search_news),
            (FilingsInput, self._filings),
            (ArticleInput, self._article),
            (TimelineInput, self._timeline),
            (NewsFeedInput, self._feed),
            (InsiderTransactionsInput, self._insiders),
            (SectionsInput, self._sections),
            (ShortInterestInput, self._short_interest),
            (KgRelatedCompaniesInput, self._kg_related_companies),
            (KgSupplyChainPathsInput, self._kg_supply_chain_paths),
            (KgSectorExposureInput, self._kg_sector_exposure),
            (KgExposuresAndArrangementsInput, self._kg_exposures_and_arrangements),
            (FilingDeltaInput, self._filing_delta),
        )
        for kind, handler in handlers:
            if isinstance(request, kind):
                return handler(request)
        raise ToolInputError

    def _feed(self, request: NewsFeedInput) -> NewsFeedData:
        result = self._data.get_news_feed(NewsFeedQuery.model_validate(request.model_dump()))
        return NewsFeedData(
            rows=tuple(FeedCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            next_cursor=result.next_cursor,
            settled_until=result.settled_until,
            availability_note=result.availability_note,
        )

    def _insiders(self, request: InsiderTransactionsInput) -> InsiderTransactionsData:
        result = self._data.get_insider_transactions(
            InsiderTransactionsQuery.model_validate(
                request.model_dump(exclude={"include_footnotes"})
            )
        )
        return InsiderTransactionsData(
            rows=tuple(
                InsiderCard.from_row(row, include_footnotes=request.include_footnotes)
                for row in result.rows
            ),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            summary=result.summary,
            availability_note=result.availability_note,
        )

    def _filing_delta(self, request: FilingDeltaInput) -> FilingDeltaData:
        payload = compute_filing_delta(self._data, symbol=request.symbol, form=request.form)
        return FilingDeltaData.model_validate(payload)

    def _sections(self, request: SectionsInput) -> SectionsData:
        result = self._data.get_filing_sections(
            FilingSectionsQuery(
                tickers=request.tickers,
                accessions=request.accessions,
                start_date=request.start_date,
                end_date=request.end_date,
                forms=request.forms,
                items=request.items,
                include_text=request.include_text,
                max_chars=request.max_chars,
                text_offset=request.offset,
                limit=request.limit,
            )
        )
        return SectionsData(
            rows=tuple(SectionCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            not_collected=result.not_collected,
            availability_note=result.availability_note,
        )

    def _short_interest(self, request: ShortInterestInput) -> ShortInterestData:
        try:
            start, end = short_interest_window(request.start_date, request.end_date, _today())
        except ValueError as error:
            raise ToolInputError from error
        result = self._data.get_short_interest(
            ShortInterestQuery(
                tickers=request.tickers, start_date=start, end_date=end, limit=request.limit
            )
        )
        return ShortInterestData(
            rows=tuple(
                ShortInterestCard.from_row(
                    row, _strip_invisible(row.issue_name) if row.issue_name is not None else None
                )
                for row in result.rows
            ),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            note=result.availability_note,
        )

    def _coverage(self) -> CoverageData:
        coverage = self._data.get_news_coverage()
        return CoverageData(
            providers=coverage.providers,
            tracked_tickers=coverage.tracked_tickers,
            missing_gdelt_slots=coverage.missing_gdelt_slots,
            missing_gdelt_slot_count=coverage.missing_gdelt_slot_count,
            gdelt_window_days=coverage.gdelt_window_days,
            limitations=COVERAGE_LIMITATIONS,
        )

    def _timeline(self, request: TimelineInput) -> TimelineData:
        rows = self._data.get_news_timeline(
            NewsTimelineQuery.model_validate(request.model_dump())
        ).rows
        return TimelineData(
            rows=tuple(
                TimelineRow(
                    ticker=row.ticker,
                    day=row.day,
                    articles=row.articles,
                    stories=row.stories,
                    gdelt_article_tone=row.mean_tone,
                    tone_articles=row.tone_articles,
                )
                for row in rows
            ),
            count=len(rows),
            tone_note=TONE_NOTE,
        )

    def _search_news(self, request: NewsSearchInput) -> NewsSearchData:
        result = self._data.get_news(NewsQuery.model_validate(request.model_dump(exclude={"view"})))
        return NewsSearchData(
            rows=tuple(NewsCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            as_of=result.as_of,
            availability_note=result.availability_note,
            next_cursor=result.next_cursor,
        )

    def _filings(self, request: FilingsInput) -> FilingsData:
        result = self._data.get_news(
            NewsQuery(
                start_date=request.start_date,
                end_date=request.end_date,
                tickers=request.tickers,
                providers=("sec",),
                forms=request.forms,
                limit=request.limit,
            )
        )
        return FilingsData(
            rows=tuple(FilingCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
        )

    def _article(self, request: ArticleInput) -> ArticleData:
        stored = self._data.get_news_text(request.article_id)  # raises for an unknown article
        end = datetime.now(UTC).date() + timedelta(days=1)
        rows = self._data.get_news(
            NewsQuery(
                start_date=end - timedelta(days=MAX_SPAN_DAYS),
                end_date=end,
                article_ids=(request.article_id,),
                include_flagged=True,
                limit=1,
            )
        ).rows
        if not rows:
            raise ToolNotFoundError
        available = text_available(rows[0]) and stored.text is not None
        text = _strip_invisible(stored.text or "") if available else ""
        window = text[request.offset : request.offset + request.max_chars]
        return ArticleData(
            article=NewsCard.from_row(rows[0]),
            text_available=available,
            untrusted_text=window if available else None,
            offset=request.offset,
            total_chars=len(text),
            has_more=request.offset + request.max_chars < len(text),
        )

    def _kg_related_companies(self, request: KgRelatedCompaniesInput) -> BaseModel:
        return self._data.get_kg_related_companies(KgRelatedCompaniesQuery(symbol=request.symbol))

    def _kg_supply_chain_paths(self, request: KgSupplyChainPathsInput) -> BaseModel:
        return self._data.get_kg_supply_chain_paths(
            KgSupplyChainPathsQuery(
                symbol=request.symbol, max_hops=request.max_hops, direction=request.direction
            )
        )

    def _kg_sector_exposure(self, request: KgSectorExposureInput) -> BaseModel:
        return self._data.get_kg_sector_exposure(
            KgSectorExposureQuery(symbol=request.symbol, category=request.category)
        )

    def _kg_exposures_and_arrangements(self, request: KgExposuresAndArrangementsInput) -> BaseModel:
        return self._data.get_kg_exposures_and_arrangements(
            KgExposuresAndArrangementsQuery(
                symbol=request.symbol,
                include_conditional=request.include_conditional,
                concept_id=request.concept_id,
            )
        )


AsyncHandler = Callable[[Any, float], Awaitable[BaseModel]]


class AsyncQualToolAdapter:
    """Execute reviewed qualitative and KG tool calls over the HTTP Data Plane."""

    def __init__(self, gateway: DataGateway, *, policy_version: str, service_version: str) -> None:
        self._gateway = gateway
        self._policy_version = policy_version
        self._service_version = service_version

    @property
    def policy_version(self) -> str:
        return self._policy_version

    async def execute(
        self, tool_name: str, arguments: object, request_id: str, deadline_seconds: float
    ) -> BaseModel:
        """Validate input, call the Data Plane, and wrap the result in its reviewed envelope."""
        spec = TOOLS_BY_NAME.get(tool_name)
        if spec is None:
            raise ToolInputError from None
        try:
            request = spec.input_model.model_validate(arguments)
        except ValidationError as error:
            raise ToolInputError from error
        data = await self._dispatch(tool_name, request, deadline_seconds)
        warnings = _warnings(data)
        if isinstance(request, ShortInterestInput) and isinstance(data, ShortInterestData):
            warnings = (*warnings, *_short_interest_warnings(request, data))
        if getattr(request, "view", "raw") == "clean":
            data = _clean(data, request)
        try:
            return spec.output_model.model_validate(
                {
                    "tool_version": __version__,
                    "stram_data_version": self._service_version,
                    "interface_version": INTERFACE_VERSION,
                    "policy_version": self._policy_version,
                    "request_id": request_id,
                    "data": data,
                    "warnings": warnings,
                }
            )
        except ValidationError as error:
            raise ToolUnavailableError from error

    async def _dispatch(self, tool_name: str, request: BaseModel, deadline: float) -> BaseModel:
        if tool_name == "qual_describe_coverage":
            return await self._coverage(deadline)
        handlers: tuple[tuple[type[BaseModel], AsyncHandler], ...] = (
            (NewsSearchInput, self._search_news),
            (FilingsInput, self._filings),
            (ArticleInput, self._article),
            (TimelineInput, self._timeline),
            (NewsFeedInput, self._feed),
            (InsiderTransactionsInput, self._insiders),
            (SectionsInput, self._sections),
            (ShortInterestInput, self._short_interest),
            (KgRelatedCompaniesInput, self._kg_related_companies),
            (KgSupplyChainPathsInput, self._kg_supply_chain_paths),
            (KgSectorExposureInput, self._kg_sector_exposure),
            (KgExposuresAndArrangementsInput, self._kg_exposures_and_arrangements),
            (FilingDeltaInput, self._filing_delta),
        )
        for kind, handler in handlers:
            if isinstance(request, kind):
                return await handler(request, deadline)
        raise ToolInputError

    async def _coverage(self, deadline: float) -> CoverageData:
        coverage = await self._gateway.get_news_coverage(deadline_seconds=deadline)
        return CoverageData(
            providers=coverage.providers,
            tracked_tickers=coverage.tracked_tickers,
            missing_gdelt_slots=coverage.missing_gdelt_slots,
            missing_gdelt_slot_count=coverage.missing_gdelt_slot_count,
            gdelt_window_days=coverage.gdelt_window_days,
            limitations=COVERAGE_LIMITATIONS,
        )

    async def _search_news(self, request: NewsSearchInput, deadline: float) -> NewsSearchData:
        query = NewsQuery.model_validate(request.model_dump(exclude={"view"}))
        result = await self._gateway.get_news(query, deadline_seconds=deadline)
        return NewsSearchData(
            rows=tuple(NewsCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            as_of=result.as_of,
            availability_note=result.availability_note,
            next_cursor=result.next_cursor,
        )

    async def _filings(self, request: FilingsInput, deadline: float) -> FilingsData:
        result = await self._gateway.get_news(
            NewsQuery(
                start_date=request.start_date,
                end_date=request.end_date,
                tickers=request.tickers,
                providers=("sec",),
                forms=request.forms,
                limit=request.limit,
            ),
            deadline_seconds=deadline,
        )
        return FilingsData(
            rows=tuple(FilingCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
        )

    async def _article(self, request: ArticleInput, deadline: float) -> ArticleData:
        stored = await self._gateway.get_news_text(request.article_id, deadline_seconds=deadline)
        end = datetime.now(UTC).date() + timedelta(days=1)
        rows = (
            await self._gateway.get_news(
                NewsQuery(
                    start_date=end - timedelta(days=MAX_SPAN_DAYS),
                    end_date=end,
                    article_ids=(request.article_id,),
                    include_flagged=True,
                    limit=1,
                ),
                deadline_seconds=deadline,
            )
        ).rows
        if not rows:
            raise ToolNotFoundError
        available = text_available(rows[0]) and stored.text is not None
        text = _strip_invisible(stored.text or "") if available else ""
        window = text[request.offset : request.offset + request.max_chars]
        return ArticleData(
            article=NewsCard.from_row(rows[0]),
            text_available=available,
            untrusted_text=window if available else None,
            offset=request.offset,
            total_chars=len(text),
            has_more=request.offset + request.max_chars < len(text),
        )

    async def _timeline(self, request: TimelineInput, deadline: float) -> TimelineData:
        query = NewsTimelineQuery.model_validate(request.model_dump())
        rows = (await self._gateway.get_news_timeline(query, deadline_seconds=deadline)).rows
        return TimelineData(
            rows=tuple(
                TimelineRow(
                    ticker=row.ticker,
                    day=row.day,
                    articles=row.articles,
                    stories=row.stories,
                    gdelt_article_tone=row.mean_tone,
                    tone_articles=row.tone_articles,
                )
                for row in rows
            ),
            count=len(rows),
            tone_note=TONE_NOTE,
        )

    async def _feed(self, request: NewsFeedInput, deadline: float) -> NewsFeedData:
        query = NewsFeedQuery.model_validate(request.model_dump())
        result = await self._gateway.get_news_feed(query, deadline_seconds=deadline)
        return NewsFeedData(
            rows=tuple(FeedCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            next_cursor=result.next_cursor,
            settled_until=result.settled_until,
            availability_note=result.availability_note,
        )

    async def _insiders(
        self, request: InsiderTransactionsInput, deadline: float
    ) -> InsiderTransactionsData:
        query = InsiderTransactionsQuery.model_validate(
            request.model_dump(exclude={"include_footnotes"})
        )
        result = await self._gateway.get_insider_transactions(query, deadline_seconds=deadline)
        return InsiderTransactionsData(
            rows=tuple(
                InsiderCard.from_row(row, include_footnotes=request.include_footnotes)
                for row in result.rows
            ),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            summary=result.summary,
            availability_note=result.availability_note,
        )

    async def _filing_delta(self, request: FilingDeltaInput, deadline: float) -> FilingDeltaData:
        payload = await compute_filing_delta_async(
            self._gateway, symbol=request.symbol, form=request.form, deadline=deadline
        )
        return FilingDeltaData.model_validate(payload)

    async def _sections(self, request: SectionsInput, deadline: float) -> SectionsData:
        result = await self._gateway.get_filing_sections(
            FilingSectionsQuery(
                tickers=request.tickers,
                accessions=request.accessions,
                start_date=request.start_date,
                end_date=request.end_date,
                forms=request.forms,
                items=request.items,
                include_text=request.include_text,
                max_chars=request.max_chars,
                text_offset=request.offset,
                limit=request.limit,
            ),
            deadline_seconds=deadline,
        )
        return SectionsData(
            rows=tuple(SectionCard.from_row(row) for row in result.rows),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            not_collected=result.not_collected,
            availability_note=result.availability_note,
        )

    async def _short_interest(
        self, request: ShortInterestInput, deadline: float
    ) -> ShortInterestData:
        try:
            start, end = short_interest_window(request.start_date, request.end_date, _today())
        except ValueError as error:
            raise ToolInputError from error
        result = await self._gateway.get_short_interest(
            ShortInterestQuery(
                tickers=request.tickers, start_date=start, end_date=end, limit=request.limit
            ),
            deadline_seconds=deadline,
        )
        return ShortInterestData(
            rows=tuple(
                ShortInterestCard.from_row(
                    row, _strip_invisible(row.issue_name) if row.issue_name is not None else None
                )
                for row in result.rows
            ),
            count=result.count,
            limit=result.limit,
            truncated=result.truncated,
            note=result.availability_note,
        )

    async def _kg_related_companies(
        self, request: KgRelatedCompaniesInput, deadline: float
    ) -> BaseModel:
        return await self._gateway.get_kg_related_companies(
            KgRelatedCompaniesQuery(symbol=request.symbol), deadline_seconds=deadline
        )

    async def _kg_supply_chain_paths(
        self, request: KgSupplyChainPathsInput, deadline: float
    ) -> BaseModel:
        return await self._gateway.get_kg_supply_chain_paths(
            KgSupplyChainPathsQuery(
                symbol=request.symbol, max_hops=request.max_hops, direction=request.direction
            ),
            deadline_seconds=deadline,
        )

    async def _kg_sector_exposure(
        self, request: KgSectorExposureInput, deadline: float
    ) -> BaseModel:
        return await self._gateway.get_kg_sector_exposure(
            KgSectorExposureQuery(symbol=request.symbol, category=request.category),
            deadline_seconds=deadline,
        )

    async def _kg_exposures_and_arrangements(
        self, request: KgExposuresAndArrangementsInput, deadline: float
    ) -> BaseModel:
        return await self._gateway.get_kg_exposures_and_arrangements(
            KgExposuresAndArrangementsQuery(
                symbol=request.symbol,
                include_conditional=request.include_conditional,
                concept_id=request.concept_id,
            ),
            deadline_seconds=deadline,
        )


def _clean(data: BaseModel, request: BaseModel) -> BaseModel:
    """Reshape a raw result into its clean view; values are copied, never rewritten."""
    if isinstance(data, NewsSearchData) and isinstance(request, NewsSearchInput):
        return clean_news_search(data, request.min_confidence)
    if isinstance(data, FilingsData):
        return clean_filings(data)
    if isinstance(data, ArticleData):
        return clean_article(data)
    raise ToolInputError


def _strip_invisible(text: str) -> str:
    """Drop control and format characters. This reduces hidden text; it does not make text safe."""

    return "".join(
        character
        for character in text
        if character in "\n\t" or unicodedata.category(character) not in {"Cc", "Cf", "Cs"}
    )


def _today() -> date:
    return datetime.now(UTC).date()


def _short_interest_warnings(request: ShortInterestInput, data: ShortInterestData) -> list[str]:
    seen = {row.ticker for row in data.rows}
    return [
        f"no short interest figure for {ticker} in this range"
        for ticker in request.tickers
        if ticker not in seen
    ]


def _section_warnings(data: SectionsData) -> list[str]:
    warnings: list[str] = []
    if any(row.has_more for row in data.rows):
        warnings.append(
            "Some text was cut; ask for that Item alone and call again with a larger offset "
            "while has_more is true."
        )
    if data.not_collected:
        warnings.append(
            "Not collected: "
            + ", ".join(data.not_collected)
            + ". No rows for them does not mean they have no filing."
        )
    return warnings


def _warnings(data: BaseModel) -> tuple[str, ...]:
    warnings: list[str] = []
    truncated = getattr(data, "truncated", False)
    if truncated and isinstance(data, NewsFeedData):
        warnings.append("More news is waiting; call again at once with next_cursor.")
    elif truncated and isinstance(data, InsiderTransactionsData):
        warnings.append(
            "More transactions exist than were returned; the summary already covers the whole "
            "range. Narrow the dates, categories or companies to see the rest."
        )
    elif truncated:
        warnings.append("Result is truncated; narrow the date range or filters.")
    if isinstance(data, SectionsData):
        warnings.extend(_section_warnings(data))
    as_of = getattr(data, "as_of", None)
    if as_of is not None and as_of < HISTORY_INGESTED_FROM:
        warnings.append("as_of precedes the ingestion of history, so few items are visible.")
    availability = getattr(data, "availability", None)
    if availability is not None:
        if availability.hindsight_only:
            warnings.append("Result uses ex_post availability and is hindsight-only.")
        warnings.extend(availability.warnings)
        if availability.uncovered:
            warnings.append("Some rows are outside covered availability policies.")
    return tuple(dict.fromkeys(warnings))
