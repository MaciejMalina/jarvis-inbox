"""Tryb „Internet”: tylko publiczne adresy, a do wyszukiwarki idzie wyłącznie fraza z pytania."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from inbox import internet


class TestInternet(unittest.IsolatedAsyncioTestCase):
    def test_adresy_z_sieci_domowej_sa_odrzucane(self) -> None:
        for url in ("http://192.168.1.10:8084/", "http://127.0.0.1/", "http://[::1]/", "https://malinka/",
                    "file:///etc/passwd", "http://example.com:8080/", "/go/v1/abc"):
            self.assertFalse(internet.adres_publiczny(url), url)
        self.assertTrue(internet.adres_publiczny("https://example.com/strona"))

    def test_tekst_bez_skryptow_i_menu(self) -> None:
        html = "<nav>menu</nav><script>zle()</script><p>Moduł <b>Handel</b></p>"
        self.assertEqual(internet.tekst_ze_strony(html), "Moduł Handel")

    async def test_odpowiedz_ze_zrodlami(self) -> None:
        szukane: list[str] = []
        wiadomosci: list[list[dict[str, str]]] = []

        def szukaj(fraza: str) -> list[dict[str, str]]:
            szukane.append(fraza)
            return [{"tytul": "Enova", "url": "https://example.com/a", "opis": "moduły"},
                    {"tytul": "lokalny", "url": "http://192.168.1.1/", "opis": "x"}]

        async def model(w: list[dict[str, str]]) -> str:
            wiadomosci.append(w)
            return "moduły enova" if len(wiadomosci) == 1 else "Handel i Księgowość [1]"

        async def strona(sesja: object, url: str) -> str:
            return "Treść strony o modułach"

        with patch.object(internet, "pobierz_strone", strona):
            odpowiedz, zrodla = await internet.odpowiedz_z_internetu("Znajdź moduły enovy", model, szukaj)

        self.assertEqual(szukane, ["moduły enova"])
        self.assertIn("Handel i Księgowość [1]", odpowiedz)
        self.assertEqual([z["link"] for z in zrodla], ["https://example.com/a"])
        self.assertIn("Treść strony o modułach", wiadomosci[1][1]["content"])
