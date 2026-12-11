"""Dateien per URL abholen (File-Relay-Vertrag, siehe README).

Regeln:
- nur ``https://``; Ausnahme: Host == ``RELAY_PUBLIC_HOST`` – dann wird
  ``{RELAY_INTERN_URL}{pfad}?{query}`` per http im Docker-Netz geholt
  (nicht über Cloudflare)
- alle anderen Hosts: DNS auflösen, private/loopback/link-local/reservierte
  Adressen ablehnen (SSRF-Schutz); Weiterleitungen werden je Schritt neu geprüft
- Größenlimit beim Streamen (``HERO_UPLOAD_MAX_MB``, Standard 50)
- Dateiname aus ``Content-Disposition`` (``filename*`` zuerst), sonst aus dem
  letzten Pfadsegment
"""

import asyncio
import ipaddress
import mimetypes
import os
import re
import socket
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit

import httpx

DEFAULT_RELAY_INTERN_URL = "http://file-relay:8000"
DEFAULT_RELAY_PUBLIC_HOST = "relay.bay-ram.de"
DEFAULT_MAX_MB = 50
MAX_REDIRECTS = 3
FALLBACK_FILENAME = "datei"


class FetchError(Exception):
    """URL darf nicht geholt werden oder der Abruf ist fehlgeschlagen."""


@dataclass
class FetchedFile:
    data: bytes
    filename: str | None
    content_type: str | None


def relay_intern_url() -> str:
    return (os.getenv("RELAY_INTERN_URL") or DEFAULT_RELAY_INTERN_URL).rstrip("/")


def relay_public_host() -> str:
    return (os.getenv("RELAY_PUBLIC_HOST") or DEFAULT_RELAY_PUBLIC_HOST).strip().lower()


def max_bytes() -> int:
    raw = os.getenv("HERO_UPLOAD_MAX_MB")
    try:
        mb = float(raw) if raw else DEFAULT_MAX_MB
    except ValueError:
        mb = DEFAULT_MAX_MB
    return int(mb * 1024 * 1024)


# ---------------------------------------------------------------------------
# URL-Prüfung
# ---------------------------------------------------------------------------


def _ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    )


async def _resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


async def resolve_target(url: str) -> str:
    """Prüft eine URL und liefert die tatsächlich abzurufende URL.

    Relay-URLs werden auf ``RELAY_INTERN_URL`` umgeschrieben; alle anderen
    müssen https sein und dürfen nur auf öffentliche Adressen zeigen.
    """
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise FetchError(f"Ungültige URL: {url}") from exc
    scheme = parts.scheme.lower()
    if not host:
        raise FetchError(f"Ungültige URL (kein Host): {url}")
    if parts.username or parts.password:
        raise FetchError("URLs mit Zugangsdaten werden nicht abgeholt.")

    if host == relay_public_host() and scheme in ("http", "https"):
        target = relay_intern_url() + (parts.path or "/")
        if parts.query:
            target += "?" + parts.query
        return target

    if scheme != "https":
        raise FetchError(
            f"Nur https-URLs sind erlaubt (Ausnahme: {relay_public_host()}): {url}"
        )

    try:
        addresses = await _resolve(host, port or 443)
    except (socket.gaierror, OSError) as exc:
        raise FetchError(f"Host nicht auflösbar: {host}") from exc
    if not addresses:
        raise FetchError(f"Host nicht auflösbar: {host}")
    for addr in addresses:
        try:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError as exc:
            raise FetchError(f"Ungültige Adresse für {host}: {addr}") from exc
        if _ip_blocked(ip):
            raise FetchError(
                f"Host {host} zeigt auf eine interne Adresse ({ip}) – abgelehnt."
            )
    return parts.geturl()


# ---------------------------------------------------------------------------
# Dateiname / Content-Type
# ---------------------------------------------------------------------------


_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_filename(name: str | None) -> str | None:
    if not name:
        return None
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = _CTRL.sub("", name).strip().strip(".").strip()
    return name or None


def _cd_params(header: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for m in re.finditer(
        r';\s*([^\s=;]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)',
        ";" + header.split(";", 1)[-1],
    ):
        key = m.group(1).lower()
        value = m.group(2).strip()
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        params.setdefault(key, value)
    return params


def filename_from_disposition(header: str | None) -> str | None:
    """``filename*`` (RFC 5987/6266) vor ``filename``."""
    if not header or ";" not in header:
        return None
    params = _cd_params(header)
    ext = params.get("filename*")
    if ext:
        charset, sep, rest = ext.partition("'")
        if sep:
            _lang, sep2, encoded = rest.partition("'")
            if sep2:
                try:
                    name = unquote(
                        encoded, encoding=charset or "utf-8", errors="strict"
                    )
                except (LookupError, UnicodeDecodeError):
                    name = None
                if sanitize_filename(name):
                    return sanitize_filename(name)
    return sanitize_filename(params.get("filename"))


def filename_from_url(url: str) -> str | None:
    path = urlsplit(url).path
    segment = path.rstrip("/").rsplit("/", 1)[-1] if path else ""
    return sanitize_filename(unquote(segment))


def content_type_from_header(header: str | None) -> str | None:
    if not header:
        return None
    ct = header.split(";", 1)[0].strip().lower()
    return ct or None


def guess_content_type(filename: str | None) -> str:
    if filename:
        guessed, _ = mimetypes.guess_type(filename)
        if guessed:
            return guessed
    return "application/octet-stream"


# ---------------------------------------------------------------------------
# Abruf
# ---------------------------------------------------------------------------


async def fetch_url(url: str, *, timeout: float = 120) -> FetchedFile:
    """Holt eine Datei nach den Regeln des File-Relay-Vertrags."""
    limit = max_bytes()
    current = url
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            target = await resolve_target(current)
            async with client.stream("GET", target) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise FetchError(f"Weiterleitung ohne Ziel von {current}")
                    current = urljoin(current, location)
                    continue
                if resp.status_code != 200:
                    raise FetchError(
                        f"Abruf fehlgeschlagen: HTTP {resp.status_code} für {current}"
                    )
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > limit:
                    raise FetchError(_too_large(limit))
                chunks: list[bytes] = []
                size = 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise FetchError(_too_large(limit))
                    chunks.append(chunk)
                filename = filename_from_disposition(
                    resp.headers.get("content-disposition")
                ) or filename_from_url(current)
                return FetchedFile(
                    data=b"".join(chunks),
                    filename=filename,
                    content_type=content_type_from_header(
                        resp.headers.get("content-type")
                    ),
                )
    raise FetchError(f"Zu viele Weiterleitungen (> {MAX_REDIRECTS}) für {url}")


def _too_large(limit: int) -> str:
    return (
        f"Datei ist größer als {limit // (1024 * 1024)} MB "
        "(Limit über HERO_UPLOAD_MAX_MB)."
    )
