"""Authenticated HTTP client for the Stram Data Plane service.

Owns three things and nothing else:
* the service's own ``client_credentials`` token (cached in memory, refreshed before expiry,
  never logged);
* bounded, classified request execution; and
* translation of every failure into a ``QualToolError``.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import httpx
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator

from stram_qualitative_mcp.errors import (
    QualToolError,
    ToolInputError,
    ToolNotFoundError,
    ToolOverloadedError,
    ToolResourceLimitError,
    ToolTimeoutError,
    ToolUnavailableError,
)

TOKEN_REFRESH_MARGIN_SECONDS = 30.0
RESPONSE_CACHE_SECONDS = 300.0
RESPONSE_CACHE_ENTRIES = 64
NEWS_TEXT_SCOPE = "news:text"
TOKEN_REJECTED = frozenset({HTTPStatus.BAD_REQUEST, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN})
_SCOPE_PATTERN = r"[a-z_]+:[a-z_<>]+"


class DataPlaneSettings(BaseModel):
    """Validated, immutable connection settings; the client secret is file-backed."""

    model_config = ConfigDict(extra="forbid", frozen=True, url_preserve_empty_path=True)

    base_url: AnyHttpUrl
    token_url: AnyHttpUrl
    client_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.:\-]+$")
    client_secret_path: Path
    connect_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    read_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    max_response_bytes: int = Field(default=4 * 1024 * 1024, ge=1024, le=16 * 1024 * 1024)
    allow_insecure_http: bool = False
    resource: AnyHttpUrl | None = None
    base_scopes: tuple[str, ...] = Field(default=("catalog:read", "news:read"), max_length=32)

    @field_validator("base_scopes")
    @classmethod
    def _scopes_are_plain(cls, scopes: tuple[str, ...]) -> tuple[str, ...]:
        if any(not re.fullmatch(_SCOPE_PATTERN, scope) for scope in scopes):
            raise ValueError("data scopes must look like name:action")
        return scopes


@dataclass(slots=True)
class _CachedToken:
    value: str
    refresh_at: float


@dataclass(frozen=True, slots=True)
class _Call:
    method: str
    path: str
    body: Mapping[str, object] | None = None
    params: Mapping[str, str | int] | None = None
    timeout_seconds: float | None = None
    extra_scope: str | None = None
    authenticated: bool = True


class TokenProvider:
    """Single-flight ``client_credentials`` token cache, keyed by optional extra scope."""

    def __init__(
        self,
        settings: DataPlaneSettings,
        http: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Fetch tokens with ``http`` using the credentials in ``settings``."""
        self._settings = settings
        self._http = http
        self._clock = clock
        self._tokens: dict[str | None, _CachedToken] = {}
        self._lock = asyncio.Lock()

    async def get(self, extra_scope: str | None = None) -> str:
        """Return a valid bearer token, refreshing it shortly before expiry."""
        cached = self._tokens.get(extra_scope)
        if cached is not None and self._clock() < cached.refresh_at:
            return cached.value
        async with self._lock:
            cached = self._tokens.get(extra_scope)
            if cached is not None and self._clock() < cached.refresh_at:
                return cached.value
            fresh = await self._fetch(extra_scope)
            self._tokens[extra_scope] = fresh
            return fresh.value

    def invalidate(self, extra_scope: str | None = None) -> None:
        """Drop cached token after an upstream 401 so the next call fetches a new one."""
        self._tokens.pop(extra_scope, None)

    async def _fetch(self, extra_scope: str | None) -> _CachedToken:
        secret = self._read_secret()
        form: dict[str, str] = {"grant_type": "client_credentials"}
        scopes = list(self._settings.base_scopes)
        if extra_scope is not None and extra_scope not in scopes:
            scopes.append(extra_scope)
        if scopes:
            form["scope"] = " ".join(scopes)
        if self._settings.resource is not None:
            form["resource"] = str(self._settings.resource)
        try:
            response = await self._http.post(
                str(self._settings.token_url),
                data=form,
                auth=(self._settings.client_id, secret),
                timeout=self._settings.connect_timeout_seconds,
            )
        except httpx.TimeoutException:
            raise ToolTimeoutError from None
        except httpx.HTTPError:
            raise ToolUnavailableError from None
        if response.status_code in TOKEN_REJECTED or response.status_code != HTTPStatus.OK:
            raise ToolUnavailableError
        try:
            payload = response.json()
            token = str(payload["access_token"])
            expires_in = float(payload.get("expires_in", 300))
        except (ValueError, KeyError, TypeError):
            raise ToolUnavailableError from None
        if not token:
            raise ToolUnavailableError
        ttl = max(1.0, expires_in - TOKEN_REFRESH_MARGIN_SECONDS)
        return _CachedToken(value=token, refresh_at=self._clock() + ttl)

    def _read_secret(self) -> str:
        try:
            secret = self._settings.client_secret_path.read_text(encoding="utf-8").strip()
        except OSError:
            raise ToolUnavailableError from None
        if not secret:
            raise ToolUnavailableError
        return secret


