"""Dostęp domowy: port TLS wpuszcza tylko z kluczem, a klucz wydawany jest tylko przez Tailscale."""

from __future__ import annotations

import shutil
import ssl
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inbox.dom import Dom, aplikacja_panelu
from inbox.kolejka import Kolejka
from inbox.serwer import KonfigSerwera, SerwerHTTP

LOGIN = {"Tailscale-User-Login": "ja@example.com"}


@unittest.skipUnless(shutil.which("openssl"), "brak openssl")
class TestDostepDomowy(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.dom = Dom(tmp / "dom")
        self.dom.przygotuj("127.0.0.1")
        self.kolejka = Kolejka(tmp / "k.db")
        self.serwer = SerwerHTTP(
            self.kolejka,
            KonfigSerwera(ts_login="ja@example.com", pliki_dir=tmp / "pliki", dom_host="127.0.0.1"),
        )
        self.serwer.dom = self.dom
        self.ufaj = ssl.create_default_context(cafile=str(tmp / "dom" / "cert.pem"))
        serwer_tls = TestServer(self.serwer.zbuduj_aplikacje(), scheme="https")
        await serwer_tls.start_server(ssl=self.dom.ssl)
        self.tls = TestClient(serwer_tls)
        self.http = TestClient(TestServer(self.serwer.zbuduj_aplikacje()))
        await self.http.start_server()

    async def asyncTearDown(self) -> None:
        await self.tls.close()
        await self.http.close()
        self.kolejka.zamknij()
        self.tmp.cleanup()

    async def _status(self, klient: TestClient, sciezka: str, **kw: object) -> int:
        if klient is self.tls:
            kw["ssl"] = self.ufaj
        async with klient.get(sciezka, **kw) as odp:
            return odp.status

    async def test_w_domu_liczy_sie_tylko_klucz(self) -> None:
        # Nagłówek Tailscale wpisany ręcznie przez kogoś z sieci niczego nie daje.
        self.assertEqual(await self._status(self.tls, "/zdrowie", headers=LOGIN), 403)
        self.assertEqual(await self._status(self.tls, "/zdrowie", headers={"X-Skrzynka-Klucz": "zly"}), 403)
        self.assertEqual(await self._status(self.tls, "/zdrowie", headers={"X-Skrzynka-Klucz": self.dom.klucz}), 200)
        self.assertEqual(
            await self._status(self.tls, "/zdrowie", headers={"Cookie": f"skrzynka_klucz={self.dom.klucz}"}), 200
        )

    async def test_konfiguracja_tylko_przez_tailscale(self) -> None:
        self.assertEqual(await self._status(self.http, "/dom"), 403)
        self.assertEqual(await self._status(self.tls, "/dom", headers={"X-Skrzynka-Klucz": self.dom.klucz}), 403)
        async with self.http.get("/dom", headers=LOGIN) as odp:
            dane = await odp.json()
        self.assertEqual(dane["klucz"], self.dom.klucz)
        self.assertEqual(len(dane["odcisk"]), 64)
        # Sam klucz nie działa na porcie bez TLS.
        self.assertEqual(await self._status(self.http, "/zdrowie", headers={"X-Skrzynka-Klucz": self.dom.klucz}), 403)

    async def test_posrednik_panelu_wymaga_klucza_i_nie_przekazuje_go_dalej(self) -> None:
        widziane: list[dict[str, str]] = []

        async def panel(request: web.Request) -> web.Response:
            widziane.append(dict(request.headers))
            return web.Response(text="panel " + request.path_qs)

        app = web.Application()
        app.router.add_get("/{x:.*}", panel)
        zrodlo = TestServer(app)
        await zrodlo.start_server()
        proxy = TestClient(TestServer(aplikacja_panelu(self.dom, str(zrodlo.make_url("")))))
        await proxy.start_server()
        try:
            async with proxy.get("/?telefon=1") as odp:
                self.assertEqual(odp.status, 403)
            self.assertEqual(widziane, [])
            async with proxy.get("/?telefon=1", headers={"Cookie": f"skrzynka_klucz={self.dom.klucz}; a=1"}) as odp:
                self.assertEqual(await odp.text(), "panel /?telefon=1")
            self.assertEqual(widziane[0]["Cookie"], "a=1")
        finally:
            await proxy.close()
            await zrodlo.close()
