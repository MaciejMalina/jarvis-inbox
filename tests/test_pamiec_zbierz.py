"""Testy zbieracza notatek na laptopa (pamiec.zbierz) — maskowanie, pomijanie, usuwanie i --sucho."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pamiec.tekst import ZAMIANA_SEKRETU
from pamiec.zbierz import main, waliduj_nazwe_zrodla, wczytaj_konfig, zbierz


class TestZbierz(unittest.TestCase):
    def test_zbierz_dziala_wylacznie_na_stdlib_bez_aiohttp(self) -> None:
        kod = (
            "import sys; sys.modules['aiohttp'] = None; "
            "import pamiec.zbierz as z; "
            "assert z.waliduj_nazwe_zrodla('ok') == 'ok'"
        )
        res = subprocess.run([sys.executable, "-c", kod], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_walidacja_nazwy_zrodla_odrzuca_separatory_i_kropki(self) -> None:
        for zla in ("", "  ", "../cel", "a/b", "a\\b", "foo..bar", ".", "..", "C:dysk"):
            with self.subTest(nazwa=zla):
                with self.assertRaises(ValueError):
                    waliduj_nazwe_zrodla(zla)
        self.assertEqual(waliduj_nazwe_zrodla("moje-notatki_1"), "moje-notatki_1")

    def test_kopiowanie_maskowanie_pomijanie_i_bezpieczne_usuwanie(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            src = tmp / "zrodlo"
            cel = tmp / "cel"

            # Pliki do skopiowania (w tym jeden z sekretem do zamaskowania).
            (src / "glowna.md").parent.mkdir(parents=True, exist_ok=True)
            (src / "glowna.md").write_text("# Główna\nhaslo: bardzo_tajne_123\nTreść jawna.", encoding="utf-8")
            (src / "podkatalog").mkdir(parents=True)
            (src / "podkatalog" / "opis.txt").write_text("Zwykły plik tekstowy.", encoding="utf-8")

            # Pliki i katalogi, które MUSZĄ zostać pominięte.
            for rel in (
                ".git/opis.md",
                "__pycache__/info.md",
                ".pytest_cache/README.md",
                ".venv/doc.md",
                "lib/site-packages/pkg/README.md",
                "projekt.agy/notatka.md",
                "Sekrety/tajne.md",
                "node_modules/paczka/README.md",
                "moje_haslo.md",
                "api_token.txt",
                "obrazek.png",
            ):
                p = src / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("nie powinno trafić do celu", encoding="utf-8")

            # W celu istnieją wcześniej: plik nie-md (nie wolno usunąć), stary .md (do usunięcia), plik obok w innym źródle.
            (cel / "notatki").mkdir(parents=True)
            (cel / "notatki" / "stary.md").write_text("do usunięcia", encoding="utf-8")
            (cel / "notatki" / "zachowaj.pdf").write_bytes(b"%PDF-1.4")
            (cel / "inne_zrodlo").mkdir(parents=True)
            (cel / "inne_zrodlo" / "obcy.md").write_text("nie ruszaj", encoding="utf-8")

            konfig_path = tmp / "zrodla.json"
            konfig_path.write_text(
                json.dumps({
                    "cel": str(cel),
                    "zrodla": [
                        {"nazwa": "notatki", "katalog": str(src), "wzorce": ["**/*.md", "**/*.txt"]},
                    ],
                }),
                encoding="utf-8",
            )

            # 1. Tryb --sucho nie modyfikuje dysku.
            logi_sucho: list[str] = []
            c_dir, zrodla = wczytaj_konfig(konfig_path)
            r_sucho = zbierz(c_dir, zrodla, sucho=True, wypisz=logi_sucho.append)
            self.assertEqual(len(r_sucho.skopiowane), 2)
            self.assertEqual(r_sucho.usuniete, ["notatki/stary.md"])
            self.assertFalse((cel / "notatki" / "glowna.md").exists())
            self.assertTrue((cel / "notatki" / "stary.md").exists())
            self.assertTrue(any("[SUCHO]" in l for l in logi_sucho))

            # 2. Prawdziwe uruchomienie.
            r1 = zbierz(c_dir, zrodla, sucho=False, wypisz=None)
            self.assertEqual(sorted(r1.skopiowane), ["notatki/glowna.md", "notatki/podkatalog/opis.txt"])
            self.assertEqual(r1.usuniete, ["notatki/stary.md"])

            skopiowana = (cel / "notatki" / "glowna.md").read_text(encoding="utf-8")
            self.assertNotIn("bardzo_tajne_123", skopiowana)
            self.assertIn(ZAMIANA_SEKRETU, skopiowana)
            self.assertIn("Treść jawna.", skopiowana)

            # Pominięte pliki nie trafiły do celu.
            self.assertFalse((cel / "notatki" / "Sekrety").exists())
            self.assertFalse((cel / "notatki" / "projekt.agy").exists())
            self.assertFalse((cel / "notatki" / "moje_haslo.md").exists())
            self.assertFalse((cel / "notatki" / "obrazek.png").exists())

            # Stary .md usunięty, ale .pdf oraz inne źródło nienaruszone!
            self.assertFalse((cel / "notatki" / "stary.md").exists())
            self.assertTrue((cel / "notatki" / "zachowaj.pdf").exists())
            self.assertTrue((cel / "inne_zrodlo" / "obcy.md").exists())

            # 3. Drugie uruchomienie bez zmian — nie nadpisuje plików.
            os.utime(cel / "notatki" / "glowna.md", (1_000_000, 1_000_000))
            r2 = zbierz(c_dir, zrodla, sucho=False, wypisz=None)
            self.assertEqual(r2.skopiowane, [])
            self.assertEqual(r2.zaktualizowane, [])
            self.assertEqual(r2.bez_zmian, 2)
            self.assertEqual(int((cel / "notatki" / "glowna.md").stat().st_mtime), 1_000_000)

    def test_brak_katalogu_zrodlowego_nie_usuwa_plikow_w_celu(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cel = tmp / "cel"
            (cel / "projekty").mkdir(parents=True)
            istniejacy = cel / "projekty" / "wazne.md"
            istniejacy.write_text("nie usuwać, gdy katalog źródłowy jest odmontowany", encoding="utf-8")

            konfig_path = tmp / "konfig.json"
            konfig_path.write_text(
                json.dumps({
                    "cel": str(cel),
                    "zrodla": [
                        {
                            "nazwa": "projekty",
                            "katalog": str(tmp / "nieistniejacy_dysk"),
                            "wzorce": ["**/*.md"],
                        }
                    ],
                }),
                encoding="utf-8",
            )

            kod = main([str(konfig_path)])
            self.assertEqual(kod, 0)
            self.assertTrue(istniejacy.exists())


if __name__ == "__main__":
    unittest.main()
