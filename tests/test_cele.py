"""Testy celów (Todo, Kalendarz, Nextcloud WebDAV) i cofania (inbox.cele)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from inbox.cele import (
    BladCofania,
    BladTrwaly,
    Cele,
    KonfigCelow,
    czy_serial,
    wyciagnij_haslo_filmu,
)

TERAZ = datetime(2026, 12, 24, 10, 5, 9, tzinfo=ZoneInfo("Europe/Warsaw"))


class FakeResponse:
    def __init__(self, status: int = 200, body: Any = None) -> None:
        self.status = status
        self._body = body

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    async def json(self) -> Any:
        return self._body

    async def text(self) -> str:
        return self._body if isinstance(self._body, str) else json.dumps(self._body)


class FakeSession:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.wywolania: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.wywolania.append({"method": method.upper(), "url": url, **kwargs})
        return self.handler(method.upper(), url, kwargs)

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> FakeResponse:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> FakeResponse:
        return self.request("DELETE", url, **kwargs)


class TestCele(unittest.IsolatedAsyncioTestCase):
    def _cfg(self, **nadpisania: Any) -> KonfigCelow:
        dane: dict[str, Any] = {
            "todo_url": "http://todo.local",
            "panel_url": "http://panel.local",
            "nc_url": "http://nc.local",
            "nc_user": "jan",
            "nc_pass": "sekret",
            "paperless_url": "http://paperless.local",
            "paperless_token": "tok-123",
            "paperless_timeout": 0.05,
            "paperless_interwal": 0.01,
            "radarr_url": "http://radarr.local",
            "radarr_key": "rkey-999",
        }
        dane.update(nadpisania)
        return KonfigCelow(**dane)

    async def test_todo_zakupy_i_cofanie(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "POST" and url == "http://todo.local/api/todos":
                return FakeResponse(201, {"id": 42})
            if method == "DELETE" and url == "http://todo.local/api/todos/42":
                return FakeResponse(204, "")
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        sesja = FakeSession(handler)
        cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

        cofnij = await cele.dodaj_zadanie("mleko i jajka", termin="2026-12-25", tekst="kup mleko i jajka")
        self.assertEqual(cofnij["cel"], "todo")
        self.assertEqual(cofnij["id"], 42)
        self.assertEqual(sesja.wywolania[0]["json"], {
            "title": "mleko i jajka",
            "due": "2026-12-25",
            "lista": "zakupy",
        })

        msg = await cele.cofnij(cofnij)
        self.assertIn("Cofnięto", msg)
        self.assertEqual(sesja.wywolania[1]["method"], "DELETE")

    async def test_kalendarz_bez_daty_traktowany_jak_zadanie(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "POST" and url == "http://todo.local/api/todos":
                return FakeResponse(201, {"id": 99})
            if method == "DELETE" and url == "http://todo.local/api/todos/99":
                return FakeResponse(200, "")
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        sesja = FakeSession(handler)
        cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

        cofnij = await cele.dodaj_kalendarz("spotkanie z kolegą", termin=None)
        self.assertEqual(cofnij["cel"], "todo")
        self.assertEqual(cofnij["id"], 99)
        await cele.cofnij(cofnij)
        self.assertEqual(sesja.wywolania[1]["url"], "http://todo.local/api/todos/99")

    async def test_kalendarz_dodaj_i_cofnij_rekurencyjnie(self) -> None:
        lista_odp = {
            "ok": True,
            "dni": {
                "2026-12-28": [
                    {"id": "ev-1", "tytul": "dentysta", "godzina": "17:00"},
                ],
                "2027-01-10": [
                    {"id": "ev-2", "tytul": "dentysta", "godzina": "09:00"},
                ],
            },
        }

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "POST" and url == "http://panel.local/api/kalendarz":
                return FakeResponse(200, {"ok": True, "dodane": False, "msg": "Dodam po wybudzeniu"})
            if method == "GET" and url == "http://panel.local/api/kalendarz/lista":
                return FakeResponse(200, lista_odp)
            if method == "POST" and url == "http://panel.local/api/kalendarz/usun":
                return FakeResponse(200, {"ok": True})
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        sesja = FakeSession(handler)
        cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

        cofnij = await cele.dodaj_kalendarz("dentysta", termin="2026-12-28T17:00")
        self.assertFalse(cofnij["dodane"])
        self.assertEqual(cofnij["msg"], "Dodam po wybudzeniu")
        self.assertEqual(sesja.wywolania[0]["json"], {
            "tytul": "dentysta",
            "data": "2026-12-28",
            "godzina": "17:00",
        })

        msg = await cele.cofnij(cofnij)
        self.assertIn("Cofnięto", msg)
        self.assertEqual(sesja.wywolania[2]["json"], {"id": "ev-1", "tytul": "dentysta"})

    async def test_kalendarz_cofanie_niejednoznaczne_wymaga_recznego(self) -> None:
        lista_duplikaty = [
            {"id": "a", "tytul": "dentysta", "start": "2026-12-28T10:00"},
            {"id": "b", "tytul": "dentysta", "start": "2026-12-28T17:00"},
        ]

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "GET" and url == "http://panel.local/api/kalendarz/lista":
                return FakeResponse(200, lista_duplikaty)
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        sesja = FakeSession(handler)
        cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

        with self.assertRaises(BladCofania) as ctx:
            await cele.cofnij({"cel": "kalendarz", "tytul": "dentysta", "data": "2026-12-28"})
        self.assertIn("ręcznie", str(ctx.exception))

    async def test_notatka_webdav_mkcol_405_put_i_delete(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "MKCOL":
                return FakeResponse(405, "")  # katalog już istnieje
            if method == "PUT":
                return FakeResponse(201, "")
            if method == "DELETE":
                return FakeResponse(204, "")
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        sesja = FakeSession(handler)
        cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

        cofnij = await cele.dodaj_notatke("pomysł: domowy/serwer?", "treść notatki", teraz=TERAZ)
        self.assertEqual(cofnij["cel"], "notatka")
        self.assertEqual(cofnij["nazwa"], "2026-12-24 100509 pomysł domowy serwer.md")
        self.assertIn("/remote.php/dav/files/jan/Skrzynka/", cofnij["url"])
        self.assertEqual(sesja.wywolania[0]["method"], "MKCOL")
        self.assertEqual(sesja.wywolania[1]["method"], "PUT")
        self.assertIsNotNone(sesja.wywolania[1]["auth"])

        msg = await cele.cofnij(cofnij)
        self.assertIn("Usunięto", msg)
        self.assertEqual(sesja.wywolania[2]["method"], "DELETE")
        self.assertEqual(sesja.wywolania[2]["url"], cofnij["url"])

    async def test_paperless_sukces_duplikat_blad_timeout_i_cofnij(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc = Path(tmp) / "faktura.pdf"
            sc.write_bytes(b"%PDF-1.4 test")

            stan = {"proby": 0}

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
                self.assertEqual(kwargs["headers"]["Authorization"], "Token tok-123")
                if method == "POST" and url == "http://paperless.local/api/documents/post_document/":
                    return FakeResponse(200, "task-abc-1")
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=task-abc-1":
                    stan["proby"] += 1
                    if stan["proby"] == 1:
                        return FakeResponse(200, [{"status": "STARTED", "result": None, "related_document": None}])
                    return FakeResponse(200, [{"status": "SUCCESS", "result": "OK", "related_document": "123"}])
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=task-dup":
                    return FakeResponse(
                        200,
                        [{"status": "FAILURE", "result": "Not consuming: duplicate of (#45)", "related_document": None}],
                    )
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=task-fail":
                    return FakeResponse(
                        200,
                        [{"status": "FAILURE", "result": "Corrupted PDF", "related_document": None}],
                    )
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=task-slow":
                    return FakeResponse(200, [{"status": "PENDING", "result": None, "related_document": None}])
                if method == "DELETE" and url == "http://paperless.local/api/documents/123/":
                    return FakeResponse(204, "")
                if method == "DELETE" and url == "http://paperless.local/api/documents/999/":
                    return FakeResponse(404, "")
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            sesja = FakeSession(handler)
            cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

            tid = await cele.wyslij_do_paperless(sc, "faktura.pdf", "application/pdf", tytul="Faktura prąd")
            self.assertEqual(tid, "task-abc-1")

            res = await cele.czekaj_na_paperless(tid)
            self.assertEqual(res["status"], "success")
            self.assertFalse(res["duplikat"])
            self.assertEqual(res["doc_id"], "123")

            dup = await cele.czekaj_na_paperless("task-dup")
            self.assertTrue(dup["duplikat"])
            self.assertEqual(dup["doc_id"], "45")

            with self.assertRaises(BladTrwaly):
                await cele.czekaj_na_paperless("task-fail")

            with self.assertRaises(TimeoutError):
                await cele.czekaj_na_paperless("task-slow", timeout_s=0.03, interwal_s=0.01)

            msg = await cele.cofnij({"cel": "dokument", "dokumenty": ["123", "999"]})
            self.assertIn("Paperless", msg)

    async def test_paperless_zly_format_zadania_blad_od_razu(self) -> None:
        for body in (["abc"], [None], "abc", 5):
            sesja = FakeSession(lambda method, url, kwargs, body=body: FakeResponse(200, body))
            cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]
            with self.subTest(body=body):
                with self.assertRaisesRegex(RuntimeError, "nieoczekiwaną odpowiedź"):
                    await cele.czekaj_na_paperless("t", timeout_s=30, interwal_s=10)
                self.assertEqual(len(sesja.wywolania), 1)

    async def test_paperless_zly_format_po_wyslaniu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc = Path(tmp) / "faktura.pdf"
            sc.write_bytes(b"%PDF")
            for body in ({"task_id": "abc"}, ["abc"], 7):
                sesja = FakeSession(lambda method, url, kwargs, body=body: FakeResponse(200, body))
                cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]
                with self.subTest(body=body):
                    with self.assertRaisesRegex(RuntimeError, "nieoczekiwaną odpowiedź"):
                        await cele.wyslij_do_paperless(sc, "faktura.pdf", "application/pdf")

    async def test_nextcloud_plik_bez_nadpisywania_i_tekst_obok_oraz_cofnij(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc = Path(tmp) / "raport.zip"
            sc.write_bytes(b"PK-zip-data")

            zapisane: dict[str, bytes] = {}

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
                if method == "MKCOL":
                    return FakeResponse(405, "")
                if method == "PUT":
                    self.assertEqual(kwargs["headers"].get("If-None-Match"), "*")
                    if url in zapisane:
                        return FakeResponse(412, "")
                    dane = kwargs["data"]
                    zapisane[url] = dane.read() if hasattr(dane, "read") else bytes(dane)
                    return FakeResponse(201, "")
                if method == "DELETE":
                    zapisane.pop(url, None)
                    return FakeResponse(204, "")
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            sesja = FakeSession(handler)
            cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

            w1 = await cele.wyslij_plik_nc(sc, "raport.zip", "application/zip", teraz=TERAZ)
            w2 = await cele.wyslij_plik_nc(sc, "raport.zip", "application/zip", teraz=TERAZ)
            self.assertNotEqual(w1["url"], w2["url"])
            self.assertTrue(w2["nazwa"].endswith(" (2).zip"))
            self.assertEqual(zapisane[w1["url"]], b"PK-zip-data")

            w_md = await cele.wyslij_tekst_obok_nc("Opis paczki", [w1["nazwa"]], teraz=TERAZ)
            self.assertTrue(w_md["nazwa"].endswith(".md"))
            self.assertIn(b"Opis paczki", zapisane[w_md["url"]])

            msg = await cele.cofnij({"cel": "plik", "urls": [w1["url"], w2["url"], w_md["url"]]})
            self.assertIn("Nextcloud", msg)
            self.assertEqual(zapisane, {})

    def test_radarr_wyciagnij_haslo_filmu_i_seriale(self) -> None:
        self.assertEqual(
            wyciagnij_haslo_filmu("Interstellar (2014) https://www.imdb.com/title/tt0816692/?ref_=ext"),
            ("imdb:tt0816692", None),
        )
        self.assertEqual(
            wyciagnij_haslo_filmu("Polecam film https://www.filmweb.pl/film/Tytul+Filmu-2021-12345"),
            ("Tytul Filmu", 2021),
        )
        self.assertEqual(
            wyciagnij_haslo_filmu("https://m.filmweb.pl/film/Diuna%3A+Cz%C4%99%C5%9B%C4%87+druga-2024-10008814"),
            ("Diuna: Część druga", 2024),
        )
        self.assertEqual(wyciagnij_haslo_filmu("film: Incepcja"), ("Incepcja", None))
        self.assertEqual(wyciagnij_haslo_filmu("pobierz film Matrix"), ("Matrix", None))
        self.assertEqual(wyciagnij_haslo_filmu("film: Diuna 2021"), ("Diuna", 2021))
        self.assertTrue(czy_serial("pobierz serial Severance"))
        self.assertTrue(czy_serial("https://www.filmweb.pl/serial/Rozdzielenie-2022-867123"))
        self.assertFalse(czy_serial("pobierz film Diuna"))

    async def test_radarr_szukaj_dodaj_juz_w_bibliotece_i_cofnij(self) -> None:
        dodany_payload: dict[str, Any] = {}
        usuniete: list[str] = []

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            self.assertEqual(kwargs["headers"]["X-Api-Key"], "rkey-999")
            if method == "GET" and url == "http://radarr.local/api/v3/movie/lookup?term=Dune":
                return FakeResponse(
                    200,
                    [
                        {"tmdbId": 841, "title": "Dune", "year": 1984},
                        {"tmdbId": 438631, "title": "Dune", "year": 2021},
                        {"tmdbId": 693134, "title": "Dune: Part Two", "year": 2024},
                        {"tmdbId": 999, "title": "Extra", "year": 2000},
                    ],
                )
            if method == "GET" and url == "http://radarr.local/api/v3/movie/lookup?term=tmdb%3A438631":
                return FakeResponse(
                    200,
                    [{"tmdbId": 438631, "title": "Dune", "year": 2021, "titleSlug": "dune-438631"}],
                )
            if method == "GET" and url == "http://radarr.local/api/v3/movie/lookup?term=tmdb%3A157336":
                return FakeResponse(
                    200,
                    [{"id": 12, "tmdbId": 157336, "title": "Interstellar", "year": 2014}],
                )
            if method == "GET" and url == "http://radarr.local/api/v3/rootfolder":
                return FakeResponse(200, [{"id": 1, "path": "/filmy"}])
            if method == "GET" and url == "http://radarr.local/api/v3/movie":
                return FakeResponse(
                    200,
                    [
                        {"id": 1, "qualityProfileId": 4},
                        {"id": 2, "qualityProfileId": 7},
                        {"id": 3, "qualityProfileId": 7},
                    ],
                )
            if method == "POST" and url == "http://radarr.local/api/v3/movie":
                dodany_payload.update(kwargs["json"])
                return FakeResponse(201, {**kwargs["json"], "id": 55})
            if method == "GET" and url == "http://radarr.local/api/v3/queue/details?movieId=55":
                return FakeResponse(200, [{"id": 701, "movieId": 55}, {"id": 702, "movieId": 55}])
            if method == "DELETE":
                usuniete.append(url)
                return FakeResponse(200, {})
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        sesja = FakeSession(handler)
        cele = Cele(sesja, self._cfg())  # type: ignore[arg-type]

        # Kandydaci: max 3, pasujący rok (2021) na pierwszym miejscu.
        kandydaci = await cele.szukaj_filmu("Dune", rok=2021)
        self.assertEqual(len(kandydaci), 3)
        self.assertEqual(kandydaci[0]["tmdbId"], 438631)

        # Dodanie z najczęstszym profilem jakości (7) i rootFolderPath (/filmy).
        wyn = await cele.dodaj_film(438631)
        self.assertFalse(wyn["juz_w_bibliotece"])
        self.assertEqual(wyn["id"], 55)
        self.assertEqual(dodany_payload["qualityProfileId"], 7)
        self.assertEqual(dodany_payload["rootFolderPath"], "/filmy")
        self.assertTrue(dodany_payload["monitored"])
        self.assertEqual(dodany_payload["addOptions"], {"searchForMovie": True})

        # Film już w bibliotece (id > 0) -> nie robi POST /api/v3/movie.
        ist = await cele.dodaj_film(157336)
        self.assertTrue(ist["juz_w_bibliotece"])
        self.assertEqual(ist["id"], 12)

        # Cofnięcie: najpierw kolejka z removeFromClient=true, potem movie z deleteFiles=true.
        msg = await cele.cofnij({"cel": "film", "id": 55})
        self.assertIn("Radarr", msg)
        self.assertEqual(
            usuniete,
            [
                "http://radarr.local/api/v3/queue/701?removeFromClient=true",
                "http://radarr.local/api/v3/queue/702?removeFromClient=true",
                "http://radarr.local/api/v3/movie/55?deleteFiles=true",
            ],
        )

    async def test_radarr_profil_przy_pustej_bibliotece_i_z_konfiguracji(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "GET" and url == "http://radarr.local/api/v3/movie/lookup?term=tmdb%3A10":
                return FakeResponse(200, [{"tmdbId": 10, "title": "Test", "year": 2020}])
            if method == "GET" and url == "http://radarr.local/api/v3/rootfolder":
                return FakeResponse(200, [{"path": "/movies"}])
            if method == "GET" and url == "http://radarr.local/api/v3/movie":
                return FakeResponse(200, [])
            if method == "GET" and url == "http://radarr.local/api/v3/qualityprofile":
                return FakeResponse(200, [{"id": 3, "name": "HD-1080p"}])
            if method == "POST" and url == "http://radarr.local/api/v3/movie":
                return FakeResponse(201, {**kwargs["json"], "id": 101})
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        sesja = FakeSession(handler)
        cele_pusta = Cele(sesja, self._cfg())  # type: ignore[arg-type]
        await cele_pusta.dodaj_film(10)
        post_pusta = [w for w in sesja.wywolania if w["method"] == "POST"][0]
        self.assertEqual(post_pusta["json"]["qualityProfileId"], 3)

        sesja2 = FakeSession(handler)
        cele_jawny = Cele(sesja2, self._cfg(radarr_profil="9"))  # type: ignore[arg-type]
        await cele_jawny.dodaj_film(10)
        post_jawny = [w for w in sesja2.wywolania if w["method"] == "POST"][0]
        self.assertEqual(post_jawny["json"]["qualityProfileId"], 9)


class TestNotatkaBezNadpisywania(unittest.IsolatedAsyncioTestCase):
    async def test_zajeta_nazwa_dostaje_numer(self):
        from unittest.mock import AsyncMock, MagicMock

        from inbox.cele import Cele

        odpowiedzi = []
        for status in (412, 201):
            cm = MagicMock()
            cm.__aenter__ = AsyncMock(return_value=MagicMock(status=status))
            cm.__aexit__ = AsyncMock(return_value=False)
            odpowiedzi.append(cm)
        cele = Cele.__new__(Cele)
        cele.session = MagicMock()
        cele.session.put = MagicMock(side_effect=odpowiedzi)
        cele._zapewnij_katalog_nc = AsyncMock(return_value=("https://nc.example/Skrzynka", None))

        wynik = await cele.dodaj_notatke("Tytul", "tresc")

        self.assertTrue(wynik["nazwa"].endswith(" (2).md"))
        self.assertEqual(cele.session.put.call_args.kwargs["headers"]["If-None-Match"], "*")


if __name__ == "__main__":
    unittest.main()
