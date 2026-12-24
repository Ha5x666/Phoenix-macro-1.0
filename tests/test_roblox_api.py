from __future__ import annotations

import json

import httpx
import pytest

from roblox_api import (
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    RobloxAPIConfig,
    RobloxAPIError,
    RobloxOpenCloudClient,
)


def test_config_validates_and_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API_KEY_ENV, "secret-key")
    config = RobloxAPIConfig.from_env()
    assert config.api_key == "secret-key"
    assert config.base_url == DEFAULT_BASE_URL and config.base_url.startswith("https://")
    monkeypatch.delenv(API_KEY_ENV)
    assert RobloxAPIConfig.from_env().api_key is None
    with pytest.raises(ValueError, match="https"):
        RobloxAPIConfig(base_url="http://insecure.example")
    with pytest.raises(ValueError, match="timeout"):
        RobloxAPIConfig(timeout_s=0)


def test_get_universe_and_place_use_documented_read_only_endpoints() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/cloud/v2/universes/123":
            return httpx.Response(200, json={"path": "universes/123", "displayName": "Test Universe"})
        if request.url.path == "/cloud/v2/universes/123/places/456":
            return httpx.Response(200, json={"path": "universes/123/places/456", "displayName": "Test Place"})
        return httpx.Response(404, json={"message": "not found"})

    transport = httpx.MockTransport(handler)
    with RobloxOpenCloudClient(RobloxAPIConfig(api_key="test-key"), transport=transport) as client:
        universe = client.get_universe(123)
        place = client.get_place(123, 456)
    assert universe["displayName"] == "Test Universe"
    assert place["displayName"] == "Test Place"
    assert [request.url.path for request in requests] == [
        "/cloud/v2/universes/123",
        "/cloud/v2/universes/123/places/456",
    ]
    assert all(request.headers["x-api-key"] == "test-key" for request in requests)
    assert all(request.method == "GET" for request in requests)


def test_http_errors_are_wrapped_with_status_and_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden: invalid API key", headers={"content-type": "text/plain"})

    client = RobloxOpenCloudClient(RobloxAPIConfig(api_key="bad"), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(RobloxAPIError) as info:
            client.get_universe(5)
        error = info.value
        assert error.status_code == 403
        assert "Forbidden" in (error.response_body or "")
        assert "HTTP 403" in str(error)
        assert "universes/5" in str(error)
    finally:
        client.close()


def test_network_error_invalid_json_and_shape_are_wrapped() -> None:
    def network_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = RobloxOpenCloudClient(transport=httpx.MockTransport(network_error))
    with pytest.raises(RobloxAPIError, match="request failed"):
        client.get_universe(1)
    client.close()

    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    client = RobloxOpenCloudClient(transport=httpx.MockTransport(bad_json))
    with pytest.raises(RobloxAPIError, match="invalid JSON"):
        client.get_universe(1)
    client.close()

    def bad_shape(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(["not", "an", "object"]).encode())

    client = RobloxOpenCloudClient(transport=httpx.MockTransport(bad_shape))
    with pytest.raises(RobloxAPIError, match="unexpected JSON shape"):
        client.get_place(1, 2)
    client.close()


def test_ids_are_validated_before_any_request_is_sent() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={})

    client = RobloxOpenCloudClient(transport=httpx.MockTransport(handler))
    for bad in (0, -1, True, "1", 1.5, None):
        with pytest.raises(ValueError, match="positive integer"):
            client.get_universe(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="positive integer"):
            client.get_place(1, bad)  # type: ignore[arg-type]
    assert calls["n"] == 0
    client.close()


def test_client_has_no_gameplay_control_methods() -> None:
    forbidden_fragments = ("click", "key", "move", "input", "character", "press")
    public_names = [name for name in dir(RobloxOpenCloudClient) if not name.startswith("_")]
    for name in public_names:
        assert not any(fragment in name.lower() for fragment in forbidden_fragments), name
    assert "read-only" in (RobloxOpenCloudClient.__doc__ or "").lower()
