"""Bounded execution of reviewed qualitative and KG tool calls against the Data Plane service."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol

from stram_data.data_interface import INTERFACE_VERSION

from stram_qualitative_mcp.data_client import DataPlaneClient
from stram_qualitative_mcp.data_gateway import DataGateway
from stram_qualitative_mcp.errors import (
    ToolOverloadedError,
    ToolTimeoutError,
    ToolUnavailableError,
)
from stram_qualitative_mcp.tool_adapter import AsyncQualToolAdapter

EXPECTED_INTERFACE_VERSION: Final = INTERFACE_VERSION
STARTUP_TIMEOUT_SECONDS: Final = 15.0
_BREAKER_ERRORS: Final = (ToolUnavailableError, ToolTimeoutError)


class DataBackend(Protocol):
    """Interface shared by QueryWorker and HttpDataBackend."""

    @property
    def ready(self) -> bool:
        """Whether the backend can accept calls."""

    @property
    def policy_version(self) -> str:
        """Hash of the availability policies in force."""

    @property
    def dependency_versions_match(self) -> bool:
        """Whether the Data Plane versions are compatible."""

    async def start(self) -> None:
        """Verify the Data Plane and become ready."""

    async def call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        request_id: str,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Run one tool call and return its JSON envelope."""

    async def close(self, drain_seconds: float = 5.0) -> None:
        """Stop accepting calls and release resources."""


class CircuitBreaker:
    """Opens after consecutive Data Plane failures and sheds load until cooldown passes."""

    def __init__(
        self,
        threshold: int,
        cooldown_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Open after ``threshold`` consecutive failures for ``cooldown_seconds``."""
        self._threshold = threshold
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    def remaining_seconds(self) -> int:
        """Seconds until a probe call is allowed, or 0 if calls may proceed."""
        if self._opened_at is None:
            return 0
        left = self._cooldown - (self._clock() - self._opened_at)
        if left <= 0:
            self._opened_at = None
            self._failures = self._threshold - 1
            return 0
        return max(1, int(left + 0.999))

    def success(self) -> None:
        """Record a healthy Data Plane answer."""
        self._failures = 0
        self._opened_at = None

    def failure(self) -> None:
        """Record a Data Plane failure."""
        self._failures += 1
        if self._failures >= self._threshold:
            self._opened_at = self._clock()


@dataclass(frozen=True, slots=True)
class BackendLimits:
    """Admission and failure-containment bounds for the Data Plane path."""

    max_concurrent: int = 4
    queue_wait_seconds: float = 2.0
    breaker_threshold: int = 5
    breaker_cooldown_seconds: float = 15.0


class HttpDataBackend:
    """Run tool calls through DataGateway with bounded concurrency and hard deadlines."""

    def __init__(
        self,
        client: DataPlaneClient,
        *,
        limits: BackendLimits | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wrap ``client`` with admission control and a circuit breaker."""
        resolved_limits = limits or BackendLimits()
        self._client = client
        self._gateway = DataGateway(client)
        self._limits = resolved_limits
        self._breaker = CircuitBreaker(
            resolved_limits.breaker_threshold,
            resolved_limits.breaker_cooldown_seconds,
            clock=clock,
        )
        self._slots = asyncio.Semaphore(resolved_limits.max_concurrent)
        self._adapter: AsyncQualToolAdapter | None = None
        self._policy_version = "unknown"
        self._versions_match = False
        self._closed = False

    @property
    def ready(self) -> bool:
        """Whether startup succeeded and the backend is open for calls."""
        return self._adapter is not None and self._versions_match and not self._closed

    @property
    def policy_version(self) -> str:
        """Hash of the Data Plane availability policies fetched at startup."""
        return self._policy_version

    @property
    def dependency_versions_match(self) -> bool:
        """Whether the Data Plane interface major version matches."""
        return self._versions_match

    async def start(self) -> None:
        """Verify Data Plane OpenAPI version and fetch availability policies."""
        service_version, interface_major = await self._gateway.service_versions()
        self._versions_match = interface_major == EXPECTED_INTERFACE_VERSION
        if not self._versions_match:
            raise ToolUnavailableError
        policies = await self._gateway.describe_availability_policies(
            deadline_seconds=STARTUP_TIMEOUT_SECONDS
        )
        descriptions = [item.model_dump(mode="json") for item in policies]
        encoded = json.dumps(descriptions, sort_keys=True, separators=(",", ":")).encode()
        self._policy_version = hashlib.sha256(encoded).hexdigest()[:16]
        self._adapter = AsyncQualToolAdapter(
            self._gateway,
            policy_version=self._policy_version,
            service_version=service_version,
        )

    async def call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        request_id: str,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Run one tool call through the Data Plane and return its serialized JSON envelope."""
        if not self.ready or self._adapter is None:
            raise ToolUnavailableError
        if self._breaker.remaining_seconds() > 0:
            raise ToolUnavailableError
        try:
            await asyncio.wait_for(self._slots.acquire(), timeout=self._limits.queue_wait_seconds)
        except TimeoutError:
            raise ToolOverloadedError from None
        try:
            envelope = await asyncio.wait_for(
                self._adapter.execute(tool_name, arguments, request_id, timeout_seconds),
                timeout=timeout_seconds,
            )
            self._breaker.success()
            return envelope.model_dump(mode="json")
        except TimeoutError:
            self._breaker.failure()
            raise ToolTimeoutError from None
        except _BREAKER_ERRORS:
            self._breaker.failure()
            raise
        finally:
            self._slots.release()

    async def close(self, drain_seconds: float = 5.0) -> None:
        """Close the HTTP client and stop accepting calls."""
        del drain_seconds
        self._closed = True
        await self._client.close()
