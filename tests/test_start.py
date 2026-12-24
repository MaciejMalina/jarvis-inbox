"""Testy strony Start i proxy do panelu (GET /start, GET /start/stan, POST /start/serwer/{akcja})."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inbox.kolejka import Kolejka
from inbox.serwer import DOZWOLONE_POLA_DASH, KonfigSerwera, SerwerHTTP, wczytaj_kafelki


class _AtrapaPanelu:
    """Prosta atrapa jarvis-panel na aiohttp na potrzeby testów."""

    def __init__(self) -> None:
        self.dash_status = 200
        self.dash_payload: dict[str, Any] = {
            "now": 1735000000.0,
            "config": {"wake_min": 2, "ui": "abc123"},
            "serwer": {"ok": True, "data": {"up": True, "n8n": True, "since": 1734990000.0, "waking_since": None}},
            "malinka": {"ok": True, "data": {"temp": 48.5, "mem_used_pct": 42, "load": 0.31}},
            "pogoda": {"ok": True, "data": {"temp": 11.2, "feels": 9.8, "code": 2, "wind": 12.0, "days": []}},
            "kuma": {"ok": True, "data": {"total": 5, "up": 4, "down": ["Nextcloud"], "pending": []}},
            "todo": {"ok": True, "data": {"tasks": [{"id": 1, "title": "Kupić mleko", "due": None, "lista": "zakupy"}]}},
            "pcs": {"ok": True, "data": [{"id": "gaming", "online": True}]},
            "gniazda": {"ok": True, "data": [{"id": "monitor", "on": True}]},
            "panel": {"ts": 1735000000.0},
        }
        self.serwer_status = 200
        self.serwer_odp: dict[str, Any] = {"ok": True, "msg": "Wykonano w panelu"}
        self.odebrane_akcje: list[dict[str, Any]] = []
        self._server: TestServer | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_get("/api/dash", self._dash)
        app.router.add_post("/api/serwer/{akcja}", self._serwer_akcja)
        self._server = TestServer(app, host="127.0.0.1")
        await self._server.start_server()
        return str(self._server.make_url("")).rstrip("/")

    async def stop(self) -> None:
        if self._server is not None:
            await self._server.close()
            self._server = None

    async def _dash(self, _request: web.Request) -> web.Response:
        return web.json_response(self.dash_payload, status=self.dash_status)

    async def _serwer_akcja(self, request: web.Request) -> web.Response:
        surowe = await request.read()
        self.odebrane_akcje.append(
            {
                "akcja": request.match_info["akcja"],
                "content_type": request.headers.get("Content-Type", ""),
                "token": request.headers.get("X-Panel-Token"),
                "body_raw": surowe,
                "body_json": json.loads(surowe.decode("utf-8")) if surowe else None,
            }
        )
        return web.json_response(self.serwer_odp, status=self.serwer_status)


class TestStartSerwer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.kolejka = Kolejka(self.root / "skrzynka.db")
        self.kafelki_path = self.root / "kafelki.json"
        self.panel = _AtrapaPanelu()
        self.panel_url = await self.panel.start()

        self.client: TestClient | None = None
        await self._uruchom_serwer(panel_url=self.panel_url, panel_token="tajny-token-panelu")

    async def asyncTearDown(self) -> None:
        if self.client is not None:
            await self.client.close()
        await self.panel.stop()
        self.kolejka.zamknij()
        self._tmp.cleanup()

    async def _uruchom_serwer(self, panel_url: str, panel_token: str = "") -> None:
        if self.client is not None:
            await self.client.close()
        cfg = KonfigSerwera(
            ts_login="Maciej@Example.com",
            port=0,
            pliki_dir=self.root / "pliki",
            apk_path=self.root / "skrzynka.apk",
            kafelki_path=self.kafelki_path,
            panel_url=panel_url,
            panel_token=panel_token,
        )
        serwer = SerwerHTTP(self.kolejka, cfg)
        test_server = TestServer(serwer.zbuduj_aplikacje(), host="localhost")
        self.client = TestClient(test_server)
        await self.client.start_server()

    def _auth(self) -> dict[str, str]:
        return {"Tailscale-User-Login": "maciej@example.com"}

    def _post_headers(self) -> dict[str, str]:
        return {
            "Tailscale-User-Login": "MACIEJ@example.com",
            "X-Skrzynka": "1",
        }

    async def test_autoryzacja_na_wszystkich_trasach_start(self) -> None:
        assert self.client is not None
        for method, path in (
            ("GET", "/start"),
            ("GET", "/start/stan"),
            ("POST", "/start/serwer/wake"),
        ):
            async with self.client.request(method, path) as resp:
                self.assertEqual(resp.status, 403, f"Brak nagłówka dla {method} {path}")
            async with self.client.request(
                method, path, headers={"Tailscale-User-Login": "obcy@example.com", "X-Skrzynka": "1"}
            ) as resp:
                self.assertEqual(resp.status, 403, f"Zły login dla {method} {path}")

    async def test_post_serwer_wymaga_naglowka_x_skrzynka(self) -> None:
        assert self.client is not None
        async with self.client.post("/start/serwer/wake", headers=self._auth()) as resp:
            self.assertEqual(resp.status, 403)
        self.assertEqual(self.panel.odebrane_akcje, [])

    async def test_post_serwer_zla_akcja_zwraca_404(self) -> None:
        assert self.client is not None
        for zla in ("shutdown", "sync", "restart", "invalid"):
            async with self.client.post(f"/start/serwer/{zla}", headers=self._post_headers()) as resp:
                self.assertEqual(resp.status, 404, f"Oczekiwano 404 dla akcji {zla}")
        self.assertEqual(self.panel.odebrane_akcje, [])

    async def test_get_start_zwraca_html_bez_innerhtml(self) -> None:
        assert self.client is not None
        async with self.client.get("/start", headers=self._auth()) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.content_type, "text/html")
            body = await resp.text()
            self.assertIn("<title>Jarvis</title>", body)
            self.assertIn("prefers-color-scheme", body)
            self.assertIn("visibilityState", body)
            self.assertNotIn("innerHTML", body)

    async def test_get_start_stan_przekazuje_tylko_dozwolone_pola_i_kafelki(self) -> None:
        assert self.client is not None
        self.kafelki_path.write_text(
            json.dumps(
                [
                    {"nazwa": "Nextcloud", "url": "https://nc.example.ts.net", "ikona": "☁️"},
                    {"nazwa": "Lokalny", "url": "http://192.0.2.10:8080/ui", "ikona": "🛠️"},
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        async with self.client.get("/start/stan", headers=self._auth()) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()

        self.assertTrue(body["ok"])
        self.assertTrue(body["panel_ok"])
        self.assertEqual(set(body["dane"].keys()), set(DOZWOLONE_POLA_DASH))
        self.assertNotIn("pcs", body["dane"])
        self.assertNotIn("gniazda", body["dane"])
        self.assertNotIn("config", body["dane"])
        self.assertNotIn("panel", body["dane"])
        self.assertEqual(body["dane"]["serwer"]["data"]["up"], True)
        self.assertEqual(body["dane"]["malinka"]["data"]["temp"], 48.5)
        self.assertEqual(len(body["kafelki"]), 2)
        self.assertEqual(body["kafelki"][0]["nazwa"], "Nextcloud")

    async def test_panel_niedostepny_zwraca_200_panel_ok_false_i_kafelki(self) -> None:
        self.kafelki_path.write_text(
            json.dumps([{"nazwa": "Home", "url": "https://home.example.ts.net", "ikona": "🏠"}]),
            encoding="utf-8",
        )
        await self.panel.stop()

        assert self.client is not None
        async with self.client.get("/start/stan", headers=self._auth()) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()

        self.assertTrue(body["ok"])
        self.assertFalse(body["panel_ok"])
        self.assertEqual(body["dane"], {})
        self.assertEqual(len(body["kafelki"]), 1)
        self.assertEqual(body["kafelki"][0]["nazwa"], "Home")

        # Akcja serwera przy niedostępnym panelu zwraca 502.
        async with self.client.post("/start/serwer/wake", headers=self._post_headers()) as resp:
            self.assertEqual(resp.status, 502)
            err = await resp.json()
            self.assertFalse(err["ok"])

    async def test_filtrowanie_kafelkow_schematy_i_uszkodzony_plik(self) -> None:
        # Brak pliku -> pusta lista.
        self.assertEqual(wczytaj_kafelki(self.root / "nie_istnieje.json"), [])

        # Zły JSON -> pusta lista.
        self.kafelki_path.write_text("{uszkodzony json", encoding="utf-8")
        self.assertEqual(wczytaj_kafelki(self.kafelki_path), [])

        # Nie-lista -> pusta lista.
        self.kafelki_path.write_text('{"nazwa": "X", "url": "https://ok.example"}', encoding="utf-8")
        self.assertEqual(wczytaj_kafelki(self.kafelki_path), [])

        # Mieszanka poprawnych i niebezpiecznych / niekompletnych wpisów.
        dane = [
            {"nazwa": "HTTPS OK", "url": "https://ok.example:8443/app", "ikona": "✅"},
            {"nazwa": "HTTP OK", "url": "http://10.0.0.5:3001", "ikona": "📊"},
            {"nazwa": "XSS JS", "url": "javascript:alert(1)", "ikona": "💀"},
            {"nazwa": "Plik", "url": "file:///etc/passwd", "ikona": "📁"},
            {"nazwa": "Data", "url": "data:text/html,<h1>x</h1>", "ikona": "⚠️"},
            {"nazwa": "Intent", "url": "intent://scan/#Intent;end", "ikona": "📱"},
            {"nazwa": "FTP", "url": "ftp://serwer.local/plik", "ikona": "📦"},
            {"nazwa": "Pusty host", "url": "https://", "ikona": "❓"},
            {"nazwa": "", "url": "https://bez-nazwy.example", "ikona": "❓"},
            "nie-slownik",
        ]
        self.kafelki_path.write_text(json.dumps(dane), encoding="utf-8")

        assert self.client is not None
        async with self.client.get("/start/stan", headers=self._auth()) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()

        self.assertEqual(
            body["kafelki"],
            [
                {"nazwa": "HTTPS OK", "url": "https://ok.example:8443/app", "ikona": "✅"},
                {"nazwa": "HTTP OK", "url": "http://10.0.0.5:3001", "ikona": "📊"},
            ],
        )

    async def test_post_serwer_przekazuje_token_i_akcje_oraz_brak_tokenu(self) -> None:
        assert self.client is not None
        for akcja in ("wake", "sleep", "reboot"):
            async with self.client.post(f"/start/serwer/{akcja}", headers=self._post_headers()) as resp:
                self.assertEqual(resp.status, 200)
                body = await resp.json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["msg"], "Wykonano w panelu")

        self.assertEqual([x["akcja"] for x in self.panel.odebrane_akcje], ["wake", "sleep", "reboot"])
        for wpis in self.panel.odebrane_akcje:
            self.assertTrue(wpis["content_type"].lower().startswith("application/json"))
            self.assertEqual(wpis["body_json"], {})
            self.assertEqual(wpis["token"], "tajny-token-panelu")

        # Bez PANEL_TOKEN nagłówek X-Panel-Token nie powinien być wysyłany.
        self.panel.odebrane_akcje.clear()
        await self._uruchom_serwer(panel_url=self.panel_url, panel_token="")
        async with self.client.post("/start/serwer/wake", headers=self._post_headers()) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(len(self.panel.odebrane_akcje), 1)
        self.assertIsNone(self.panel.odebrane_akcje[0]["token"])


if __name__ == "__main__":
    unittest.main()
