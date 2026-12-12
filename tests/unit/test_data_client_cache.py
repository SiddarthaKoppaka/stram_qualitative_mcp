"""The authenticated qualitative Data Plane cache is bounded to fixed-as-of reads."""

from pathlib import Path

import httpx
import pytest

from stram_qualitative_mcp.data_client import DataPlaneClient, DataPlaneSettings


@pytest.mark.asyncio
async def test_fixed_as_of_cache_expires_and_live_read_bypasses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    calls = []

    def reply(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"rows": []})

    settings = DataPlaneSettings(
        base_url="https://data.example.test",
        token_url="https://identity.example.test/token",  # noqa: S106 - endpoint, not a secret
        client_id="qual-test",
        client_secret_path=tmp_path / "unused-secret",
    )
    client = DataPlaneClient(settings, transport=httpx.MockTransport(reply), clock=lambda: now[0])

    async def token(extra_scope: str | None = None) -> str:
        return "test-token"

    monkeypatch.setattr(client._tokens, "get", token)
    await client.get_json("/v1/news/search", params={"as_of": "2026-11-01"})
    await client.get_json("/v1/news/search", params={"as_of": "2026-11-01"})
    assert len(calls) == 1
    now[0] = 300.0
    await client.get_json("/v1/news/search", params={"as_of": "2026-11-01"})
    await client.get_json("/v1/news/search")
    await client.get_json("/v1/news/search")
    assert len(calls) == 4
    await client.close()
