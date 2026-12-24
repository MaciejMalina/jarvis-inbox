"""Testy trwałej kolejki SQLite i idempotencji (inbox.kolejka)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from inbox.kolejka import Kolejka

TERAZ = datetime(2026, 12, 24, 10, 0, tzinfo=ZoneInfo("Europe/Warsaw"))


class TestKolejka(unittest.TestCase):
    def test_idempotencja_po_discord_msg_id(self) -> None:
        k = Kolejka(":memory:")
        self.addCleanup(k.zamknij)

        pierwsze_id = k.dodaj("kup mleko", zrodlo="tekst", discord_msg_id="12345", utworzone=TERAZ)
        drugie_id = k.dodaj("kup mleko DUPLIKAT", zrodlo="tekst", discord_msg_id="12345", utworzone=TERAZ)

        self.assertIsNotNone(pierwsze_id)
        self.assertIsNone(drugie_id)

        rekord = k.pobierz(pierwsze_id)  # type: ignore[arg-type]
        self.assertIsNotNone(rekord)
        self.assertEqual(rekord["tekst"], "kup mleko")  # type: ignore[index]
        self.assertEqual(len(k.do_przetworzenia()), 1)

    def test_przetrwanie_restartu_i_limit_prob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sciezka = Path(tmp) / "data" / "skrzynka.db"
            k1 = Kolejka(sciezka)
            id_nowe = k1.dodaj("niedokończone", discord_msg_id="1", utworzone=TERAZ)
            id_zrobione = k1.dodaj("gotowe", discord_msg_id="2", utworzone=TERAZ)
            id_blad = k1.dodaj("zepsute", discord_msg_id="3", utworzone=TERAZ)
            assert id_nowe and id_zrobione and id_blad

            k1.zaktualizuj(id_zrobione, status="zrobione", kategoria="zadanie", cofnij={"cel": "todo", "id": 7})
            for _ in range(10):
                proby, status = k1.zapisz_blad_przejsciowy(id_blad, "timeout", max_prob=10)
            self.assertEqual(proby, 10)
            self.assertEqual(status, "blad")

            proby_nowe, status_nowe = k1.zapisz_blad_przejsciowy(id_nowe, "chwilowy brak sieci", max_prob=10)
            self.assertEqual(proby_nowe, 1)
            self.assertEqual(status_nowe, "nowe")
            k1.zamknij()

            # Symulacja restartu procesu: nowe połączenie do tego samego pliku DB.
            k2 = Kolejka(sciezka)
            try:
                do_zrob = k2.do_przetworzenia(max_prob=10)
                self.assertEqual([r["id"] for r in do_zrob], [id_nowe])
                zrobiony = k2.pobierz(id_zrobione)
                self.assertEqual(zrobiony["cofnij"], {"cel": "todo", "id": 7})  # type: ignore[index]
            finally:
                k2.zamknij()


if __name__ == "__main__":
    unittest.main()
