"""Testy generowania odpowiedzi, źródeł, autoryzacji HTTP, współbieżności i harmonogramu (pamiec.odpowiedz, pamiec.serwer)."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pamiec.indeks import BazaPamieci, indeksuj
from pamiec.nextcloud import PlikNC
from pamiec.odpowiedz import BRAK_ODPOWIEDZI, odpowiedz_na_pytanie, parsuj_odpowiedz
from pamiec.serwer import KonfigPamieci, SerwerPamieci
from pamiec.szukaj import WynikSzukania


def _frag(idx: int, sciezka: str, fileid: str, tekst: str = "treść") -> WynikSzukania:
    return WynikSzukania(
        fragment_id=idx,
        plik_id=idx,
        sciezka=sciezka,
        fileid=fileid,
        tekst=tekst,
        wynik_rrf=0.05,
        podobienstwo=0.9,
    )


class TestOdpowiedzIZrodla(unittest.IsolatedAsyncioTestCase):
    def test_parsowanie_think_cytatow_i_braku_odpowiedzi(self) -> None:
        fragmenty = [
            _frag(1, "Notatki/auto.md", "101", "Polisa do 15 maja."),
            _frag(2, "Notatki/auto.md", "101", "Przegląd do czerwca."),
            _frag(3, "Notatki/dom.md", "202", "Kocioł serwisowany jesienią."),
            _frag(4, "Notatki/ogrod.md", "303", "Trawnik koszony w soboty."),
            _frag(5, "Notatki/inne.md", "404", "Inne dane."),
        ]

        # Usuwa <think>...</think> i wybiera tylko cytowane pliki (z deduplikacją).
        w1 = parsuj_odpowiedz(
            "<think>analiza wewnętrzna</think>\nPolisa jest ważna do 15 maja [1][2], a kocioł jesienią [3].",
            fragmenty,
            link_baza="https://chmura.example/",
            nc_url="http://nc.example",
        )
        self.assertEqual(w1["odpowiedz"], "Polisa jest ważna do 15 maja [1][2], a kocioł jesienią [3].")
        self.assertEqual(len(w1["zrodla"]), 2)
        self.assertEqual(
            w1["zrodla"][0],
            {"nazwa": "auto.md", "sciezka": "Notatki/auto.md", "link": "https://chmura.example/f/101"},
        )
        self.assertEqual(w1["zrodla"][1]["link"], "https://chmura.example/f/202")

        # Brak cytatów -> top 3 unikalne pliki, z fallbackiem do NC_URL.
        w2 = parsuj_odpowiedz(
            "Polisa jest ważna do 15 maja.",
            fragmenty,
            link_baza="",
            nc_url="http://nc.example/",
        )
        self.assertEqual([z["sciezka"] for z in w2["zrodla"]], ["Notatki/auto.md", "Notatki/dom.md", "Notatki/ogrod.md"])
        self.assertEqual(w2["zrodla"][0]["link"], "http://nc.example/f/101")

        # "Nie znalazłem tego w notatkach." -> zrodla = [].
        w3 = parsuj_odpowiedz(
            f"<think>brak danych</think>{BRAK_ODPOWIEDZI}",
            fragmenty,
            link_baza="https://chmura.example",
        )
        self.assertEqual(w3, {"odpowiedz": BRAK_ODPOWIEDZI, "zrodla": []})

        # Pusta odpowiedź (lub sam blok <think>) -> błąd.
        with self.assertRaises(ValueError):
            parsuj_odpowiedz("<think>tylko myśli</think>   ", fragmenty)

    async def test_odpowiedz_na_pytanie_wysyla_poprawny_payload_do_ollamy(self) -> None:
        odebrany_payload: dict[str, Any] = {}

        async def handle_chat(request: web.Request) -> web.Response:
            nonlocal odebrany_payload
            odebrany_payload = await request.json()
            return web.json_response({"message": {"content": "Przegląd jest w maju [1]."}})

        app = web.Application()
        app.router.add_post("/api/chat", handle_chat)
        server = TestServer(app, host="localhost")
        client = TestClient(server)
        await client.start_server()
        self.addAsyncCleanup(client.close)

        base_url = str(server.make_url("/")).rstrip("/")
        fragi = [_frag(1, "Notatki/auto.md", "55", "Przegląd auta w maju.")]
        async with aiohttp.ClientSession() as session:
            wynik = await odpowiedz_na_pytanie(
                session,
                base_url,
                "qwen3.5:4b",
                "Kiedy przegląd auta?",
                fragi,
                link_baza="https://chmura.example",
            )

        self.assertEqual(odebrany_payload["model"], "qwen3.5:4b")
        self.assertFalse(odebrany_payload["think"])
        self.assertFalse(odebrany_payload["stream"])
        self.assertEqual(odebrany_payload["options"], {"temperature": 0.1, "num_ctx": 8192})
        self.assertEqual(wynik["odpowiedz"], "Przegląd jest w maju [1].")
        self.assertEqual(wynik["zrodla"][0]["link"], "https://chmura.example/f/55")


class TestSerwerPamieci(unittest.IsolatedAsyncioTestCase):
    async def test_odmawia_startu_bez_tokenu(self) -> None:
        with self.assertRaises(ValueError):
            SerwerPamieci(KonfigPamieci(token=""))
        with self.assertRaises(ValueError):
            SerwerPamieci(KonfigPamieci(token="   "))

    async def test_autoryzacja_walidacja_i_pytanie_podczas_indeksowania(self) -> None:
        baza = BazaPamieci(":memory:")
        self.addCleanup(baza.zamknij)

        async def embed_fn(teksty: Sequence[str]) -> list[list[float]]:
            return [[1.0, 0.0, 0.0] for _ in teksty]

        # Wstępnie jeden plik w bazie, aby móc pytać podczas wolnego indeksowania.
        class _StartZrodlo:
            async def listuj_folder(self, folder: str) -> list[PlikNC]:
                return [PlikNC("Notatki/start.md", "77", "e0", 50)]

            async def pobierz_plik(self, sciezka: str) -> str:
                return "# Start\nHasło do alarmu to nie tutaj, tylko przegląd w maju."

        await indeksuj(baza, _StartZrodlo(), ["Notatki"], embed_fn)

        indeks_w_trakcie = asyncio.Event()
        pusc_indeks = asyncio.Event()
        licznik_uruchomien = 0

        class _WolneZrodlo:
            async def listuj_folder(self, folder: str) -> list[PlikNC]:
                nonlocal licznik_uruchomien
                licznik_uruchomien += 1
                indeks_w_trakcie.set()
                await pusc_indeks.wait()
                return [
                    PlikNC("Notatki/start.md", "77", "e0", 50),
                    PlikNC("Notatki/nowy.md", "78", "e1", 50),
                ]

            async def pobierz_plik(self, sciezka: str) -> str:
                return "# Nowy\nDodatkowa notatka."

        async def odpowiedz_fn(pytanie: str, fragmenty: Sequence[WynikSzukania]) -> dict[str, Any]:
            return {
                "odpowiedz": f"Odpowiedź na: {pytanie} [1]",
                "zrodla": [{"nazwa": "start.md", "sciezka": "Notatki/start.md", "link": "https://chmura.example/f/77"}],
            }

        cfg = KonfigPamieci(
            token="sekretny-token-testowy",
            foldery=("Notatki",),
            indeksuj_na_starcie=False,
        )
        serwer = SerwerPamieci(
            cfg,
            baza=baza,
            zrodlo=_WolneZrodlo(),
            embed_fn=embed_fn,
            odpowiedz_fn=odpowiedz_fn,
            interwal_zegara_s=3600.0,
        )
        ts = TestServer(serwer.zbuduj_aplikacje(), host="localhost")
        client = TestClient(ts)
        await client.start_server()
        self.addAsyncCleanup(client.close)

        # GET /zdrowie nie wymaga autoryzacji.
        async with client.get("/zdrowie") as resp:
            self.assertEqual(resp.status, 200)
            dane = await resp.json()
            self.assertTrue(dane["ok"])
            self.assertEqual(dane["pliki"], 1)
            self.assertGreaterEqual(dane["fragmenty"], 1)

        # POST /pytaj i POST /indeksuj bez tokenu lub ze złym tokenem -> 401.
        for path, body in (("/pytaj", {"pytanie": "test"}), ("/indeksuj", None)):
            async with client.post(path, json=body) as resp:
                self.assertEqual(resp.status, 401)
            async with client.post(
                path, json=body, headers={"Authorization": "Bearer zly-token"}
            ) as resp:
                self.assertEqual(resp.status, 401)

        headers_ok = {"Authorization": "Bearer sekretny-token-testowy"}

        # Walidacja długości pytania (>1000 znaków) oraz pustego pytania.
        async with client.post("/pytaj", json={"pytanie": "   "}, headers=headers_ok) as resp:
            self.assertEqual(resp.status, 400)
        async with client.post("/pytaj", json={"pytanie": "x" * 1001}, headers=headers_ok) as resp:
            self.assertEqual(resp.status, 400)

        # Uruchom indeksowanie w tle; drugie wywołanie nie startuje drugiego zadania.
        async with client.post("/indeksuj", headers=headers_ok) as resp1:
            self.assertEqual(resp1.status, 202)
            self.assertTrue((await resp1.json())["uruchomiono"])
        await asyncio.wait_for(indeks_w_trakcie.wait(), timeout=2.0)

        async with client.post("/indeksuj", headers=headers_ok) as resp2:
            self.assertEqual(resp2.status, 202)
            d2 = await resp2.json()
            self.assertFalse(d2["uruchomiono"])
            self.assertTrue(d2["w_toku"])

        # Pytanie musi działać PODCZAS trwającego indeksowania!
        async with client.post("/pytaj", json={"pytanie": "Kiedy przegląd?"}, headers=headers_ok) as resp_q:
            self.assertEqual(resp_q.status, 200)
            odp = await resp_q.json()
            self.assertIn("Kiedy przegląd?", odp["odpowiedz"])
            self.assertEqual(len(odp["zrodla"]), 1)

        # Dokończ indeksowanie i sprawdź, że uruchomiono je dokładnie raz.
        pusc_indeks.set()
        if serwer._indeks_task is not None:
            await asyncio.wait_for(serwer._indeks_task, timeout=2.0)
        self.assertEqual(licznik_uruchomien, 1)
        self.assertEqual(baza.statystyki()["pliki"], 2)

    async def test_harmonogram_wykrywa_wybudzenie_po_skoku_zegara(self) -> None:
        baza = BazaPamieci(":memory:")
        self.addCleanup(baza.zamknij)

        zegar = {"teraz": datetime(2026, 12, 24, 22, 0, tzinfo=timezone.utc)}
        indeksowania = 0
        zdarzenie_drugie = asyncio.Event()

        class _ProsteZrodlo:
            async def listuj_folder(self, folder: str) -> list[PlikNC]:
                nonlocal indeksowania
                indeksowania += 1
                if indeksowania >= 2:
                    zdarzenie_drugie.set()
                return []

            async def pobierz_plik(self, sciezka: str) -> str:
                return ""

        async def embed_fn(teksty: Sequence[str]) -> list[list[float]]:
            return [[1.0] for _ in teksty]

        cfg = KonfigPamieci(
            token="tok-harmonogram",
            foldery=("Notatki",),
            co_ile_min=360,
            indeksuj_na_starcie=True,
        )
        serwer = SerwerPamieci(
            cfg,
            baza=baza,
            zrodlo=_ProsteZrodlo(),
            embed_fn=embed_fn,
            zegar_fn=lambda: zegar["teraz"],
            interwal_zegara_s=0.02,
        )
        ts = TestServer(serwer.zbuduj_aplikacje(), host="localhost")
        client = TestClient(ts)
        await client.start_server()
        self.addAsyncCleanup(client.close)

        # Pierwsze indeksowanie na starcie.
        if serwer._indeks_task is not None:
            await asyncio.wait_for(serwer._indeks_task, timeout=2.0)
        self.assertEqual(indeksowania, 1)

        # Symulujemy poranne wybudzenie po 8 godzinach uśpienia (skok zegara ściennego).
        zegar["teraz"] = zegar["teraz"] + timedelta(hours=8)
        await asyncio.wait_for(zdarzenie_drugie.wait(), timeout=2.0)
        self.assertGreaterEqual(indeksowania, 2)


if __name__ == "__main__":
    unittest.main()
