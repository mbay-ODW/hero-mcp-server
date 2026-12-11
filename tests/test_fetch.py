import asyncio

import pytest

from hero_mcp_server import fetch
from hero_mcp_server.fetch import (
    FetchError,
    fetch_url,
    filename_from_disposition,
    filename_from_url,
    resolve_target,
)

from .conftest import ROUTES


def run(coro):
    return asyncio.run(coro)


# --- Relay-Umschreibung -----------------------------------------------------


def test_relay_host_wird_auf_intern_url_umgeschrieben(monkeypatch):
    monkeypatch.setenv("RELAY_INTERN_URL", "http://file-relay:8000/")
    monkeypatch.setenv("RELAY_PUBLIC_HOST", "relay.bay-ram.de")
    target = run(resolve_target("https://Relay.Bay-Ram.de/f/abc%20x/Datei.pdf?x=1&y=2"))
    assert target == "http://file-relay:8000/f/abc%20x/Datei.pdf?x=1&y=2"


def test_standardwerte(monkeypatch):
    monkeypatch.delenv("RELAY_INTERN_URL", raising=False)
    monkeypatch.delenv("RELAY_PUBLIC_HOST", raising=False)
    assert run(resolve_target("https://relay.bay-ram.de/f/t/a.pdf")) == (
        "http://file-relay:8000/f/t/a.pdf"
    )


def test_relay_abruf_ueber_lokalen_server(relay):
    ROUTES["/f/tok/Angebot.pdf"] = (
        200,
        {
            "Content-Type": "application/pdf",
            "Content-Disposition": (
                'attachment; filename="Angebot _.pdf"; '
                "filename*=UTF-8''Angebot%20%C3%84nderung.pdf"
            ),
        },
        b"%PDF-1.7 test",
        False,
    )
    got = run(fetch_url("https://relay.example.test/f/tok/Angebot.pdf?dl=1"))
    assert got.data == b"%PDF-1.7 test"
    assert got.filename == "Angebot Änderung.pdf"
    assert got.content_type == "application/pdf"
    assert relay.requests == ["/f/tok/Angebot.pdf?dl=1"]


def test_relay_http_404_meldet_fehler(relay):
    with pytest.raises(FetchError, match="HTTP 404"):
        run(fetch_url("https://relay.example.test/f/weg/x.pdf"))


# --- SSRF -------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/a.pdf",
        "ftp://example.com/a.pdf",
        "file:///etc/passwd",
        "https://127.0.0.1/a.pdf",
        "https://localhost/a.pdf",
        "https://[::1]/a.pdf",
        "https://169.254.169.254/latest/meta-data",
        "https://10.1.2.3/a.pdf",
        "https://192.168.0.1/a.pdf",
        "https://[::ffff:127.0.0.1]/a.pdf",
        "https://user:pw@example.com/a.pdf",
        "https:///ohne-host",
    ],
)
def test_ssrf_ablehnung(url):
    with pytest.raises(FetchError):
        run(resolve_target(url))


def test_dns_auf_private_adresse_wird_abgelehnt(monkeypatch):
    async def fake_resolve(host, port):
        return ["93.184.216.34", "10.0.0.5"]

    monkeypatch.setattr(fetch, "_resolve", fake_resolve)
    with pytest.raises(FetchError, match="interne Adresse"):
        run(resolve_target("https://boese.example.com/a.pdf"))


def test_oeffentliche_adresse_ist_erlaubt(monkeypatch):
    async def fake_resolve(host, port):
        return ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]

    monkeypatch.setattr(fetch, "_resolve", fake_resolve)
    url = "https://www.example.com/x/a.pdf?q=1"
    assert run(resolve_target(url)) == url


def test_http_auf_relay_host_ist_erlaubt(relay):
    assert run(resolve_target("http://relay.example.test/f/a")).startswith(
        "http://127.0.0.1:"
    )


