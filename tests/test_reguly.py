"""Testy reguł i parsowania polskich terminów (inbox.reguly)."""

from __future__ import annotations

import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from inbox.reguly import parsuj_termin, rozpoznaj

TERAZ = datetime(2026, 12, 24, 10, 0, tzinfo=ZoneInfo("Europe/Warsaw"))


class TestParsujTermin(unittest.TestCase):
    def test_dni_wzgledne_i_koniec_roku(self) -> None:
        self.assertEqual(parsuj_termin("dziś wysłać raport", TERAZ)[0], "2026-12-24")
        self.assertEqual(parsuj_termin("dzisiaj o 18:30 zadzwonić", TERAZ)[0], "2026-12-24T18:30")
        self.assertEqual(parsuj_termin("jutro kupić chleb", TERAZ)[0], "2026-12-25")
        self.assertEqual(parsuj_termin("pojutrze odebrać paczkę", TERAZ)[0], "2026-12-26")
        self.assertEqual(parsuj_termin("do końca roku przedłużyć domenę", TERAZ)[0], "2026-12-31")

    def test_dni_tygodnia_i_przyszly(self) -> None:
        # 2026-12-24 to czwartek.
        przypadki = [
            ("w piątek oddać klucze", "2026-12-25"),
            ("w sobotę sprzątanie", "2026-12-26"),
            ("w niedzielę obiad", "2026-12-27"),
            ("w poniedziałek dentysta", "2026-12-28"),
            ("we wtorek spotkanie", "2026-12-29"),
            ("w środę wymiana opon", "2026-12-30"),
            ("w czwartek przegląd", "2026-12-31"),  # najbliższy czwartek w przód
            ("w przyszły poniedziałek wysłać fakturę", "2027-01-04"),
            ("w przyszłą środę zebranie", "2027-01-06"),
        ]
        for tekst, oczekiwany in przypadki:
            with self.subTest(tekst=tekst):
                termin, _ = parsuj_termin(tekst, TERAZ)
                self.assertEqual(termin, oczekiwany)

    def test_daty_slowne_i_numeryczne_z_przejsciem_roku(self) -> None:
        przypadki = [
            ("sylwester 31 grudnia", "2026-12-31"),
            ("egzamin 12 stycznia", "2027-01-12"),
            ("wizyta 20.01", "2027-01-20"),
            ("przegląd 28.12", "2026-12-28"),
            ("termin 20.01.2028", "2028-01-20"),
            ("wydanie 2027-03-15", "2027-03-15"),
        ]
        for tekst, oczekiwany in przypadki:
            with self.subTest(tekst=tekst):
                termin, _ = parsuj_termin(tekst, TERAZ)
                self.assertEqual(termin, oczekiwany)

    def test_godziny_i_sama_godzina_jako_dzis(self) -> None:
        przypadki = [
            ("spotkanie o 17", "2026-12-24T17:00"),
            ("call o 8:30", "2026-12-24T08:30"),
            ("pociąg 16:30", "2026-12-24T16:30"),
            ("impreza od 20", "2026-12-24T20:00"),
            ("wizyta na 9 rano", "2026-12-24T09:00"),
            ("kolacja o 7 wieczorem", "2026-12-24T19:00"),
            ("kawa o 3 po południu", "2026-12-24T15:00"),
            ("dentysta w poniedziałek o 17", "2026-12-28T17:00"),
            ("przegląd auta 3 lutego na 9 rano", "2027-02-03T09:00"),
            ("sylwester u Kuby 31 grudnia od 20", "2026-12-31T20:00"),
        ]
        for tekst, oczekiwany in przypadki:
            with self.subTest(tekst=tekst):
                termin, _ = parsuj_termin(tekst, TERAZ)
                self.assertEqual(termin, oczekiwany)

    def test_brak_falszywych_terminow(self) -> None:
        bez_terminu = [
            "rozmiar buta taty 44",
            "przepis na sos: pomidory czosnek bazylia 20 minut",
            "PARAGON FISKALNY Media Markt SUMA PLN 249,00",
            "cena kawy 12.05 zł",
            "wersja 1.05 aplikacji",
            "szafka nr 12 na siłowni",
            "stolik na 4 osoby",
            "urlop na 3 dni w górach",
            "prezent na 18 urodziny",
            "kod rabatowy ZIMA2026",
            "ile zapłaciłem za prąd w listopadzie",
            "obniżka o 15 zł na buty",
            "od 2 tygodni pada deszcz",
            "artykuł https://example.com/2026-12-25/o-17-30",
            "błędna data 31 lutego",
        ]
        for tekst in bez_terminu:
            with self.subTest(tekst=tekst):
                termin, _ = parsuj_termin(tekst, TERAZ)
                self.assertIsNone(termin)


