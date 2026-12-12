# Changelog

## Unreleased

- Added a bounded five-minute response cache for authenticated Data Plane reads with an explicit `as_of`; live and discovery reads still reach the Data Plane.
- Fix the release after the HTTP Data Plane and KG tools change (#7): the image now installs `httpx`
  (the server imports it directly), and the CI checkout and `tools/prepare_container_dependency.sh` use
  the same `stram_data` commit as `pyproject.toml` (`59c2930`, still version 1.16.0, which adds the KG
  Data Interface types); the image was built from the older `f4396f5` wheel and failed at start.
  `contracts/tool_schemas.json` is regenerated in `export_schema`'s layout; no tool hash changes.
- Move the image's Debian snapshot to 2026-11-30 for fixed libpam (CVE-2025-6020), libzstd and zlib
  packages that the vulnerability gate reported as HIGH.
- `qual_search_news` gains optional `order` (`published_desc`, the default and today's behaviour,
  `published_asc`, or `copies_desc`, which needs `collapse_stories`) and `after`, and its result gains
  `next_cursor` (set only when `truncated`; send it back as `after` with the same request). Each order is
  total, so paging neither skips nor repeats rows when timestamps tie, and `as_of` holds on every page.
  The 100-row cap per call is unchanged. Moves the pin to `stram_data` 1.16.0, which adds
  `NewsQuery.order`/`after` and `NewsResult.next_cursor`; the lake needs nothing new. The schema hash of
  `qual_search_news` changes (the other tools' hashes do not), so STRAM's pinned copy of
  `contracts/tool_schemas.json` must be updated together with this release. The pin is the merged
  `stram_data` commit `f4396f5`.
- Move the image's Debian snapshot to 2026-11-24: the 2026-11-15 security index expired on 2026-11-22, so
  the image no longer built.
- Add `qual_get_short_interest` (`qual:read`): FINRA short interest by settlement date for up to 25
  tickers (default window the last 120 days, at most 800, `limit` 1 to 500, default 50). Rows are numbers
  and dates plus FINRA's `issue_name` (hidden characters removed); `published_estimated` says when a
  figure became public (an estimate, settlement plus 8 days). A ticker with no row is named in
  `warnings`, and a dataset that was never built is `unavailable`. Moves the pin to `stram_data` 1.14.0
  at `830e1fe`, which adds `get_short_interest`; the lake must hold the `short_interest` dataset. Existing
  tool contracts and schema hashes are unchanged (the schema file only gains lines).
- Add `qual_get_filing_sections` (`qual:read`): the Items of 10-K and 10-Q filings by filing date, for
  tickers and/or accession numbers, with size and quality flags on every row. Text comes only with
  `include_text`, as a slice from an `offset` (at most 8,000 characters), so a long Item is read by
  stepping the offset while `has_more` is true. A missing Item is a row flagged `not_found`, a ticker
  that was never collected is listed in `not_collected`, and a dataset that was never built is
  `unavailable`. Moves the pin to `stram_data` 1.13.0 at `bd08a7e`, which adds
  `get_filing_sections`; the lake must hold the `filing_section` dataset. Existing tool contracts and
  schema hashes are unchanged (the schema file only gains lines).
- News cards (`qual_search_news`, `qual_get_article`, `qual_get_news_feed`)
  gain `source_url`: the publisher's own page when known, else null. About 99.7% of Finnhub news
  carries only a `finnhub.io` forwarding link in `url`; the page the body fetcher reached is stored in
  the row's metadata and is now returned. Pin `stram_data` 1.12.0 at `71a797d` (adds the field to the
  Data Interface; same package version). The schema hashes of those three tools change, so
  STRAM's pinned copy of `contracts/tool_schemas.json` must be updated together with this release.
- Add `qual_get_insider_transactions` (`qual:read`): insider transactions from SEC Forms 3, 4 and 5 by
  filing date, with each row's SEC source link and a whole-range summary of open-market purchases and
  sales (exact value, split by the filing's Rule 10b5-1 plan box). Footnote text is returned only on
  request. Pin `stram_data` 1.12.0 at `2eaf9ae`, which adds `get_insider_transactions`; the lake must
  hold the `insider_transaction` dataset, or the tool answers `unavailable`. Existing tool contracts
  and schema hashes are unchanged (the schema file only gains lines).
- Move the image's Debian snapshot to 2026-11-15: `libpq5` 15.19 in the 2026-11-12 snapshot has newly
  published high-severity CVEs that the image scan rejects (main has failed that gate since then);
  the new snapshot carries 15.20.
- Upgrade `soupsieve` to 4.1.1 in the lock (transitive, via `stram-data`): 3.0.4 has a newly published
  vulnerability, CVE-2026-126190, that the dependency gate rejects.

- Move the image's Debian snapshot to 2026-11-12: the 2026-11-05 security index had expired, so the
  image no longer built.

- Add `qual_get_news_feed` (`qual:read`): news about 1 to 50 tickers that arrived after a cursor,
  oldest first, for callers that poll. Pin `stram_data` 1.9.0 at `9929740`, which adds the Data
  Interface's `get_news_feed`; the image still needs only `libpq5`, which it already installs.
  Existing tool contracts and schema hashes are unchanged.

- Bound the audit writes an unauthenticated caller can cause. HTTP denials before dispatch (bad token,
  Host or Origin) are recorded one by one for the first 20 in each 60 seconds; the rest are counted and
  written as one `transport_denials_sampled` record with the count in `row_count`. Each record is a
  synchronous hash-chained write, so a flood of bad tokens could stall the server and grow the journal.

- Add an optional `view` (`raw` default, `clean`) to `qual_search_news`, `qual_get_filings` and
  `qual_get_article`. The clean view is lossless: cards as one table holding every field, a count of
  kept ticker links under `min_confidence`, article furniture lines flagged by position without
  rewriting the text, and a plain `explanation` for empty results. Raw output is unchanged; these
  three tools' schema hashes change.

- M7: serve the tools with FastMCP 4.1.6, ported from the Quant MCP. **Client-visible changes:**
  denials are `access_denied` with the message "Access denied."; every error carries
  `_meta["io.stram/error"]` with `code` and `retryable`; `tools/list` shows only the tools a token's
  scopes allow; a caller denied five times in 60 seconds is throttled; request bodies over 1 MiB get
  413. The five tool contracts and schema hashes are unchanged. The hand-wired server is on the
  `old-mcp-archive` branch. Add an online audit `backup` command, the readability lint rules and
  import layers, the image tag `m7` with an `IMAGE` override for rollbacks, and an index check in
  `tools/check_docs.py`. The documentation is reorganized into tutorials, how-to guides, reference and
  explanation.
- M6 preparation: `setup_host.sh` takes a mode. `demo` keeps the loopback demonstration, and `staging`
  uses the shared Keycloak realm, its own audience and a tailnet HTTPS port, after checking from a
  container that the issuer is trusted. Add `deploy/staging.env.example` and `tools/m6_check.py`.
  The script's arguments change: `demo` now comes before the JWKS file.
- M4: `qual_search_news` returns one row per story by default, with `story_id` and `copies`, and the
  timeline gains `stories`. Pin `stram_data` 1.7.0. The worker limit rises to 4 GB, with half for
  DuckDB and 4 threads, which fixes `unavailable` on repeated calls in a long-running worker.
- Rewrite the documentation for first-time readers. Add `tools/dev_server.py`, `tools/try_client.py`
  and `deploy/build_image.sh`, and remove the unused Docker unit and runtime example.
- M3: replace the placeholder with real `qual_describe_coverage`, add `qual_get_news_timeline`, and pin
  `stram_data` 1.6.0.
- M2: add `qual_get_article` and `qual_get_filings`, and pin `stram_data` 1.5.0. Fixtures move to
  `tests/fixtures/news`, and the container mounts the News directory at `/news`, because text sits
  beside Parquet.
- M1: add `qual_search_news`, a synthetic news fixture lake and a `content_trust` envelope field.
  `STRAM_QUAL_MCP_PARQUET_ROOT` now points at the News Parquet root.
- M0: copied from `stram_quant_mcp` at `d191333` and renamed. Quant's ten tools are replaced by one
  placeholder, and the service pins `stram_data` 1.4.1. The worker memory limit defaults to 3 GB.
