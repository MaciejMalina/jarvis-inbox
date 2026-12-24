"""Testy maskowania sekretów, reguł pomijania i dzielenia Markdowna (pamiec.tekst)."""

from __future__ import annotations

import unittest

from pamiec.tekst import (
    MAX_ROZMIAR_PLIKU,
    ZAMIANA_SEKRETU,
    czy_pominac_sciezke,
    potnij,
    zamaskuj,
)


class TestZamaskuj(unittest.TestCase):
    def test_maskuje_blok_klucza_prywatnego(self) -> None:
        tekst = (
            "Notatka o SSH:\n"
            "-----BEGIN OPENSSH PRIVATE KEY-----\n"
            "b3BlbnNzaC1rZXktdjEAAAAABG5vbmU=\n"
            "linia-druga-tajna\n"
            "-----END OPENSSH PRIVATE KEY-----\n"
            "Koniec notatki."
        )
        wynik = zamaskuj(tekst)
        self.assertNotIn("b3BlbnNzaC1rZXktdjE", wynik)
        self.assertNotIn("BEGIN OPENSSH PRIVATE KEY", wynik)
        self.assertIn(ZAMIANA_SEKRETU, wynik)
        self.assertIn("Notatka o SSH:", wynik)
        self.assertIn("Koniec notatki.", wynik)

    def test_maskuje_wartosci_po_kluczach(self) -> None:
        tekst = "\n".join([
            "password: tajne123",
            "hasło: moje dlugie haslo do sieci",
            "haslo=abc_xyz",
            'api_key: "moj-klucz-api-999"',
            "API_KEY=sekretny_ciag_1",
            "token='wartosc_tokena'",
            "**Secret:** bardzo_tajne",
            "NC_PASS=haslo_testowe",
            "user=jan password=sekret_inline host=przyklad",
            "PUSTY_TOKEN=",
            "secrets:",
            "  zwykle_pole: jawna_wartosc",
        ])
        wynik = zamaskuj(tekst)
        for tajne in (
            "tajne123",
            "moje dlugie haslo do sieci",
            "abc_xyz",
            "moj-klucz-api-999",
            "sekretny_ciag_1",
            "wartosc_tokena",
            "bardzo_tajne",
            "haslo_testowe",
            "sekret_inline",
        ):
            self.assertNotIn(tajne, wynik)
        self.assertIn("PUSTY_TOKEN=", wynik)
        self.assertIn("secrets:\n  zwykle_pole: jawna_wartosc", wynik)
        self.assertIn("host=przyklad", wynik)

    def test_maskuje_znane_tokeny_webhooki_i_url_z_danymi(self) -> None:
        gh_tok = "ghp_" + ("a1B2c3D4e5" * 3)
        gh_pat = "github_pat_" + ("x9Y8z7W6" * 3)
        sk_tok = "sk-proj-" + ("AbCdEfGh1234" * 2)
        aiza_tok = "AIzaSy" + ("D3fG4hI5jK6lM7nO8pQ9" * 2)
        jwt_tok = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6y"
        age_tok = "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQ"
        webhook = "https://discord.com/api/webhooks/1234567890/AbCdEfGhIjKlMnOpQrStUvWxYz1234"
        url_cred = "postgres://uzytkownik_db:tajne_haslo_db@baza.example:5432/app"

        tekst = "\n".join([gh_tok, gh_pat, sk_tok, aiza_tok, jwt_tok, age_tok, webhook, url_cred])
        wynik = zamaskuj(tekst)

        for tajne in (
            gh_tok,
            gh_pat,
            sk_tok,
            aiza_tok,
            jwt_tok,
            age_tok,
            webhook,
            "uzytkownik_db",
            "tajne_haslo_db",
        ):
            self.assertNotIn(tajne, wynik)
        self.assertIn(f"postgres://{ZAMIANA_SEKRETU}@baza.example:5432/app", wynik)

    def test_nie_psuje_zwyklego_tekstu_po_polsku(self) -> None:
        tekst = "Przegląd auta wypada 15 maja. Rozmiar opon to 205/55 R16. Klucz do garażu w szufladzie."
        self.assertEqual(zamaskuj(tekst), tekst)


