"""Testy lokalnego serwera HTTP (inbox.serwer): autoryzacja, CSRF, idempotencja, limit, nazwy plików."""

from __future__ import annotations

import sys
import tempfile
import unittest
import uuid
from pathlib import Path

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from inbox.kolejka import Kolejka
from inbox.serwer import KonfigSerwera, SerwerHTTP


class TestSerwerHTTP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.kolejka = Kolejka(self.root / "skrzynka.db")
        self.pliki_dir = self.root / "pliki"
        self.apk_path = self.root / "skrzynka.apk"
        self.wywolania_callback: list[int] = []

        self.cfg = KonfigSerwera(
            ts_login="Maciej@Example.com",
            port=0,
            pliki_dir=self.pliki_dir,
            apk_path=self.apk_path,
            limit_bajtow=1024,  # 1 KB na potrzeby szybkich testów limitu
        )
        self.serwer = SerwerHTTP(
            self.kolejka,
            self.cfg,
            on_zgloszenie=self.wywolania_callback.append,
        )
        self.test_server = TestServer(self.serwer.zbuduj_aplikacje(), host="localhost")
        self.client = TestClient(self.test_server)
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.kolejka.zamknij()
        self._tmp.cleanup()

    def _headers_ok(self, uid: str | None = None) -> dict[str, str]:
        return {
            "Tailscale-User-Login": "maciej@example.com",  # inna wielkość liter
            "X-Skrzynka": "1",
            "X-Zgloszenie-Id": uid or str(uuid.uuid4()),
        }

    async def test_brak_importu_discord_i_brak_ts_login_nie_startuje(self) -> None:
        # Serwer bez SKRZYNKA_TS_LOGIN nie może wystartować.
        s_pusty = SerwerHTTP(self.kolejka, KonfigSerwera(ts_login=""))
        self.assertFalse(await s_pusty.uruchom())
        # Moduł inbox.serwer nie powinien wymagać discorda w swoich symbolach.
        import inbox.serwer as mod

        self.assertNotIn("discord", mod.__dict__)
        _ = sys.modules

    async def test_autoryzacja_tailscale_na_wszystkich_endpointach(self) -> None:
        for method, path in (("GET", "/zdrowie"), ("GET", "/apk"), ("POST", "/zgloszenie")):
            async with self.client.request(method, path) as resp:
                self.assertEqual(resp.status, 403)
            async with self.client.request(
                method, path, headers={"Tailscale-User-Login": "obcy@example.com"}
            ) as resp:
                self.assertEqual(resp.status, 403)

        # Poprawny login (bez rozróżniania wielkości liter).
        async with self.client.get(
            "/zdrowie", headers={"Tailscale-User-Login": "MACIEJ@EXAMPLE.COM"}
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(await resp.json(), {"ok": True})

    async def test_apk_404_oraz_pobieranie(self) -> None:
        auth = {"Tailscale-User-Login": "maciej@example.com"}
        async with self.client.get("/apk", headers=auth) as resp:
            self.assertEqual(resp.status, 404)

        self.apk_path.write_bytes(b"PK\x03\x04fake-apk-content")
        async with self.client.get("/apk", headers=auth) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.content_type, "application/vnd.android.package-archive")
            self.assertEqual(await resp.read(), b"PK\x03\x04fake-apk-content")

    async def test_csrf_i_brak_cors_preflight(self) -> None:
        # Brak nagłówka X-Skrzynka: 1 -> 403.
        form = aiohttp.FormData()
        form.add_field("tekst", "kup mleko")
        async with self.client.post(
            "/zgloszenie",
            data=form,
            headers={
                "Tailscale-User-Login": "maciej@example.com",
                "X-Zgloszenie-Id": str(uuid.uuid4()),
            },
        ) as resp:
            self.assertEqual(resp.status, 403)

        # Preflight CORS OPTIONS nie jest obsługiwany.
        async with self.client.options(
            "/zgloszenie",
            headers={
                "Origin": "https://zla-strona.example",
                "Access-Control-Request-Method": "POST",
            },
        ) as resp:
            self.assertEqual(resp.status, 405)
            self.assertNotIn("Access-Control-Allow-Origin", resp.headers)

    async def test_walidacja_uuid_i_puste_zgloszenie(self) -> None:
        form = aiohttp.FormData()
        form.add_field("tekst", "test")
        async with self.client.post(
            "/zgloszenie",
            data=form,
            headers={
                "Tailscale-User-Login": "maciej@example.com",
                "X-Skrzynka": "1",
                "X-Zgloszenie-Id": "to-nie-jest-uuid",
            },
        ) as resp:
            self.assertEqual(resp.status, 400)

        puste = aiohttp.FormData()
        puste.add_field("tekst", "   ")
        async with self.client.post("/zgloszenie", data=puste, headers=self._headers_ok()) as resp:
            self.assertEqual(resp.status, 400)

    async def test_idempotencja_i_brak_nadpisywania_plikow(self) -> None:
        uid = str(uuid.uuid4())
        form1 = aiohttp.FormData()
        form1.add_field("tekst", "faktura za prąd")
        form1.add_field("plik", b"pierwsza-tresc", filename="faktura.pdf", content_type="application/pdf")

        async with self.client.post("/zgloszenie", data=form1, headers=self._headers_ok(uid)) as resp:
            self.assertEqual(resp.status, 200)
            body1 = await resp.json()
            self.assertTrue(body1["ok"])
            zgl_id = body1["id"]

        rekord = self.kolejka.pobierz(zgl_id)
        assert rekord is not None
        self.assertEqual(rekord["zrodlo"], "app")
        self.assertEqual(rekord["discord_msg_id"], f"app:{uid}")
        self.assertEqual(len(rekord["pliki"]), 1)
        sciezka_pliku = Path(rekord["pliki"][0]["sciezka"])
        self.assertEqual(sciezka_pliku.read_bytes(), b"pierwsza-tresc")
        self.assertEqual(self.wywolania_callback, [zgl_id])

        # Powtórka tego samego UUID — odpowiedź 200 powtorka=True, bez nadpisania pliku i bez drugiego callbacku.
        form2 = aiohttp.FormData()
        form2.add_field("tekst", "inna tresc")
        form2.add_field("plik", b"DRUGA-TRESC", filename="faktura.pdf", content_type="application/pdf")
        async with self.client.post("/zgloszenie", data=form2, headers=self._headers_ok(uid)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(await resp.json(), {"ok": True, "powtorka": True})

        self.assertEqual(sciezka_pliku.read_bytes(), b"pierwsza-tresc")
        self.assertEqual(self.wywolania_callback, [zgl_id])

    async def test_limit_rozmiaru_413_sprzata_katalog_i_pozwala_ponowic(self) -> None:
        uid = str(uuid.uuid4())
        duzy = aiohttp.FormData()
        duzy.add_field("plik", b"X" * 2048, filename="duzy.bin", content_type="application/octet-stream")

        async with self.client.post("/zgloszenie", data=duzy, headers=self._headers_ok(uid)) as resp:
            self.assertEqual(resp.status, 413)

        # Katalog posprzątany i brak wpisu w kolejce.
        self.assertFalse((self.pliki_dir / uid).exists())
        self.assertIsNone(self.kolejka.pobierz_po_msg(f"app:{uid}"))
        self.assertEqual(self.wywolania_callback, [])

        # Ponowienie z tym samym UUID i poprawnym rozmiarem działa!
        maly = aiohttp.FormData()
        maly.add_field("plik", b"ok", filename="maly.bin", content_type="application/octet-stream")
        async with self.client.post("/zgloszenie", data=maly, headers=self._headers_ok(uid)) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertNotIn("powtorka", body)

    async def test_nazwy_plikow_z_path_traversal_i_audio(self) -> None:
        uid = str(uuid.uuid4())
        form = aiohttp.FormData()
        form.add_field("plik", b"tajne", filename="../../etc/passwd", content_type="application/octet-stream")
        form.add_field("plik", b"win", filename="..\\..\\Windows\\evil.txt", content_type="text/plain")
        form.add_field("plik", b"glos", filename="notatka.ogg", content_type="audio/ogg")

        async with self.client.post("/zgloszenie", data=form, headers=self._headers_ok(uid)) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            zgl_id = body["id"]

        rekord = self.kolejka.pobierz(zgl_id)
        assert rekord is not None
        katalog_uuid = (self.pliki_dir / uid).resolve()
        self.assertEqual(len(rekord["pliki"]), 3)
        for p in rekord["pliki"]:
            sc = Path(p["sciezka"]).resolve()
            self.assertEqual(sc.parent, katalog_uuid)
            self.assertNotIn("..", p["nazwa"])
            self.assertNotIn("/", p["nazwa"])
            self.assertNotIn("\\", p["nazwa"])
            self.assertTrue(sc.is_file())

        # Nagranie z apki oznaczone jako audio do transkrypcji.
        self.assertNotIn("audio", rekord["pliki"][0])
        self.assertTrue(rekord["pliki"][2].get("audio"))


if __name__ == "__main__":
    unittest.main()
