"""Gemeinsame Fixtures: lokaler http.server im Thread als Relay-Ersatz."""

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

os.environ.setdefault("HERO_API_KEY", "test-key")

# Pfad -> (Status, Header, Body, chunked)
ROUTES: dict[str, tuple[int, dict[str, str], bytes, bool]] = {}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append(self.path)  # type: ignore[attr-defined]
        route = ROUTES.get(urlsplit(self.path).path)
        if route is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        status, headers, body, chunked = route
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for i in range(0, len(body), 64 * 1024):
                part = body[i : i + 64 * 1024]
                self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        else:
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture
def relay(monkeypatch):
    """Startet einen lokalen Relay-Ersatz und richtet RELAY_* darauf aus."""
    ROUTES.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.requests = []  # type: ignore[attr-defined]
    httpd.handle_error = lambda request, client_address: None  # abgebrochene Abrufe
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    monkeypatch.setenv("RELAY_INTERN_URL", f"http://127.0.0.1:{httpd.server_port}")
    monkeypatch.setenv("RELAY_PUBLIC_HOST", "relay.example.test")
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
