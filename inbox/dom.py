"""Dostęp z sieci domowej bez Tailscale: HTTPS z przypiętym certyfikatem i kluczem aplikacji.

Na porcie domowym nagłówek Tailscale-User-Login nic nie znaczy (każdy w sieci mógłby go wpisać),
więc wpuszcza wyłącznie klucz. Klucz i odcisk certyfikatu aplikacja pobiera raz przez Tailscale.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import ssl
import subprocess
from pathlib import Path

import aiohttp
from aiohttp import web

log = logging.getLogger(__name__)

NAGLOWEK_KLUCZA = "X-Skrzynka-Klucz"
CIASTKO_KLUCZA = "skrzynka_klucz"

# Nagłówki dotyczące pojedynczego połączenia - nie przenosimy ich przez pośrednika.
_POMIJANE = frozenset(
    {"connection", "keep-alive", "transfer-encoding", "upgrade", "te", "trailer", "host",
     "content-length", "content-encoding", "proxy-authorization", NAGLOWEK_KLUCZA.lower()}
)


class Dom:
    def __init__(self, katalog: Path) -> None:
        self.katalog = Path(katalog)
        self.klucz = ""
        self.odcisk = ""
        self.ssl: ssl.SSLContext | None = None

    def przygotuj(self, host: str) -> None:
        """Tworzy (jeśli trzeba) certyfikat i klucz aplikacji. Wymaga openssl."""
        self.katalog.mkdir(parents=True, exist_ok=True)
        cert, prywatny, plik_klucza = (self.katalog / n for n in ("cert.pem", "key.pem", "klucz.txt"))
        if not (cert.is_file() and prywatny.is_file()):
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                 "-keyout", str(prywatny), "-out", str(cert), "-subj", "/CN=skrzynka-dom",
                 "-addext", f"subjectAltName=IP:{host}"],
                check=True, capture_output=True,
            )
            os.chmod(prywatny, 0o600)
        if not plik_klucza.is_file():
            plik_klucza.write_text(secrets.token_urlsafe(32), encoding="ascii")
            os.chmod(plik_klucza, 0o600)
        self.klucz = plik_klucza.read_text(encoding="ascii").strip()
        der = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))
        self.odcisk = hashlib.sha256(der).hexdigest()
        kontekst = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        kontekst.load_cert_chain(cert, prywatny)
        self.ssl = kontekst

    def klucz_ok(self, request: web.BaseRequest) -> bool:
        podany = request.headers.get(NAGLOWEK_KLUCZA) or request.cookies.get(CIASTKO_KLUCZA) or ""
        return bool(self.klucz) and hmac.compare_digest(podany.encode(), self.klucz.encode())


def aplikacja_panelu(dom: Dom, panel_url: str) -> web.Application:
    """Pośrednik HTTPS do panelu (w tym strumień SSE), dostępny tylko z kluczem aplikacji."""
    baza = panel_url.rstrip("/")

    async def przekaz(request: web.Request) -> web.StreamResponse:
        if not dom.klucz_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        naglowki = {k: v for k, v in request.headers.items() if k.lower() not in _POMIJANE and k.lower() != "cookie"}
        ciastka = "; ".join(f"{k}={v}" for k, v in request.cookies.items() if k != CIASTKO_KLUCZA)
        if ciastka:
            naglowki["Cookie"] = ciastka
        try:
            async with request.app[_SESJA].request(
                request.method,
                baza + request.path_qs,
                headers=naglowki,
                data=await request.read() if request.can_read_body else None,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
            ) as odp:
                wynik = web.StreamResponse(status=odp.status)
                for k, v in odp.headers.items():
                    if k.lower() not in _POMIJANE:
                        wynik.headers.add(k, v)
                await wynik.prepare(request)
                async for kawalek in odp.content.iter_any():
                    await wynik.write(kawalek)
                await wynik.write_eof()
                return wynik
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            log.debug("Pośrednik panelu: %s", exc)
            return web.json_response({"ok": False, "blad": "Panel nie odpowiada."}, status=502)

    async def sesja(app: web.Application):
        app[_SESJA] = aiohttp.ClientSession(auto_decompress=True, cookie_jar=aiohttp.DummyCookieJar())
        yield
        await app[_SESJA].close()

    app = web.Application(client_max_size=10 * 1024 * 1024)
    app.cleanup_ctx.append(sesja)
    app.router.add_route("*", "/{reszta:.*}", przekaz)
    return app


_SESJA: web.AppKey[aiohttp.ClientSession] = web.AppKey("sesja", aiohttp.ClientSession)
