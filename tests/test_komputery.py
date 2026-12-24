"""Testy magazynu przesyłek /komputery (laptop, pc) w serwerze Skrzynki."""

from __future__ import annotations

import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from inbox import komputery
from inbox.cele import STREFA
from inbox.kolejka import Kolejka
from inbox.serwer import KonfigSerwera, SerwerHTTP

_LOGIN = "maciej@example.com"
_ZAPIS = {"Tailscale-User-Login": _LOGIN, "X-Skrzynka": "1"}
_ODCZYT = {"Tailscale-User-Login": _LOGIN}


class TestKomputery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.kolejka = Kolejka(self.root / "skrzynka.db")
        self.teraz = datetime(2026, 12, 24, 12, 0, tzinfo=STREFA)
        cfg = KonfigSerwera(
            ts_login=_LOGIN,
            port=0,
            pliki_dir=self.root / "pliki",
            apk_path=self.root / "skrzynka.apk",
            kafelki_path=self.root / "kafelki.json",
        )
        self.serwer = SerwerHTTP(self.kolejka, cfg)
        self.serwer.komputery._teraz_fn = lambda: self.teraz
        self.client = TestClient(TestServer(self.serwer.zbuduj_aplikacje(), host="localhost"))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.kolejka.zamknij()
        self._tmp.cleanup()

    def _cialo(self, tekst: str = "", pliki: list[tuple[str, bytes]] | None = None) -> tuple[bytes, str]:
        """Składa multipart/form-data ręcznie (aiohttp FormData bez plików wysyła urlencoded)."""
        granica = "GRANICA123"
        czesci: list[bytes] = []
        if tekst:
            czesci.append(
                f'--{granica}\r\nContent-Disposition: form-data; name="tekst"\r\n\r\n{tekst}\r\n'.encode("utf-8")
            )
        for nazwa, dane in pliki or []:
            czesci.append(
                f'--{granica}\r\nContent-Disposition: form-data; name="plik"; filename="{nazwa}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
                + dane
                + b"\r\n"
            )
        czesci.append(f"--{granica}--\r\n".encode("utf-8"))
        return b"".join(czesci), f"multipart/form-data; boundary={granica}"

    def _wyslij(self, cel: str, uid: str, tekst: str = "adres", pliki=None):
        cialo, typ = self._cialo(tekst, pliki)
        headers = {**_ZAPIS, "X-Zgloszenie-Id": uid, "Content-Type": typ}
        return self.client.post(f"/komputery/{cel}", data=cialo, headers=headers)

    async def _oczekujace(self, cel: str) -> list[dict]:
        async with self.client.get(f"/komputery/{cel}/oczekujace", headers=_ODCZYT) as resp:
            self.assertEqual(resp.status, 200)
            return (await resp.json())["przesylki"]

    # ── Autoryzacja i złe dane ──────────────────────────────────────────────

    async def test_autoryzacja_na_wszystkich_trasach(self) -> None:
        uid = str(uuid.uuid4())
        for metoda, sciezka in (
            ("GET", "/komputery"),
            ("GET", "/komputery/laptop/oczekujace"),
            ("GET", f"/komputery/laptop/{uid}/plik/0"),
        ):
            async with self.client.request(metoda, sciezka) as resp:
                self.assertEqual(resp.status, 403, f"{metoda} {sciezka}")
        cialo, typ = self._cialo("x")
        async with self.client.post(
            "/komputery/laptop", data=cialo, headers={"X-Zgloszenie-Id": uid, "X-Skrzynka": "1", "Content-Type": typ}
        ) as resp:
            self.assertEqual(resp.status, 403)
        async with self.client.delete(f"/komputery/laptop/{uid}") as resp:
            self.assertEqual(resp.status, 403)
        async with self.client.delete(f"/komputery/laptop/{uid}", headers=_ODCZYT) as resp:
            self.assertEqual(resp.status, 403, "DELETE bez X-Skrzynka")
        cialo, typ = self._cialo("x")
        async with self.client.post(
            "/komputery/laptop", data=cialo, headers={"X-Zgloszenie-Id": uid, "Content-Type": typ, **_ODCZYT}
        ) as resp:
            self.assertEqual(resp.status, 403, "POST bez X-Skrzynka")

    async def test_zly_cel_i_identyfikator(self) -> None:
        uid = str(uuid.uuid4())
        async with self.client.get("/komputery/tv/oczekujace", headers=_ODCZYT) as resp:
            self.assertEqual(resp.status, 404)
        async with self._wyslij("tv", uid) as resp:
            self.assertEqual(resp.status, 404)
        async with self.client.delete(f"/komputery/tv/{uid}", headers=_ZAPIS) as resp:
            self.assertEqual(resp.status, 404)
        async with self._wyslij("laptop", "nie-uuid") as resp:
            self.assertEqual(resp.status, 400)
        async with self.client.delete("/komputery/laptop/nie-uuid", headers=_ZAPIS) as resp:
            self.assertEqual(resp.status, 400)
        async with self.client.get(f"/komputery/laptop/{uid}/plik/abc", headers=_ODCZYT) as resp:
            self.assertEqual(resp.status, 404)
        async with self.client.get(f"/komputery/laptop/{uid}/plik/0", headers=_ODCZYT) as resp:
            self.assertEqual(resp.status, 404)

    # ── Pełny obieg ─────────────────────────────────────────────────────────

    async def test_wyslij_odbierz_potwierdz(self) -> None:
        uid = str(uuid.uuid4())
        dane = b"\x89PNG-test-bajty"
        async with self._wyslij("laptop", uid, "https://example.com/a", [("zdjecie.png", dane)]) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(await resp.json(), {"ok": True, "id": uid})

        przesylki = await self._oczekujace("laptop")
        self.assertEqual(len(przesylki), 1)
        self.assertEqual(przesylki[0]["id"], uid)
        self.assertEqual(przesylki[0]["tekst"], "https://example.com/a")
        self.assertEqual(przesylki[0]["pliki"], [{"nr": 0, "nazwa": "zdjecie.png", "rozmiar": len(dane)}])
        self.assertNotIn("dysk", przesylki[0]["pliki"][0])

        async with self.client.get(f"/komputery/laptop/{uid}/plik/0", headers=_ODCZYT) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(await resp.read(), dane)

        async with self.client.get("/komputery", headers=_ODCZYT) as resp:
            cele = (await resp.json())["cele"]
        self.assertEqual(cele["laptop"]["oczekuje"], 1)
        self.assertEqual(cele["laptop"]["widziany_s_temu"], 0)
        self.assertEqual(cele["pc"], {"widziany_s_temu": None, "oczekuje": 0})

        async with self.client.delete(f"/komputery/laptop/{uid}", headers=_ZAPIS) as resp:
            self.assertEqual(await resp.json(), {"ok": True})
        self.assertEqual(await self._oczekujace("laptop"), [])
        async with self.client.get(f"/komputery/laptop/{uid}/plik/0", headers=_ODCZYT) as resp:
            self.assertEqual(resp.status, 404)

    async def test_nazwa_pliku_bez_sciezki(self) -> None:
        uid = str(uuid.uuid4())
        async with self._wyslij("laptop", uid, "", [("../../x.png", b"abc")]) as resp:
            self.assertEqual(resp.status, 200)
        przesylki = await self._oczekujace("laptop")
        self.assertEqual(przesylki[0]["pliki"][0]["nazwa"], "x.png")
        self.assertTrue((self.root / "komputery" / "laptop" / uid / "0_x.png").is_file())

    async def test_pusta_przesylka_i_zle_pola(self) -> None:
        async with self._wyslij("pc", str(uuid.uuid4()), tekst="") as resp:
            self.assertEqual(resp.status, 400)
        async with self._wyslij("pc", str(uuid.uuid4()), tekst="x", pliki=[("a", b"1")] * 11) as resp:
            self.assertEqual(resp.status, 400)
        self.assertEqual(await self._oczekujace("pc"), [])

    async def test_powtorka_nie_duplikuje(self) -> None:
        uid = str(uuid.uuid4())
        async with self._wyslij("pc", uid) as resp:
            self.assertEqual((await resp.json())["ok"], True)
        async with self._wyslij("pc", uid) as resp:
            self.assertEqual(await resp.json(), {"ok": True, "powtorka": True})
        self.assertEqual(len(await self._oczekujace("pc")), 1)

        async with self.client.delete(f"/komputery/pc/{uid}", headers=_ZAPIS):
            pass
        async with self._wyslij("pc", uid) as resp:
            self.assertEqual(await resp.json(), {"ok": True, "powtorka": True}, "powtórka po odebraniu w ciągu doby")
        self.assertEqual(await self._oczekujace("pc"), [])

    async def test_niepelny_upload_niewidoczny(self) -> None:
        uid = str(uuid.uuid4())
        cialo = (
            b"--GRANICA\r\n"
            b'Content-Disposition: form-data; name="plik"; filename="a.bin"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n"
            b"polowa-danych"
        )
        headers = {**_ZAPIS, "X-Zgloszenie-Id": uid, "Content-Type": "multipart/form-data; boundary=GRANICA"}
        async with self.client.post("/komputery/laptop", data=cialo, headers=headers) as resp:
            self.assertNotEqual(resp.status, 200)
        self.assertEqual(await self._oczekujace("laptop"), [])
        self.assertFalse((self.root / "komputery" / "laptop" / uid).exists())

    # ── Limity ──────────────────────────────────────────────────────────────

    async def test_limit_rozmiaru_przesylki(self) -> None:
        with patch.object(komputery, "LIMIT_BAJTOW", 1000):
            async with self._wyslij("laptop", str(uuid.uuid4()), tekst="", pliki=[("a.bin", b"x" * 2000)]) as resp:
                self.assertEqual(resp.status, 413)
        self.assertEqual(await self._oczekujace("laptop"), [])

    async def test_limit_magazynu(self) -> None:
        with patch.object(komputery, "LIMIT_MAGAZYNU", 1500):
            async with self._wyslij("laptop", str(uuid.uuid4()), tekst="", pliki=[("a.bin", b"x" * 1000)]) as resp:
                self.assertEqual(resp.status, 200)
            async with self._wyslij("pc", str(uuid.uuid4()), tekst="", pliki=[("b.bin", b"y" * 1000)]) as resp:
                self.assertEqual(resp.status, 507)
                self.assertIn("blad", await resp.json())
        self.assertEqual(len(await self._oczekujace("pc")), 0)

    # ── Wygasanie ───────────────────────────────────────────────────────────

    async def test_nieodebrane_wygasaja_po_7_dniach(self) -> None:
        uid = str(uuid.uuid4())
        async with self._wyslij("laptop", uid, "stare") as resp:
            self.assertEqual(resp.status, 200)
        self.teraz += timedelta(days=6, hours=23)
        self.assertEqual(len(await self._oczekujace("laptop")), 1)
        self.teraz += timedelta(hours=2)
        self.assertEqual(await self._oczekujace("laptop"), [])
        self.assertFalse((self.root / "komputery" / "laptop" / uid).exists())

    async def test_odebrane_znikaja_po_dobie(self) -> None:
        uid = str(uuid.uuid4())
        async with self._wyslij("laptop", uid) as resp:
            self.assertEqual(resp.status, 200)
        async with self.client.delete(f"/komputery/laptop/{uid}", headers=_ZAPIS) as resp:
            self.assertEqual(resp.status, 200)
        self.teraz += timedelta(hours=12)
        async with self._wyslij("laptop", uid) as resp:
            self.assertEqual((await resp.json()).get("powtorka"), True)
        self.teraz += timedelta(days=1, minutes=1)
        async with self._wyslij("laptop", uid) as resp:
            self.assertEqual((await resp.json()), {"ok": True, "id": uid})


if __name__ == "__main__":
    unittest.main()


def test_nazwa_spoza_utf8_nie_wywraca_zapisu():
    from inbox.serwer import bezpieczna_nazwa_wyswietlana

    nazwa = bezpieczna_nazwa_wyswietlana("za\udcbf\udcf3.txt")
    nazwa.encode("utf-8")
    assert nazwa.endswith(".txt")
