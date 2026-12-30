"""Testy porannego podsumowania: czysta funkcja tekstu i wysyłka z coga (bez sieci)."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import discord

from cogs.skrzynka import Skrzynka, setup
from inbox.cele import STREFA, KonfigCelow
from inbox.podsumowanie import parsuj_godzine, pora_wysylki, zbuduj_podsumowanie
from inbox.silnik import KonfigSilnika

TERAZ = datetime(2026, 12, 28, 7, 30, tzinfo=STREFA)


def _row(zgl_id: int, **pola: Any) -> dict[str, Any]:
    row = {
        "id": zgl_id,
        "utworzone": (TERAZ - timedelta(days=30)).isoformat(),
        "tekst": f"wpis {zgl_id}",
        "tytul": None,
        "status": "zrobione",
        "termin": None,
        "pliki": [],
    }
    row.update(pola)
    return row


class TestTekst(unittest.TestCase):
    def test_nic_nie_ma(self) -> None:
        self.assertIsNone(zbuduj_podsumowanie([], TERAZ))
        self.assertIsNone(zbuduj_podsumowanie([_row(1)], TERAZ))

    def test_nowe_z_24h(self) -> None:
        tekst = zbuduj_podsumowanie(
            [
                _row(1, tytul="świeży", utworzone=(TERAZ - timedelta(hours=23)).isoformat()),
                _row(2, tytul="stary", utworzone=(TERAZ - timedelta(hours=25)).isoformat()),
                _row(3, tytul="cofnięty", utworzone=TERAZ.isoformat(), status="cofniete"),
            ],
            TERAZ,
        )
        assert tekst is not None
        self.assertIn("Nowe z ostatnich 24 h (1)", tekst)
        self.assertIn("świeży", tekst)
        self.assertNotIn("stary", tekst)
        self.assertNotIn("cofnięty", tekst)

    def test_bledy_i_oczekujace(self) -> None:
        rows = [_row(i, status=s) for i, s in enumerate(("blad", "pytanie", "nowe", "pozniej"), 1)]
        tekst = zbuduj_podsumowanie(rows, TERAZ)
        assert tekst is not None
        self.assertIn("Błędy i oczekujące (4)", tekst)
        self.assertIn("#1 wpis 1 — błąd", tekst)

    def test_terminy_w_7_dniach(self) -> None:
        tekst = zbuduj_podsumowanie(
            [
                _row(1, tytul="za tydzień", termin="2027-01-04"),
                _row(2, tytul="dziś", termin="2026-12-28T14:00"),
                _row(3, tytul="wczoraj", termin="2026-12-27"),
                _row(4, tytul="za daleko", termin="2027-01-05"),
                _row(5, tytul="śmieć", termin="kiedyś"),
            ],
            TERAZ,
        )
        assert tekst is not None
        self.assertIn("Terminy na 7 dni (2)", tekst)
        self.assertLess(tekst.index("28.12 14:00 — dziś"), tekst.index("04.01 — za tydzień"))
        for brak in ("wczoraj", "za daleko", "śmieć"):
            self.assertNotIn(brak, tekst)

    def test_dlugie_listy_sa_skracane(self) -> None:
        rows = [_row(i, tekst="x" * 500, status="blad", termin="2026-12-29",
                     utworzone=TERAZ.isoformat()) for i in range(1, 41)]
        tekst = zbuduj_podsumowanie(rows, TERAZ)
        assert tekst is not None
        self.assertLess(len(tekst), 2000)
        self.assertIn("i jeszcze 35", tekst)

    def test_godzina_i_okno(self) -> None:
        self.assertEqual(parsuj_godzine("7:05"), time(7, 5))
        for zla in ("", "25:00", "07:60", "rano"):
            self.assertIsNone(parsuj_godzine(zla))
        g = time(7, 30)
        self.assertFalse(pora_wysylki(TERAZ - timedelta(minutes=1), g))
        self.assertTrue(pora_wysylki(TERAZ, g))
        self.assertFalse(pora_wysylki(TERAZ + timedelta(hours=4), g))


class _Kanal(discord.abc.Messageable):
    def __init__(self) -> None:
        self.wyslane: list[str] = []
        self.fail = False

    async def _get_channel(self) -> Any:
        return self

    async def send(self, content: str = "", **kwargs: Any) -> Any:  # type: ignore[override]
        if self.fail:
            raise RuntimeError("Discord niedostępny")
        self.wyslane.append(content)


class TestWysylka(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / "skrzynka.db")
        self.kanal = _Kanal()
        self.cogi: list[Skrzynka] = []
        self.addCleanup(lambda: [c.kolejka.zamknij() for c in self.cogi])

    def _cog(self) -> Skrzynka:
        cog = Skrzynka(
            bot=SimpleNamespace(get_channel=lambda cid: self.kanal),  # type: ignore[arg-type]
            channel_id=123,
            owner_id=456,
            db_path=self.db,
            whisper_url="",
            cfg_celow=KonfigCelow(),
            cfg_silnika=KonfigSilnika(),
            podsumowanie_o=time(7, 30),
        )
        self.cogi.append(cog)
        return cog

    async def test_raz_dziennie_takze_po_restarcie(self) -> None:
        cog = self._cog()
        cog.kolejka.dodaj("kup mleko", utworzone=TERAZ - timedelta(hours=1))
        await cog._sprawdz_podsumowanie(TERAZ)
        await cog._sprawdz_podsumowanie(TERAZ + timedelta(minutes=1))
        await self._cog()._sprawdz_podsumowanie(TERAZ + timedelta(minutes=2))
        self.assertEqual(len(self.kanal.wyslane), 1)
        self.assertIn("kup mleko", self.kanal.wyslane[0])

    async def test_blad_wysylki_ponawia(self) -> None:
        cog = self._cog()
        cog.kolejka.dodaj("kup mleko", utworzone=TERAZ)
        self.kanal.fail = True
        with self.assertRaises(RuntimeError):
            await cog._sprawdz_podsumowanie(TERAZ)
        self.kanal.fail = False
        await cog._sprawdz_podsumowanie(TERAZ + timedelta(minutes=1))
        self.assertEqual(len(self.kanal.wyslane), 1)

    async def test_pusty_dzien_nic_nie_wysyla_tez_pozniej(self) -> None:
        cog = self._cog()
        await cog._sprawdz_podsumowanie(TERAZ)
        cog.kolejka.dodaj("po godzinie", utworzone=TERAZ)
        await cog._sprawdz_podsumowanie(TERAZ + timedelta(hours=1))
        self.assertEqual(self.kanal.wyslane, [])

    async def test_konfiguracja_z_env(self) -> None:
        przypadki = [
            ({}, None),
            ({"SKRZYNKA_PODSUMOWANIE": "1"}, time(7, 30)),
            ({"SKRZYNKA_PODSUMOWANIE": "1", "SKRZYNKA_PODSUMOWANIE_GODZINA": "09:15"}, time(9, 15)),
            ({"SKRZYNKA_PODSUMOWANIE": "1", "SKRZYNKA_PODSUMOWANIE_GODZINA": "zle"}, time(7, 30)),
        ]
        for env, oczekiwane in przypadki:
            bot = SimpleNamespace(owner_id=456, add_cog=AsyncMock(), add_dynamic_items=lambda *a: None)
            baza = {"DISCORD_CH_INBOX": "123", "SKRZYNKA_DB": self.db}
            with patch.dict(os.environ, {**baza, **env}, clear=True):
                await setup(bot)  # type: ignore[arg-type]
            cog = bot.add_cog.await_args.args[0]
            self.cogi.append(cog)
            self.assertEqual(cog.podsumowanie_o, oczekiwane, env)


if __name__ == "__main__":
    unittest.main()