class DataPlaneClient:
    """Bounded, authenticated HTTP client for the Stram Data Plane."""

    def __init__(
        self,
        settings: DataPlaneSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Build a client targeting ``settings.base_url``."""
        self._settings = settings
        self._http = httpx.AsyncClient(
            base_url=str(settings.base_url).rstrip("/"),
            timeout=httpx.Timeout(
                connect=settings.connect_timeout_seconds,
                read=settings.read_timeout_seconds,
                write=settings.connect_timeout_seconds,
                pool=settings.connect_timeout_seconds,
            ),
            transport=transport,
            follow_redirects=False,
        )
        self._tokens = TokenProvider(settings, self._http, clock=clock)
        self._clock = clock
        self._response_cache: dict[str, tuple[float, bytes]] = {}
        self._cache_lock = threading.Lock()

    async def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._http.aclose()

    async def get_public(self, path: str, *, timeout_seconds: float | None = None) -> bytes:
        """Fetch an unauthenticated Data Plane document such as /v1/openapi.json."""
        return await self._send(
            _Call("GET", path, timeout_seconds=timeout_seconds, authenticated=False)
        )

    async def get_json(
        self,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        timeout_seconds: float | None = None,
        extra_scope: str | None = None,
    ) -> bytes:
        """Execute an authenticated GET request and return raw JSON bytes."""
        return await self._send(
            _Call(
                "GET",
                path,
                params=params,
                timeout_seconds=timeout_seconds,
                extra_scope=extra_scope,
            )
        )

    async def post_json(
        self,
        path: str,
        body: Mapping[str, object],
        *,
        timeout_seconds: float | None = None,
        extra_scope: str | None = None,
    ) -> bytes:
        """Execute an authenticated POST request with a JSON body."""
        return await self._send(
            _Call(
                "POST",
                path,
                body=body,
                timeout_seconds=timeout_seconds,
                extra_scope=extra_scope,
            )
        )

    async def _send(self, call: _Call) -> bytes:
        headers: dict[str, str] = {"Accept": "application/json"}
        if call.authenticated:
            token = await self._tokens.get(call.extra_scope)
            headers["Authorization"] = f"Bearer {token}"
        cache_key = json.dumps(
            (call.method, call.path, call.body, call.params, call.extra_scope),
            sort_keys=True,
            default=str,
        )
        cacheable = call.authenticated and bool((call.body or call.params or {}).get("as_of"))
        cached = self._cached_response(cache_key) if cacheable else None
        if cached is not None:
            return cached
        response = await self._request(call, headers)
        if call.authenticated and response.status_code == HTTPStatus.UNAUTHORIZED:
            self._tokens.invalidate(call.extra_scope)
            token = await self._tokens.get(call.extra_scope)
            headers["Authorization"] = f"Bearer {token}"
            response = await self._request(call, headers)
        if response.status_code != HTTPStatus.OK:
            raise _classify_status(response.status_code)
        raw = response.content
        if len(raw) > self._settings.max_response_bytes:
            raise ToolResourceLimitError
        if cacheable:
            self._remember_response(cache_key, raw)
        return raw

    def _cached_response(self, key: str) -> bytes | None:
        """Return a fixed-as-of response still inside its five-minute window."""
        with self._cache_lock:
            cached = self._response_cache.get(key)
            return cached[1] if cached and self._clock() < cached[0] else None

    def _remember_response(self, key: str, raw: bytes) -> None:
        """Store a bounded successful response without caching errors or live queries."""
        with self._cache_lock:
            if len(self._response_cache) >= RESPONSE_CACHE_ENTRIES:
                oldest = min(self._response_cache, key=lambda item: self._response_cache[item][0])
                self._response_cache.pop(oldest, None)
            self._response_cache[key] = (self._clock() + RESPONSE_CACHE_SECONDS, raw)

    async def _request(self, call: _Call, headers: dict[str, str]) -> httpx.Response:
        try:
            return await self._http.request(
                call.method,
                call.path,
                headers=headers,
                json=dict(call.body) if call.body is not None else None,
                params=dict(call.params) if call.params is not None else None,
                timeout=call.timeout_seconds or self._settings.read_timeout_seconds,
            )
        except httpx.TimeoutException:
            raise ToolTimeoutError from None
        except httpx.HTTPError:
            raise ToolUnavailableError from None


def _classify_status(status: int) -> QualToolError:
    if status in {HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY}:
        return ToolInputError()
    if status == HTTPStatus.NOT_FOUND:
        return ToolNotFoundError()
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return ToolOverloadedError()
    if status in {HTTPStatus.REQUEST_ENTITY_TOO_LARGE}:
        return ToolResourceLimitError()
    return ToolUnavailableError()
