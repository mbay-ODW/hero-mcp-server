import asyncio
import base64
import functools
import json
import types as pytypes

import httpx
import pytest

from hero_mcp_server import client as hero_client
from hero_mcp_server import server

from .conftest import ROUTES

_RealAsyncClient = httpx.AsyncClient


@pytest.fixture
def hero(monkeypatch):
    """Mockt die HERO-API (REST-Upload + GraphQL) per httpx.MockTransport."""
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(hero_client.FILE_UPLOAD_URL):
            calls.append(
                {
                    "kind": "upload",
                    "auth": request.headers.get("x-auth-token"),
                    "body": request.content,
                }
            )
            return httpx.Response(
                200, json={"status": "success", "data": {"uuid": "u-1"}}
            )
        if request.url == httpx.URL(hero_client.GRAPHQL_URL):
            payload = json.loads(request.content)
            calls.append({"kind": "graphql", "variables": payload["variables"]})
            return httpx.Response(
                200,
                json={
                    "data": {
                        "upload_document": {"id": 7, "nr": "D-7", "type": "file_upload"}
                    }
                },
            )
        return httpx.Response(404)

    fake_httpx = pytypes.SimpleNamespace(
        AsyncClient=functools.partial(
            _RealAsyncClient, transport=httpx.MockTransport(handler)
        )
    )
    monkeypatch.setattr(hero_client, "httpx", fake_httpx)
    monkeypatch.setenv("HERO_API_KEY", "geheim")
    return calls


def call(args):
    return asyncio.run(server._dispatch("hero_upload_document", args))


def test_upload_per_source_url(hero, relay):
    ROUTES["/f/tok/Lageplan.pdf"] = (
        200,
        {
            "Content-Type": "application/pdf",
            "Content-Disposition": "attachment; filename*=UTF-8''Lagepl%C3%A4n.pdf",
        },
        b"%PDF-1.4 relay",
        False,
    )
    result = call(
        {
            "project_id": "10295003",
            "source_url": "https://relay.example.test/f/tok/Lageplan.pdf",
        }
    )
    assert result == {"upload_document": {"id": 7, "nr": "D-7", "type": "file_upload"}}
    upload, gql = hero
    assert upload["auth"] == "geheim"
    body = upload["body"]
    assert b"%PDF-1.4 relay" in body
    assert 'filename="Lageplän.pdf"'.encode() in body
    assert b"Content-Type: application/pdf" in body
    assert gql["variables"] == {
        "uuid": "u-1",
        "projectId": 10295003,
        "docTypeId": 551120,
    }


def test_upload_source_url_argumente_ueberschreiben(hero, relay):
    ROUTES["/f/x/blob"] = (
        200,
        {"Content-Type": "application/octet-stream"},
        b"IMG",
        False,
    )
    call(
        {
            "project_id": "1",
            "source_url": "https://relay.example.test/f/x/blob",
            "filename": "foto.jpg",
            "document_type_id": "42",
        }
    )
    upload, gql = hero
    assert b'filename="foto.jpg"' in upload["body"]
    assert b"Content-Type: image/jpeg" in upload["body"]
    assert gql["variables"]["docTypeId"] == 42


def test_upload_base64_kompatibel(hero):
    data = base64.b64encode(b"hallo").decode()
    call(
        {
            "project_id": "5",
            "filename": "notiz.txt",
            "content_type": "text/plain",
            "data_base64": data,
        }
    )
    upload, _gql = hero
    assert b"hallo" in upload["body"]
    assert b'filename="notiz.txt"' in upload["body"]
    assert b"Content-Type: text/plain" in upload["body"]


def test_base64_ohne_dateiname_ist_fehler(hero):
    with pytest.raises(ValueError, match="filename"):
        call({"project_id": "5", "data_base64": "aGFsbG8="})
    assert hero == []


@pytest.mark.parametrize(
    "args",
    [
        {"project_id": "5"},
        {"project_id": "5", "data_base64": "aGFsbG8=", "source_url": "https://x/y"},
    ],
)
def test_genau_eine_quelle(hero, args):
    with pytest.raises(ValueError, match="Genau eines"):
        call(args)
    assert hero == []


def test_ssrf_url_wird_nicht_an_hero_geschickt(hero):
    with pytest.raises(Exception, match="interne Adresse"):
        call({"project_id": "5", "source_url": "https://127.0.0.1/x.pdf"})
    assert hero == []


def test_schema_verlangt_nur_project_id():
    tools = asyncio.run(server.list_tools())
    tool = next(t for t in tools if t.name == "hero_upload_document")
    assert tool.input_schema["required"] == ["project_id"]
    assert "source_url" in tool.input_schema["properties"]
