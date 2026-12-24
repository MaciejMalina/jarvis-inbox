"""Testy integracji kategorii 'pytanie' z usługą Pamięci w reguly, silniku i cogu Discorda."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import aiohttp
import discord

from cogs.skrzynka import Skrzynka, setup
from inbox.cele import Cele, KonfigCelow
from inbox.kolejka import Kolejka
from inbox.reguly import rozpoznaj
from inbox.silnik import KOMUNIKAT_POZNIEJ, KonfigSilnika, Silnik, formatuj_odpowiedz_pamieci

TERAZ = datetime(2026, 12, 24, 10, 0, tzinfo=ZoneInfo("Europe/Warsaw"))


class _FakeResponse:
    def __init__(self, status: int = 200, body: Any = None, blad: Exception | None = None) -> None:
        self.status = status
        self._body = body
        self._blad = blad

    async def __aenter__(self) -> _FakeResponse:
        if self._blad is not None:
            raise self._blad
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientError(f"HTTP {self.status}")

    async def json(self) -> Any:
        return self._body


class _FakeSession:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.wywolania: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.wywolania.append({"method": method.upper(), "url": url, **kwargs})
        return self.handler(method.upper(), url, kwargs)

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        return self.request("POST", url, **kwargs)


class TestRegulyPytanie(unittest.TestCase):
    def test_prefiks_pytajnika_klasyfikuje_jako_pytanie_i_usuwa_pytajnik(self) -> None:
        w1 = rozpoznaj("? ubezpieczenie samochodu", TERAZ)
        self.assertTrue(w1.pewne)
        self.assertEqual(w1.kategoria, "pytanie")
        self.assertEqual(w1.tytul, "ubezpieczenie samochodu")

        w2 = rozpoznaj("?kiedy serwis kotła", TERAZ)
        self.assertTrue(w2.pewne)
        self.assertEqual(w2.kategoria, "pytanie")
        self.assertEqual(w2.tytul, "kiedy serwis kotła")


class TestSilnikPytaniePamiec(unittest.IsolatedAsyncioTestCase):
    def _zbuduj(
        self,
        handler: Any,
        *,
        pamiec_url: str = "http://pamiec.example",
        pamiec_token: str = "tok-pamiec",
        max_prob: int = 3,
    ) -> tuple[Kolejka, Silnik, _FakeSession]:
        kolejka = Kolejka(":memory:")
        self.addCleanup(kolejka.zamknij)
        sesja = _FakeSession(handler)
        cele = Cele(
            sesja,  # type: ignore[arg-type]
            KonfigCelow(
                panel_url="http://panel.example",
                pamiec_url=pamiec_url,
                pamiec_token=pamiec_token,
            ),
        )
        cfg = KonfigSilnika(
            panel_url="http://panel.example",
            ollama_url="http://ollama.example",
            pamiec_url=pamiec_url,
            timeout_sondy=0.05,
            interwal_sondowania=0.01,
            limit_budzenia=0.5,
            max_prob=max_prob,
        )
        silnik = Silnik(kolejka, cele, sesja, cfg, teraz_fn=lambda: TERAZ)  # type: ignore[arg-type]
        return kolejka, silnik, sesja

    async def test_bez_konfiguracji_zachowuje_obecne_zachowanie(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> _FakeResponse:
            raise AssertionError(f"Nie powinno być żądań sieciowych: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler, pamiec_url="", pamiec_token="")
        zgl_id = kolejka.dodaj("? kiedy wygasa polisa", discord_msg_id="p-1", utworzone=TERAZ)
        assert zgl_id is not None

        wynik = await silnik.przetworz(zgl_id)
        assert wynik is not None
        self.assertEqual(wynik.status, "pozniej")
        self.assertEqual(wynik.kategoria, "pytanie")
        self.assertEqual(wynik.komunikat, KOMUNIKAT_POZNIEJ)

    async def test_z_konfiguracja_budzi_serwer_pyta_i_formatuje_zrodla(self) -> None:
        stan = {"obudzony": False, "wake": 0, "odebrane_pytanie": ""}

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> _FakeResponse:
            if method == "GET" and url == "http://pamiec.example/zdrowie":
                if not stan["obudzony"]:
                    return _FakeResponse(blad=OSError("serwer śpi"))
                return _FakeResponse(200, {"ok": True, "pliki": 10, "fragmenty": 50})
            if method == "POST" and url == "http://panel.example/api/serwer/wake":
                stan["wake"] += 1
                stan["obudzony"] = True
                return _FakeResponse(200, {"ok": True})
            if method == "POST" and url == "http://pamiec.example/pytaj":
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok-pamiec")
                self.assertEqual(kwargs["timeout"].total, 300)
                stan["odebrane_pytanie"] = kwargs["json"]["pytanie"]
                return _FakeResponse(
                    200,
                    {
                        "odpowiedz": "Polisa OC wygasa 15 maja [1].",
                        "zrodla": [
                            {
                                "nazwa": "auto.md",
                                "sciezka": "Notatki/auto.md",
                                "link": "https://chmura.example/f/101",
                            }
                        ],
                    },
                )
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler)
        zgl_id = kolejka.dodaj("? kiedy wygasa OC", zrodlo="app", discord_msg_id="app:q1", utworzone=TERAZ)
        assert zgl_id is not None

        budzenia: list[str] = []

        async def na_budzenie() -> None:
            budzenia.append("Budzę serwer…")

        wynik = await silnik.przetworz(zgl_id, na_budzenie=na_budzenie)
        assert wynik is not None
        self.assertEqual(stan["wake"], 1)
        self.assertEqual(len(budzenia), 1)
        self.assertEqual(stan["odebrane_pytanie"], "kiedy wygasa OC")
        self.assertEqual(wynik.status, "zrobione")
        self.assertEqual(wynik.kategoria, "pytanie")
        self.assertIsNone(wynik.cofnij)
        self.assertIn("Polisa OC wygasa 15 maja [1].", wynik.komunikat)
        self.assertIn("[auto.md](<https://chmura.example/f/101>)", wynik.komunikat)
        self.assertLess(len(wynik.komunikat), 1900)

    async def test_blad_przejsciowy_ponawiany_jak_inne_zgloszenia(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> _FakeResponse:
            if method == "GET" and url == "http://pamiec.example/zdrowie":
                return _FakeResponse(200, {"ok": True})
            if method == "POST" and url == "http://pamiec.example/pytaj":
                return _FakeResponse(502, {"ok": False})
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler, max_prob=2)
        zgl_id = kolejka.dodaj("gdzie jest umowa?", discord_msg_id="p-err", utworzone=TERAZ)
        assert zgl_id is not None

        w1 = await silnik.przetworz(zgl_id)
        assert w1 is not None
        self.assertEqual(w1.status, "nowe")
        self.assertEqual(kolejka.pobierz(zgl_id)["proby"], 1)  # type: ignore[index]

        w2 = await silnik.przetworz(zgl_id)
        assert w2 is not None
        self.assertEqual(w2.status, "blad")
        self.assertEqual(kolejka.pobierz(zgl_id)["proby"], 2)  # type: ignore[index]

    async def test_formatowanie_limitu_ponizej_1900_znakow(self) -> None:
        dluga_odp = "Bardzo długa odpowiedź. " * 200
        zrodla = [
            {"nazwa": "notatka.md", "sciezka": "Notatki/notatka.md", "link": "https://chmura.example/f/99"}
        ]
        sformatowana = formatuj_odpowiedz_pamieci(dluga_odp, zrodla)
        self.assertLess(len(sformatowana), 1900)
        self.assertIn("[notatka.md](<https://chmura.example/f/99>)", sformatowana)

    async def test_cog_odpowiada_bez_przyciskow_i_bez_wzmianek_oraz_setup_przekazuje_konfig(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            wyslane_wywolania: list[dict[str, Any]] = []

            class _FakeMsg:
                async def reply(self, **kwargs: Any) -> Any:
                    wyslane_wywolania.append(kwargs)
                    return SimpleNamespace(content=kwargs.get("content", ""))

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> _FakeResponse:
                if method == "GET" and url == "http://pamiec.example/zdrowie":
                    return _FakeResponse(200, {"ok": True})
                if method == "POST" and url == "http://pamiec.example/pytaj":
                    return _FakeResponse(
                        200,
                        {
                            "odpowiedz": "Kod do bramy @everyone jest w notatce [1].",
                            "zrodla": [{"nazwa": "dom.md", "sciezka": "Notatki/dom.md", "link": "https://chmura.example/f/5"}],
                        },
                    )
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            bot = SimpleNamespace(get_channel=lambda cid: None)
            cog = Skrzynka(
                bot=bot,  # type: ignore[arg-type]
                channel_id=123,
                owner_id=456,
                db_path=str(tmp / "skrzynka.db"),
                whisper_url="http://whisper.example",
                cfg_celow=KonfigCelow(pamiec_url="http://pamiec.example", pamiec_token="tok"),
                cfg_silnika=KonfigSilnika(pamiec_url="http://pamiec.example"),
            )
            sesja = _FakeSession(handler)
            cog.session = sesja  # type: ignore[assignment]
            cog.cele = Cele(sesja, cog._cfg_celow)  # type: ignore[arg-type]
            cog.silnik = Silnik(cog.kolejka, cog.cele, sesja, cog._cfg_silnika)  # type: ignore[arg-type]

            try:
                zgl_id = cog.kolejka.dodaj("? kod do bramy", discord_msg_id="777")
                assert zgl_id is not None
                await cog._obsluz(zgl_id, _FakeMsg())  # type: ignore[arg-type]

                self.assertEqual(len(wyslane_wywolania), 1)
                wyw = wyslane_wywolania[0]
                self.assertIsNone(wyw["view"])  # brak przycisku Cofnij i brak WidokPytania!
                self.assertEqual(
                    wyw["allowed_mentions"].to_dict(),
                    discord.AllowedMentions.none().to_dict(),
                )
                self.assertLess(len(wyw["content"]), 1900)
                self.assertIn("[dom.md](<https://chmura.example/f/5>)", wyw["content"])
            finally:
                cog.kolejka.zamknij()

            # Sprawdź przekazywanie PAMIEC_URL i PAMIEC_TOKEN w setup().
            dodane_cogi: list[Any] = []
            fake_bot = SimpleNamespace(
                owner_id=456,
                add_dynamic_items=lambda *items: None,
                add_cog=AsyncMock(side_effect=lambda c: dodane_cogi.append(c)),
            )
            env = {
                "DISCORD_CH_INBOX": "123",
                "DISCORD_OWNER_ID": "456",
                "SKRZYNKA_DB": str(tmp / "setup.db"),
                "PAMIEC_URL": "http://pamiec.example",
                "PAMIEC_TOKEN": "tok-setup",
            }
            with patch.dict(os.environ, env, clear=True):
                await setup(fake_bot)  # type: ignore[arg-type]
            self.assertEqual(len(dodane_cogi), 1)
            cog2 = dodane_cogi[0]
            try:
                self.assertEqual(cog2._cfg_celow.pamiec_url, "http://pamiec.example")
                self.assertEqual(cog2._cfg_celow.pamiec_token, "tok-setup")
                self.assertEqual(cog2._cfg_silnika.pamiec_url, "http://pamiec.example")
            finally:
                cog2.kolejka.zamknij()


if __name__ == "__main__":
    unittest.main()