def test_weiterleitung_auf_interne_adresse_wird_abgelehnt(relay):
    ROUTES["/f/weiter"] = (302, {"Location": "https://127.0.0.1/geheim"}, b"", False)
    with pytest.raises(FetchError, match="interne Adresse"):
        run(fetch_url("https://relay.example.test/f/weiter"))


def test_weiterleitung_innerhalb_relay(relay):
    ROUTES["/f/alt"] = (302, {"Location": "/f/neu/b.png"}, b"", False)
    ROUTES["/f/neu/b.png"] = (200, {"Content-Type": "image/png"}, b"PNG", False)
    got = run(fetch_url("https://relay.example.test/f/alt"))
    assert got.data == b"PNG"
    assert got.filename == "b.png"


# --- Größenlimit ------------------------------------------------------------


def test_groessenlimit_content_length(relay, monkeypatch):
    monkeypatch.setenv("HERO_UPLOAD_MAX_MB", "0.5")
    ROUTES["/f/gross.bin"] = (200, {}, b"x" * (600 * 1024), False)
    with pytest.raises(FetchError, match="größer als"):
        run(fetch_url("https://relay.example.test/f/gross.bin"))


def test_groessenlimit_beim_streamen_ohne_laenge(relay, monkeypatch):
    monkeypatch.setenv("HERO_UPLOAD_MAX_MB", "0.5")
    ROUTES["/f/chunked.bin"] = (200, {}, b"x" * (600 * 1024), True)
    with pytest.raises(FetchError, match="HERO_UPLOAD_MAX_MB"):
        run(fetch_url("https://relay.example.test/f/chunked.bin"))


def test_unter_limit_gestreamt(relay, monkeypatch):
    monkeypatch.setenv("HERO_UPLOAD_MAX_MB", "1")
    ROUTES["/f/ok.bin"] = (200, {}, b"y" * (900 * 1024), True)
    got = run(fetch_url("https://relay.example.test/f/ok.bin"))
    assert len(got.data) == 900 * 1024
    assert got.content_type is None


# --- Dateinamen -------------------------------------------------------------


@pytest.mark.parametrize(
    "header,expected",
    [
        ("attachment; filename=\"a.pdf\"; filename*=UTF-8''%C3%BC.pdf", "ü.pdf"),
        ("attachment; filename*=utf-8'de'Gr%C3%BC%C3%9Fe.txt; filename=x", "Grüße.txt"),
        ('attachment; filename="Plan \\"A\\".pdf"', 'Plan "A".pdf'),
        ("attachment; filename=plain.jpg", "plain.jpg"),
        ('attachment; filename="../../etc/passwd"', "passwd"),
        ('attachment; filename="C:\\\\temp\\\\x.doc"', "x.doc"),
        ("attachment; filename*=UTF-8''", None),
        ("attachment", None),
        ("", None),
        (None, None),
    ],
)
def test_filename_from_disposition(header, expected):
    assert filename_from_disposition(header) == expected


def test_filename_from_disposition_kaputtes_filename_stern_faellt_zurueck():
    header = "attachment; filename*=UTF-8''%FF%FE.pdf; filename=\"ersatz.pdf\""
    assert filename_from_disposition(header) == "ersatz.pdf"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://h/f/tok/Rechnung%202026.pdf?x=1", "Rechnung 2026.pdf"),
        ("https://h/a/b/", "b"),
        ("https://h/", None),
        ("https://h", None),
    ],
)
def test_filename_from_url(url, expected):
    assert filename_from_url(url) == expected


def test_dateiname_aus_pfad_wenn_keine_disposition(relay):
    ROUTES["/f/t/Foto%201.jpg"] = (
        200,
        {"Content-Type": "image/jpeg; q=1"},
        b"J",
        False,
    )
    got = run(fetch_url("https://relay.example.test/f/t/Foto%201.jpg"))
    assert got.filename == "Foto 1.jpg"
    assert got.content_type == "image/jpeg"