class TestRozpoznaj(unittest.TestCase):
    def test_reguly_pewne(self) -> None:
        przypadki = [
            ("kup mleko i chleb", [], "zadanie", None),
            ("dopisz do zakupów masło", [], "zadanie", None),
            ("muszę zadzwonić do urzędu", [], "zadanie", None),
            ("trzeba wymienić żarówkę", [], "zadanie", None),
            ("przypomnij jutro o 17 żeby wyłączyć piekarnik", [], "zadanie", "2026-12-25T17:00"),
            ("spotkanie z klientem we wtorek o 14:30", [], "kalendarz", "2026-12-29T14:30"),
            ("na pc: docker compose logs -f", [], "schowek", None),
            ("na laptopa: https://example.org/panel", [], "schowek", None),
            ("skopiuj na komputer kod 1234", [], "schowek", None),
            ("wyślij na komputer link do dokumentacji", [], "schowek", None),
            ("chcę obejrzeć nowy dokument o kosmosie", [], "film", None),
            ("pobierz serial Severance", [], "film", None),
            ("https://www.imdb.com/title/tt0816692/", [], "film", None),
            ("https://m.filmweb.pl/film/Dune-2021-469478", [], "film", None),
            ("kiedy kończy się ubezpieczenie auta?", [], "pytanie", None),
            ("ile kosztował serwis w październiku", [], "pytanie", None),
            ("zapamiętaj: kod do bramy 9876", [], "notatka", None),
            ("pomysł na artykuł o backupach", [], "notatka", None),
            ("notatka ze spotkania zespołu", [], "notatka", None),
            ("https://example.com/ciekawy-wpis", [], "notatka", None),
            ("", [("faktura.pdf", "application/pdf")], "dokument", None),
            ("paragon", [("zdjecie.jpg", "image/jpeg")], "dokument", None),
            ("", [("IMG_001.heic", "image/heic")], "plik", None),
            ("", [("notatka.txt", "text/plain")], "plik", None),
            ("na laptopa", [("archiwum.zip", "application/zip")], "plik", None),
        ]
        for tekst, pliki, kat, termin in przypadki:
            with self.subTest(tekst=tekst, pliki=pliki):
                w = rozpoznaj(tekst, TERAZ, pliki)
                self.assertTrue(w.pewne)
                self.assertEqual(w.kategoria, kat)
                self.assertEqual(w.termin, termin)

    def test_niepewne_trafiaja_do_modelu_z_terminem_z_regul(self) -> None:
        w = rozpoznaj("w przyszły poniedziałek wysłać sprawozdanie", TERAZ)
        self.assertFalse(w.pewne)
        self.assertIsNone(w.kategoria)
        self.assertEqual(w.termin, "2027-01-04")
        self.assertEqual(w.tytul, "wysłać sprawozdanie")

        w2 = rozpoznaj("ustaliliśmy że serwer zostaje w piwnicy", TERAZ)
        self.assertFalse(w2.pewne)
        self.assertIsNone(w2.kategoria)
        self.assertIsNone(w2.termin)

    def test_czyszczenie_i_przycinanie_tytulu(self) -> None:
        w = rozpoznaj("przypomnij mi w poniedziałek żeby zapłacić za prąd", TERAZ)
        self.assertEqual(w.tytul, "zapłacić za prąd")
        self.assertEqual(w.termin, "2026-12-28")

        dlugi = "kup " + ("a" * 400)
        w_dlugi = rozpoznaj(dlugi, TERAZ)
        self.assertEqual(len(w_dlugi.tytul), 300)


if __name__ == "__main__":
    unittest.main()