class TestRegulyPomijania(unittest.TestCase):
    def test_dozwolone_i_pomijane_sciezki_serwisu(self) -> None:
        self.assertFalse(czy_pominac_sciezke("Notatki/dom/ogrzewanie.md", rozmiar=1024))
        self.assertFalse(czy_pominac_sciezke("Notatki/lista.TXT", rozmiar=500))

        # Złe rozszerzenia i rozmiar > 500 KiB.
        self.assertTrue(czy_pominac_sciezke("Notatki/faktura.pdf", rozmiar=100))
        self.assertTrue(czy_pominac_sciezke("Notatki/zdjecie.jpg", rozmiar=100))
        self.assertTrue(czy_pominac_sciezke("Notatki/duzy.md", rozmiar=MAX_ROZMIAR_PLIKU + 1))

        # Kropki i zakazane katalogi.
        for sc in (
            ".obsidian/workspace.md",
            "Notatki/.ukryty/plan.md",
            "Notatki/.notatka.md",
            "Sekrety/notatka.md",
            "proj/secrets/opis.md",
            "proj/node_modules/pkg/README.md",
            "proj/venv/readme.txt",
        ):
            with self.subTest(sciezka=sc):
                self.assertTrue(czy_pominac_sciezke(sc, rozmiar=100))

        # Wrażliwe nazwy plików (bez rozróżniania wielkości liter).
        for sc in (
            "Notatki/moje_haslo.md",
            "Notatki/Hasło_WiFi.txt",
            "Notatki/PASSWORD_backup.md",
            "Notatki/api_secret.md",
            "Notatki/sekret_dom.txt",
            "Notatki/discord_token.md",
            "Notatki/kopia.env.txt",
        ):
            with self.subTest(sciezka=sc):
                self.assertTrue(czy_pominac_sciezke(sc, rozmiar=100))

    def test_dodatkowe_katalogi_zbieracza(self) -> None:
        for sc in (
            ".git/opis.md",
            "kod/__pycache__/info.txt",
            "kod/.pytest_cache/README.md",
            "kod/.venv/readme.md",
            "kod/lib/site-packages/pkg/README.md",
            "projekty/repo.agy/etap6/README.md",
        ):
            with self.subTest(sciezka=sc):
                self.assertTrue(czy_pominac_sciezke(sc, rozmiar=100, tryb_zbieracza=True))


class TestPotnij(unittest.TestCase):
    def test_sciezka_naglowkow_i_ignorowanie_komentarzy_w_bloku_kodu(self) -> None:
        md = (
            "# Dom\n\n"
            "Wstęp ogólny.\n\n"
            "## Ogrzewanie\n\n"
            "Kocioł serwisowany w październiku.\n\n"
            "```python\n"
            "# to nie jest naglowek\n"
            "x = 1\n"
            "```\n\n"
            "### Filtry\n\n"
            "Wymiana filtrów co pół roku.\n\n"
            "## Ogród\n\n"
            "Podlewanie rano.\n"
        )
        fragmenty = potnij(md)
        self.assertEqual(len(fragmenty), 4)
        self.assertTrue(fragmenty[0].startswith("Dom\n\n"))
        self.assertTrue(fragmenty[1].startswith("Dom > Ogrzewanie\n\n"))
        self.assertIn("# to nie jest naglowek", fragmenty[1])
        self.assertTrue(fragmenty[2].startswith("Dom > Ogrzewanie > Filtry\n\n"))
        self.assertTrue(fragmenty[3].startswith("Dom > Ogród\n\n"))

    def test_dluga_sekcja_ma_zakladke_i_prefiks_naglowka(self) -> None:
        akapity = [f"Akapit numer {i}: " + ("dane testowe notatki " * 15) for i in range(10)]
        md = "# Projekt\n\n## Dziennik\n\n" + "\n\n".join(akapity)
        fragmenty = potnij(md, rozmiar=1200, zakladka=150)

        self.assertGreaterEqual(len(fragmenty), 3)
        for fr in fragmenty:
            self.assertTrue(fr.startswith("Projekt > Dziennik\n\n"))
            self.assertLessEqual(len(fr), 1350)

        # Sprawdź istnienie zakładki między kolejnymi fragmentami.
        for pierwszy, drugi in zip(fragmenty, fragmenty[1:]):
            tresc1 = pierwszy.split("\n\n", 1)[1]
            tresc2 = drugi.split("\n\n", 1)[1]
            koncowka = tresc1[-80:]
            self.assertTrue(any(slowo in tresc2[:250] for slowo in koncowka.split() if len(slowo) >= 5))

    def test_pusty_i_bardzo_dlugi_ciag_bez_spacji(self) -> None:
        self.assertEqual(potnij("   \n\t  "), [])
        dlugi = "a" * 3000
        fragmenty = potnij(dlugi, rozmiar=1200, zakladka=150)
        self.assertGreaterEqual(len(fragmenty), 3)
        self.assertTrue(all(len(f) <= 1200 for f in fragmenty))


if __name__ == "__main__":
    unittest.main()


def test_maskuje_zapis_opisowy_i_tabele():
    for wejscie in ("Hasło do wifi: Abc123xy", "PIN do karty: Abc123xy",
                    "- password for router = Abc123xy", "| hasło | Abc123xy |", "hasło: Abc123xy"):
        wynik = zamaskuj(wejscie)
        assert "Abc123xy" not in wynik, wejscie
        assert "[UKRYTO]]" not in wynik, wejscie
    assert zamaskuj("To jest o hasłach ogólnie.") == "To jest o hasłach ogólnie."
