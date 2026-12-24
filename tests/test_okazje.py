"""Testy łowcy okazji (OLX, Pepper, /okazje) z atrapami odpowiedzi – bez sieci."""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from inbox import okazje
from inbox.kolejka import Kolejka
from inbox.serwer import KonfigSerwera, SerwerHTTP

_LOGIN = "maciej@example.com"
_ZAPIS = {"Tailscale-User-Login": _LOGIN, "X-Skrzynka": "1"}
_ODCZYT = {"Tailscale-User-Login": _LOGIN}
_TERAZ = 1_800_000_000.0
_DZIEN = 86400

_OLX_STRONA_1 = {
    "data": [
        {
            "id": 1,
            "url": "https://www.olx.pl/d/oferta/rower-ID1.html",
            "title": "Rower górski",
            "created_time": "2026-12-24T10:00:00+01:00",
            "location": {"city": {"name": "Kraków"}},
            "params": [{"key": "price", "value": {"value": 250, "currency": "PLN"}}],
        },
        {
            "id": 2,
            "url": "/d/oferta/rower-ID2.html",
            "title": "Rower miejski",
            "created_time": "2026-12-24T10:01:00+01:00",
            "location": {"city": {"name": "Gdańsk"}},
            "params": [{"key": "price", "value": {"value": "1 299,00", "currency": "PLN"}}],
        },
        {"id": 3, "url": "https://evil.example.com/x", "title": "Obcy adres", "params": []},
        {"id": 4, "url": "https://olx.pl.evil.com/x", "title": "Podszywanie", "params": []},
        {"id": 5, "url": "https://olx.pl@evil.com/x", "title": "Userinfo", "params": []},
    ]
}

_PEPPER_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:pepper="http://www.pepper.com/rss"><channel>
<item>
  <title>Słuchawki Sony WH-1000XM4 promocja</title>
  <link>https://www.pepper.pl/promocje/abc-1</link>
  <guid>https://www.pepper.pl/promocje/abc-1</guid>
  <pubDate>Thu, 24 Dec 2026 10:00:00 +0100</pubDate>
  <pepper:merchant price="1 299,99zł">Sklep</pepper:merchant>
</item>
<item>
  <title>Słuchawki Sony bez ceny</title>
  <link>https://www.pepper.pl/promocje/abc-2</link>
  <guid>abc-2</guid>
</item>
<item>
  <title>Sony WH-1000XM4 tani głośnik</title>
  <link>https://evil.example.com/abc-3</link>
  <guid>abc-3</guid>
