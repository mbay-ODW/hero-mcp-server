"""Token binding: only tokens of the allowed OIDC clients get in."""

import httpx
import pytest
from starlette.testclient import TestClient

from hero_mcp_server import server as srv
from hero_mcp_server.oidc_guard import (
    allowed_client_ids,
    check_introspection,
    looks_like_non_access_token,
)

OWN = frozenset({"own-mcp"})


def test_default_is_own_client_only():
    assert allowed_client_ids("own-mcp") == OWN
    assert allowed_client_ids("own-mcp", " ") == OWN


def test_explicit_list_replaces_default():
    assert allowed_client_ids("own-mcp", "a, b,,") == frozenset({"a", "b"})


@pytest.mark.parametrize(
    "data",
    [
        {"active": True, "client_id": "other-app"},  # foreign client
        {"active": True},  # field missing
        {"active": True, "client_id": ""},
        {"active": True, "client_id": ["own-mcp"]},  # wrong type
        {"active": False, "client_id": "own-mcp"},
        {"active": "true", "client_id": "own-mcp"},  # not a real boolean
        {"active": True, "client_id": "own-mcp", "token_use": "refresh_token"},
        ["active"],
        None,
    ],
)
def test_denied(data):
    ok, _ = check_introspection(data, OWN)
    assert ok is False


def test_own_client_accepted():
    assert check_introspection({"active": True, "client_id": "own-mcp"}, OWN) == (True, "ok")
    ok, _ = check_introspection(
        {"active": True, "client_id": "own-mcp", "token_use": "access_token"}, OWN
    )
    assert ok is True


def test_empty_allow_list_denies():
    ok, _ = check_introspection({"active": True, "client_id": "own-mcp"}, frozenset())
    assert ok is False


def test_refresh_token_prefix():
    assert looks_like_non_access_token("authelia_rt_abc")
    assert not looks_like_non_access_token("authelia_at_abc")


# --- wiring: the HTTP gate really uses the check -------------------------------

ISSUER = {
    "tok-own": (200, {"active": True, "client_id": "own-mcp"}),
    "tok-foreign": (200, {"active": True, "client_id": "photo-app"}),
    "tok-nofield": (200, {"active": True}),
    "tok-inactive": (200, {"active": False}),
    "tok-error": (500, {"active": True, "client_id": "own-mcp"}),
}

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}
HEADERS = {"Accept": "application/json, text/event-stream"}
AUTH_VARS = (
    "MCP_API_KEY",
    "OIDC_INTROSPECTION_URL",
    "OIDC_CLIENT_ID",
    "OIDC_CLIENT_SECRET",
    "OIDC_ALLOWED_CLIENT_IDS",
)


def _build_app(monkeypatch, **env):
    """Build the Starlette app of _run_sse without starting a server."""
    for name in AUTH_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    captured = {}
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda a, **kw: captured.setdefault("app", a))
    srv._run_sse()
    return captured["app"]


OIDC = {
    "OIDC_INTROSPECTION_URL": "https://issuer.example/introspect",
    "OIDC_CLIENT_ID": "own-mcp",
    "OIDC_CLIENT_SECRET": "s3cret",
}


@pytest.fixture
def seen(monkeypatch):
    calls: list[dict] = []

    async def post(self, url, data=None, auth=None, timeout=None, **kw):
        calls.append(dict(data))
        status, body = ISSUER[data["token"]]
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return calls


def _call(client, token, path="/mcp"):
    return client.post(path, json=INIT, headers={**HEADERS, "Authorization": f"Bearer {token}"})


@pytest.mark.parametrize("path", ["/mcp", "/sse"])
def test_http_gate(monkeypatch, seen, path):
    app = _build_app(monkeypatch, MCP_API_KEY="static-key-for-tests", **OIDC)
    with TestClient(app) as client:
        assert _call(client, "tok-own", path).status_code == 200
        assert _call(client, "static-key-for-tests", path).status_code == 200
        for bad in ("tok-foreign", "tok-nofield", "tok-inactive", "tok-error"):
            assert _call(client, bad, path).status_code == 401, bad
        # refresh tokens never reach the issuer
        before = len(seen)
        assert _call(client, "authelia_rt_xyz", path).status_code == 401
        assert len(seen) == before
        assert client.post(path, json=INIT, headers=HEADERS).status_code == 401
    assert all(d.get("token_type_hint") == "access_token" for d in seen)


def test_messages_gate(monkeypatch, seen):
    app = _build_app(monkeypatch, MCP_API_KEY="static-key-for-tests", **OIDC)
    with TestClient(app) as client:
        assert client.post("/messages/", json=INIT, headers=HEADERS).status_code == 401
        assert _call(client, "tok-foreign", "/messages/").status_code == 401
        # past the gate: the transport itself rejects the missing session_id
        assert _call(client, "tok-own", "/messages/").status_code == 400
        assert _call(client, "static-key-for-tests", "/messages/").status_code == 400


def test_empty_key_falls_through_to_oidc(monkeypatch, seen):
    app = _build_app(monkeypatch, MCP_API_KEY="", **OIDC)
    with TestClient(app) as client:
        assert client.post("/mcp", json=INIT, headers=HEADERS).status_code == 401
        assert client.get("/sse").status_code == 401
        assert _call(client, "").status_code == 401
        assert _call(client, "tok-foreign").status_code == 401
        assert _call(client, "tok-own").status_code == 200


def test_allow_list_from_env_replaces_default(monkeypatch, seen):
    app = _build_app(monkeypatch, OIDC_ALLOWED_CLIENT_IDS="photo-app", **OIDC)
    with TestClient(app) as client:
        assert _call(client, "tok-foreign").status_code == 200
        assert _call(client, "tok-own").status_code == 401