</item>
</channel></rss>
""".encode("utf-8")


class _Strumien:
    def __init__(self, dane: bytes) -> None:
        self._dane = dane

    async def iter_chunked(self, rozmiar: int):  # type: ignore[no-untyped-def]
        for i in range(0, len(self._dane), rozmiar):
            yield self._dane[i : i + rozmiar]


class _Odpowiedz:
    def __init__(self, status: int, dane: bytes) -> None:
        self.status = status
        self.content = _Strumien(dane)

    async def __aenter__(self) -> _Odpowiedz:
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False


class _Sesja:
    """Atrapa ClientSession: zwraca z góry ustaloną odpowiedź i liczy zapytania."""

    def __init__(self, status: int, dane: bytes = b"") -> None:
        self.status = status
        self.dane = dane
        self.wywolania: list[str] = []

    def get(self, url: str, **_kwargs: Any) -> _Odpowiedz:
        self.wywolania.append(url)
        return _Odpowiedz(self.status, self.dane)


class TestParsowanie(unittest.TestCase):
    def test_olx_zwraca_oferty_z_cenami_i_miastem(self) -> None:
        wynik = okazje._parsuj_olx(_OLX_STRONA_1)
        self.assertEqual([w["id_zewnetrzne"] for w in wynik], ["1", "2"])
        self.assertEqual(wynik[0]["cena"], 250.0)
        self.assertEqual(wynik[0]["miejsce"], "Kraków")
        self.assertEqual(wynik[1]["cena"], 1299.0)
        self.assertEqual(wynik[1]["url"], "https://www.olx.pl/d/oferta/rower-ID2.html")

    def test_olx_bez_listy_danych_to_blad_serwisu(self) -> None:
        with self.assertRaises(okazje._BladSerwisu):
            okazje._parsuj_olx({"blad": 1})

    def test_olx_obca_waluta_daje_brak_ceny(self) -> None:
        dane = {"data": [{"id": 9, "url": "https://www.olx.pl/x", "title": "Coś", "params": [
            {"key": "price", "value": {"value": 40, "currency": "EUR"}}]}]}
        self.assertIsNone(okazje._parsuj_olx(dane)[0]["cena"])

    def test_pepper_czyta_cene_z_namespace_i_odrzuca_obce_adresy(self) -> None:
        wynik = okazje._parsuj_pepper(_PEPPER_RSS)
        self.assertEqual([w["id_zewnetrzne"] for w in wynik], [
            "https://www.pepper.pl/promocje/abc-1", "abc-2"])
        self.assertEqual(wynik[0]["cena"], 1299.99)
        self.assertIsNone(wynik[1]["cena"])

    def test_pepper_odrzuca_dtd(self) -> None:
        zlosliwy = b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY e "x">]><rss/>'
        with self.assertRaises(ValueError):
            okazje._parsuj_pepper(zlosliwy)

    def test_adres_tylko_https_z_dozwolona_domena(self) -> None:
        dobre = "https://www.olx.pl/d/oferta/x.html"
        self.assertTrue(okazje._adres_dozwolony(dobre, okazje.DOMENY_OLX))
        self.assertTrue(okazje._adres_dozwolony("https://www.otomoto.pl/x", okazje.DOMENY_OLX))
        for zly in (
            "https://olx.pl.evil.com/x",
            "https://evil-olx.pl/x",
            "https://olx.pl@evil.com/x",
            "http://www.olx.pl/x",
            "javascript:alert(1)",
            "https://www.olx.pl/x\r\nX-Evil: 1",
            "",
        ):
            self.assertFalse(okazje._adres_dozwolony(zly, okazje.DOMENY_OLX), zly)

    def test_cena_z_tekstu(self) -> None:
        self.assertEqual(okazje._cena_z_tekstu("49,99zł"), 49.99)
        self.assertEqual(okazje._cena_z_tekstu("1\xa0299,00 zł"), 1299.0)
        self.assertEqual(okazje._cena_z_tekstu("1.299,00zł"), 1299.0)
        self.assertIsNone(okazje._cena_z_tekstu("za darmo"))

    def test_filtry_cena_i_wykluczenia(self) -> None:
        szukanie = {"zrodlo": "olx", "fraza": "rower", "cena_min": 100.0, "cena_max": 500.0,
                    "wyklucz": "uszkodzony, dziecięcy"}
        tanio = {"tytul": "Rower", "cena": 50.0}
        ok = {"tytul": "Rower miejski", "cena": 250.0}
        bez_ceny = {"tytul": "Rower bez ceny", "cena": None}
        wykluczony = {"tytul": "Rower uszkodzony", "cena": 250.0}
        self.assertFalse(okazje._pasuje(szukanie, tanio))
        self.assertTrue(okazje._pasuje(szukanie, ok))
        self.assertTrue(okazje._pasuje(szukanie, bez_ceny))
        self.assertFalse(okazje._pasuje(szukanie, wykluczony))

    def test_pepper_wymaga_wszystkich_slow_we_tytule(self) -> None:
        szukanie = {"zrodlo": "pepper", "fraza": "Sony WH-1000XM4", "cena_min": None, "cena_max": None,
                    "wyklucz": ""}
        self.assertTrue(okazje._pasuje(szukanie, {"tytul": "SONY wh-1000xm4 promocja", "cena": None}))
        self.assertFalse(okazje._pasuje(szukanie, {"tytul": "Sony WH-1000", "cena": None}))


class TestOkazje(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.kolejka = Kolejka(self.root / "skrzynka.db")
        self.teraz = _TERAZ
        self.wyslane: list[str] = []
        cfg = KonfigSerwera(
            ts_login=_LOGIN,
            port=0,
            pliki_dir=self.root / "pliki",
            apk_path=self.root / "skrzynka.apk",
            kafelki_path=self.root / "kafelki.json",
        )

        async def powiadom(tekst: str) -> None:
            self.wyslane.append(tekst)

        self.serwer = SerwerHTTP(self.kolejka, cfg, powiadom_okazje=powiadom)
        self.okazje = self.serwer.okazje
        self.okazje._teraz_fn = lambda: self.teraz
        self.okazje._odstep_s = 0.0
        self.client = TestClient(TestServer(self.serwer.zbuduj_aplikacje(), host="localhost"))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.kolejka.zamknij()
        self._tmp.cleanup()

    def _odpowiedz_olx(self, strona: dict[str, Any]) -> None:
        async def fake(serwis: str, url: str, params: dict[str, str] | None = None) -> bytes:
            return json.dumps(strona).encode("utf-8")

        self.okazje._pobierz = fake  # type: ignore[method-assign]

    async def _dodaj(self, zrodlo: str = "olx", fraza: str = "rower", **pola: Any) -> int:
        resp = await self.client.post(
            "/okazje/api", json={"fraza": fraza, "zrodlo": zrodlo, **pola}, headers=_ZAPIS
        )
        self.assertEqual(resp.status, 201)
        return (await resp.json())["id"]

    def _liczba_trafien(self) -> int:
        with contextlib.closing(self.okazje._polacz()) as db:
            return db.execute("SELECT COUNT(*) FROM trafienia").fetchone()[0]

    # ── Przebiegi ─────────────────────────────────────────────────────────

    async def test_pierwszy_przebieg_zapisuje_bez_powiadomienia(self) -> None:
        await self._dodaj()
        self._odpowiedz_olx(_OLX_STRONA_1)
        await self.okazje.przebieg()
        self.assertEqual(self.wyslane, [])
        self.assertEqual(self._liczba_trafien(), 2)

    async def test_kolejny_przebieg_powiadamia_tylko_nowe_i_deduplikuje(self) -> None:
        await self._dodaj()
        self._odpowiedz_olx(_OLX_STRONA_1)
        await self.okazje.przebieg()

        kolejna = {"data": _OLX_STRONA_1["data"][:2] + [
            {"id": 7, "url": "https://www.olx.pl/d/oferta/nowy.html", "title": "Rower nowy",
             "params": [{"key": "price", "value": {"value": 300, "currency": "PLN"}}]}]}
        self._odpowiedz_olx(kolejna)
        await self.okazje.przebieg()
        self.assertEqual(len(self.wyslane), 1)
        self.assertIn("Rower nowy", self.wyslane[0])
        self.assertIn("nowe: 1", self.wyslane[0])
        self.assertEqual(self._liczba_trafien(), 3)

        await self.okazje.przebieg()  # ten sam wynik: nic nowego
        self.assertEqual(len(self.wyslane), 1)
        self.assertEqual(self._liczba_trafien(), 3)

    async def test_powiadomienie_ma_max_piec_pozycji_i_licznik(self) -> None:
        await self._dodaj()
        self._odpowiedz_olx({"data": []})
        await self.okazje.przebieg()
        ofert = [{"id": i, "url": f"https://www.olx.pl/d/oferta/{i}.html", "title": f"Rower {i}", "params": []}
                 for i in range(8)]
        self._odpowiedz_olx({"data": ofert})
        await self.okazje.przebieg()
        self.assertEqual(len(self.wyslane), 1)
        self.assertIn("i jeszcze 3", self.wyslane[0])
        self.assertIn("<https://www.olx.pl/d/oferta/0.html>", self.wyslane[0])

    async def test_pepper_jeden_pobrany_rss_dla_wszystkich_szukan(self) -> None:
        await self._dodaj(zrodlo="pepper", fraza="Sony WH-1000XM4")
        await self._dodaj(zrodlo="pepper", fraza="Słuchawki")
        wywolania: list[str] = []

        async def fake(serwis: str, url: str, params: dict[str, str] | None = None) -> bytes:
            wywolania.append(serwis)
            return _PEPPER_RSS

        self.okazje._pobierz = fake  # type: ignore[method-assign]
        await self.okazje.przebieg()
        self.assertEqual(wywolania, ["pepper"])
        self.assertEqual(self._liczba_trafien(), 3)  # 1 trafienie dla „Sony WH-1000XM4” + 2 dla „Słuchawki”

    async def test_blad_jednego_szukania_nie_przerywa_petli(self) -> None:
        await self._dodaj(fraza="rower")
        await self._dodaj(fraza="krzesło")

        async def fake(serwis: str, url: str, params: dict[str, str] | None = None) -> bytes:
            if params and params.get("query") == "rower":
                raise okazje._BladSerwisu("Nieczytelna odpowiedź OLX.")
            return json.dumps({"data": [{"id": 1, "url": "https://www.olx.pl/a.html",
                                         "title": "Krzesło", "params": []}]}).encode("utf-8")

        self.okazje._pobierz = fake  # type: ignore[method-assign]
        await self.okazje.przebieg()
        stan = await (await self.client.get("/okazje/api", headers=_ODCZYT)).json()
        bledy = {s["fraza"]: s["blad"] for s in stan["szukania"]}
        self.assertIn("Nieczytelna", bledy["rower"])
        self.assertEqual(bledy["krzesło"], "")
        self.assertEqual(self._liczba_trafien(), 1)

    async def test_429_wstrzymuje_serwis_na_dwie_godziny(self) -> None:
        await self._dodaj(fraza="rower")
        await self._dodaj(fraza="krzesło")
        sesja = _Sesja(429)
        self.okazje._pobierz_sesje = lambda: sesja  # type: ignore[method-assign]
        await self.okazje.przebieg()
        self.assertEqual(len(sesja.wywolania), 1, "drugie szukanie nie może iść do sieci")
        self.assertIn("olx", self.okazje._wstrzymane_do)
        self.assertGreater(self.okazje._wstrzymane_do["olx"] - time.monotonic(), 7000)
        stan = await (await self.client.get("/okazje/api", headers=_ODCZYT)).json()
        self.assertIn("429", stan["szukania"][0]["blad"])
        self.assertIn("olx", stan["wstrzymane_s"])

    async def test_odpowiedz_powyzej_5_mb_jest_odrzucona(self) -> None:
        sesja = _Sesja(200, b"x" * (5 * 1024 * 1024 + 1))
        self.okazje._pobierz_sesje = lambda: sesja  # type: ignore[method-assign]
        with self.assertRaises(okazje._BladSerwisu):
            await self.okazje._pobierz("olx", okazje.OLX_URL)

    async def test_purge_kasuje_trafienia_nieobecne_ponad_60_dni(self) -> None:
        szukanie_id = await self._dodaj()
        with contextlib.closing(self.okazje._polacz()) as db, db:
            db.execute(
                "INSERT INTO trafienia (szukanie_id, id_zewnetrzne, tytul, cena, url, znalezione, "
                "ostatnio_widziane) VALUES (?, 'stare', 'Stary', 1, 'https://www.olx.pl/s', ?, ?)",
                (szukanie_id, self.teraz - 70 * _DZIEN, self.teraz - 61 * _DZIEN),
            )
        self._odpowiedz_olx({"data": []})
        await self.okazje.przebieg()
        self.assertEqual(self._liczba_trafien(), 0)

    # ── Trasy ─────────────────────────────────────────────────────────────

    async def test_sprawdz_teraz_ma_limit_60_sekund(self) -> None:
        await self._dodaj()
        self._odpowiedz_olx({"data": []})
        resp = await self.client.post("/okazje/api/sprawdz", headers=_ZAPIS)
        self.assertEqual(resp.status, 202)
        await asyncio.gather(*list(self.okazje._zadania))
        resp = await self.client.post("/okazje/api/sprawdz", headers=_ZAPIS)
        self.assertEqual(resp.status, 429)

    async def test_strona_okazje_bez_innerhtml(self) -> None:
        resp = await self.client.get("/okazje", headers=_ODCZYT)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "text/html")
        body = await resp.text()
        self.assertIn('href="/start"', body)
        self.assertIn("textContent", body)
        self.assertNotIn("innerHTML", body)

    async def test_start_ma_kafel_do_okazji(self) -> None:
        start = (Path(okazje.__file__).parent / "start.html").read_text(encoding="utf-8")
        self.assertIn('href="/okazje"', start)

    async def test_autoryzacja_na_wszystkich_trasach(self) -> None:
        trasy = [
            ("GET", "/okazje", None),
            ("GET", "/okazje/api", None),
            ("POST", "/okazje/api", {"fraza": "rower", "zrodlo": "olx"}),
            ("POST", "/okazje/api/sprawdz", None),
            ("PUT", "/okazje/api/1", {"aktywne": False}),
            ("DELETE", "/okazje/api/1", None),
        ]
        for metoda, sciezka, cialo in trasy:
            resp = await self.client.request(metoda, sciezka, json=cialo, headers={
                "Tailscale-User-Login": "obcy@example.com", "X-Skrzynka": "1"})
            self.assertEqual(resp.status, 403, f"{metoda} {sciezka}")

    async def test_zapisy_wymagaja_naglowka_x_skrzynka(self) -> None:
        resp = await self.client.post("/okazje/api", json={"fraza": "rower", "zrodlo": "olx"},
                                      headers=_ODCZYT)
        self.assertEqual(resp.status, 403)
        resp = await self.client.post("/okazje/api/sprawdz", headers=_ODCZYT)
        self.assertEqual(resp.status, 403)

    async def test_walidacja_wejscia(self) -> None:
        zle = [
            {"fraza": "a", "zrodlo": "olx"},
            {"fraza": "x" * 81, "zrodlo": "olx"},
            {"fraza": "rower", "zrodlo": "allegro"},
            {"fraza": "rower", "zrodlo": "olx", "cena_min": -1},
            {"fraza": "rower", "zrodlo": "olx", "cena_max": True},
            {"fraza": "rower", "zrodlo": "olx", "cena_min": "12"},
            {"fraza": "rower", "zrodlo": "olx", "cena_min": 10, "cena_max": 5},
            {"fraza": "rower", "zrodlo": "olx", "wyklucz": "x" * 201},
            {"fraza": "rower", "zrodlo": "olx", "aktywne": "tak"},
        ]
        for cialo in zle:
            resp = await self.client.post("/okazje/api", json=cialo, headers=_ZAPIS)
            self.assertEqual(resp.status, 400, cialo)
        resp = await self.client.post("/okazje/api", data="{nie json", headers=_ZAPIS)
        self.assertEqual(resp.status, 400)

    async def test_limit_30_szukan(self) -> None:
        for i in range(okazje.MAX_SZUKAN):
            await self._dodaj(fraza=f"rower {i}")
        resp = await self.client.post("/okazje/api", json={"fraza": "rower", "zrodlo": "olx"}, headers=_ZAPIS)
        self.assertEqual(resp.status, 409)

    async def test_edycja_wlaczenie_i_usuniecie(self) -> None:
        szukanie_id = await self._dodaj(wyklucz="Uszkodzony,  ")
        stan = await (await self.client.get("/okazje/api", headers=_ODCZYT)).json()
        self.assertEqual(stan["szukania"][0]["wyklucz"], "uszkodzony")

        resp = await self.client.put(f"/okazje/api/{szukanie_id}", json={"aktywne": False}, headers=_ZAPIS)
        self.assertEqual(resp.status, 200)

        resp = await self.client.put(f"/okazje/api/{szukanie_id}", json={"cena_max": 900}, headers=_ZAPIS)
        self.assertEqual(resp.status, 200)
        stan = await (await self.client.get("/okazje/api", headers=_ODCZYT)).json()
        self.assertFalse(stan["szukania"][0]["aktywne"])
        self.assertEqual(stan["szukania"][0]["cena_max"], 900.0)

        resp = await self.client.delete(f"/okazje/api/{szukanie_id}", headers=_ZAPIS)
        self.assertEqual(resp.status, 200)
        resp = await self.client.delete(f"/okazje/api/{szukanie_id}", headers=_ZAPIS)
        self.assertEqual(resp.status, 404)
        resp = await self.client.put(f"/okazje/api/{szukanie_id}", json={"aktywne": True}, headers=_ZAPIS)
        self.assertEqual(resp.status, 404)

    async def test_edycja_kryteriow_i_wlaczenie_wraca_do_cichego_pierwszego_przebiegu(self) -> None:
        szukanie_id = await self._dodaj()
        self._odpowiedz_olx(_OLX_STRONA_1)
        await self.okazje.przebieg()
        stan = await (await self.client.get("/okazje/api", headers=_ODCZYT)).json()
        self.assertIsNotNone(stan["szukania"][0]["ostatnie_sprawdzenie"])

        await self.client.put(f"/okazje/api/{szukanie_id}", json={"cena_min": 500}, headers=_ZAPIS)
        stan = await (await self.client.get("/okazje/api", headers=_ODCZYT)).json()
        self.assertIsNone(stan["szukania"][0]["ostatnie_sprawdzenie"])

        self._odpowiedz_olx(_OLX_STRONA_1)
        await self.okazje.przebieg()
        self.assertEqual(self.wyslane, [], "po zmianie kryteriów pierwszy przebieg jest cichy")

    async def test_usuniecie_szukania_usuwa_trafienia(self) -> None:
        szukanie_id = await self._dodaj()
        self._odpowiedz_olx(_OLX_STRONA_1)
        await self.okazje.przebieg()
        self.assertEqual(self._liczba_trafien(), 2)
        await self.client.delete(f"/okazje/api/{szukanie_id}", headers=_ZAPIS)
        self.assertEqual(self._liczba_trafien(), 0)

    async def test_stan_zwraca_szukania_i_trafienia(self) -> None:
        await self._dodaj()
        self._odpowiedz_olx(_OLX_STRONA_1)
        await self.okazje.przebieg()
        dane = await (await self.client.get("/okazje/api", headers=_ODCZYT)).json()
        self.assertTrue(dane["ok"])
        self.assertEqual(len(dane["szukania"]), 1)
        self.assertEqual(len(dane["trafienia"]), 2)
        self.assertEqual(dane["trafienia"][0]["szukanie_fraza"], "rower")


class TestAdresyWTrafieniach(unittest.TestCase):
    """Złośliwe adresy nie trafiają do bazy – sprawdzamy to na poziomie parsera."""

    def test_zlosliwy_adres_w_pepper_jest_pomijany(self) -> None:
        rss = _PEPPER_RSS.replace(b"https://www.pepper.pl/promocje/abc-1", b"javascript:alert(1)")
        wynik = okazje._parsuj_pepper(rss)
        self.assertEqual([w["id_zewnetrzne"] for w in wynik], ["abc-2"])


if __name__ == "__main__":
    unittest.main()
