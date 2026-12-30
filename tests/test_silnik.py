"""Testy silnika przetwarzania, budzenia śpiącego serwera, modelu i cofania (inbox.silnik, inbox.model)."""

from __future__ import annotations

import asyncio
import json
import tempfile
from types import SimpleNamespace
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp

from inbox.cele import Cele, KonfigCelow
from inbox.kolejka import Kolejka
from inbox.model import klasyfikuj
from inbox.silnik import KOMUNIKAT_POZNIEJ, KonfigSilnika, Silnik

TERAZ = datetime(2026, 12, 24, 10, 0, tzinfo=ZoneInfo("Europe/Warsaw"))


class FakeResponse:
    def __init__(self, status: int = 200, body: Any = None, blad: Exception | None = None) -> None:
        self.status = status
        self._body = body
        self._blad = blad

    async def __aenter__(self) -> FakeResponse:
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


class TestModel(unittest.IsolatedAsyncioTestCase):
    async def test_klasyfikuj_wysyla_poprawny_payload(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            self.assertEqual(method, "POST")
            self.assertEqual(url, "http://ollama.local/api/chat")
            body = kwargs["json"]
            self.assertFalse(body["stream"])
            self.assertFalse(body["think"])
            self.assertEqual(body["keep_alive"], "10m")
            self.assertEqual(body["options"], {"temperature": 0, "num_ctx": 2048})
            self.assertIn("enum", body["format"]["properties"]["kategoria"])
            return FakeResponse(200, {"message": {"content": json.dumps({"kategoria": "zadanie"})}})

        sesja = FakeSession(handler)
        kat = await klasyfikuj(sesja, "http://ollama.local/", "qwen3.5:4b", "ogarnąć backup", TERAZ)  # type: ignore[arg-type]
        self.assertEqual(kat, "zadanie")


class TestSilnik(unittest.IsolatedAsyncioTestCase):
    def _zbuduj(
        self,
        handler: Any,
        cele_nadpisania: dict[str, Any] | None = None,
        **cfg_nadpisania: Any,
    ) -> tuple[Kolejka, Silnik, FakeSession]:
        kolejka = Kolejka(":memory:")
        self.addCleanup(kolejka.zamknij)
        sesja = FakeSession(handler)
        cele_param: dict[str, Any] = {
            "todo_url": "http://todo.local",
            "panel_url": "http://panel.local",
            "nc_url": "http://nc.local",
            "nc_user": "jan",
            "nc_pass": "haslo",
            "paperless_url": "http://paperless.local",
            "paperless_token": "tok-paperless",
            "paperless_timeout": 0.04,
            "paperless_interwal": 0.01,
            "radarr_url": "http://radarr.local",
            "radarr_key": "klucz-radarr",
        }
        if cele_nadpisania:
            cele_param.update(cele_nadpisania)
        cele = Cele(sesja, KonfigCelow(**cele_param))  # type: ignore[arg-type]
        cfg_param: dict[str, Any] = {
            "panel_url": "http://panel.local",
            "ollama_url": "http://ollama.local",
            "ollama_model": "qwen3.5:4b",
            "nc_url": cele_param["nc_url"],
            "paperless_url": cele_param["paperless_url"],
            "radarr_url": cele_param["radarr_url"],
            "timeout_sondy": 0.05,
            "interwal_sondowania": 0.01,
            "limit_budzenia": 0.5,
        }
        cfg_param.update(cfg_nadpisania)
        cfg = KonfigSilnika(**cfg_param)
        silnik = Silnik(kolejka, cele, sesja, cfg, teraz_fn=lambda: TERAZ)  # type: ignore[arg-type]
        return kolejka, silnik, sesja

    async def test_serwer_spi_budzenie_dla_modelu_i_jedno_wake_pod_lockiem(self) -> None:
        stan = {"obudzony": False, "sondy_po_wake": 0, "wake_count": 0}

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "GET" and url == "http://ollama.local/api/version":
                if not stan["obudzony"]:
                    return FakeResponse(blad=TimeoutError("serwer śpi"))
                stan["sondy_po_wake"] += 1
                # Pierwsza sonda po wake jeszcze niegotowa, druga już 200.
                if stan["sondy_po_wake"] < 2:
                    return FakeResponse(blad=OSError("uruchamianie"))
                return FakeResponse(200, {"version": "0.5"})
            if method == "POST" and url == "http://panel.local/api/serwer/wake":
                stan["wake_count"] += 1
                stan["obudzony"] = True
                return FakeResponse(200, {"ok": True})
            if method == "POST" and url == "http://ollama.local/api/chat":
                return FakeResponse(200, {"message": {"content": '{"kategoria": "zadanie"}'}})
            if method == "POST" and url == "http://todo.local/api/todos":
                return FakeResponse(201, {"id": 10 + len(kwargs["json"]["title"])})
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler)
        id1 = kolejka.dodaj("w przyszły poniedziałek wysłać fakturę", discord_msg_id="101", utworzone=TERAZ)
        id2 = kolejka.dodaj("sprawdzić logi panelu", discord_msg_id="102", utworzone=TERAZ)
        assert id1 and id2

        powiadomienia: list[str] = []

        async def na_budzenie() -> None:
            powiadomienia.append("Budzę serwer…")

        # Dwa równoległe zgłoszenia podczas uśpionego serwera -> dokładnie jedno wake!
        w1, w2 = await asyncio.gather(
            silnik.przetworz(id1, na_budzenie=na_budzenie),
            silnik.przetworz(id2, na_budzenie=na_budzenie),
        )
        self.assertEqual(stan["wake_count"], 1)
        self.assertGreaterEqual(len(powiadomienia), 1)
        assert w1 and w2
        self.assertEqual(w1.status, "zrobione")
        self.assertEqual(w1.kategoria, "zadanie")
        # Termin pochodzi z reguł mimo klasyfikacji przez model!
        self.assertEqual(w1.termin, "2027-01-04")
        self.assertEqual(w2.status, "zrobione")

    async def test_serwer_spi_notatka_czeka_tez_na_nextcloud(self) -> None:
        stan = {"wake": 0, "nc_proby": 0}

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "GET" and url == "http://ollama.local/api/version":
                return FakeResponse(200, {"version": "0.5"})
            if method == "GET" and url == "http://nc.local/status.php":
                stan["nc_proby"] += 1
                if stan["wake"] == 0 or stan["nc_proby"] < 3:
                    return FakeResponse(blad=OSError("Nextcloud wstaje"))
                return FakeResponse(200, {"installed": True})
            if method == "POST" and url == "http://panel.local/api/serwer/wake":
                stan["wake"] += 1
                return FakeResponse(200, {"ok": True})
            if method == "MKCOL":
                return FakeResponse(405, "")
            if method == "PUT":
                return FakeResponse(201, "")
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler)
        zgl_id = kolejka.dodaj("pomysł: automatyzacja podlewania", discord_msg_id="201", utworzone=TERAZ)
        assert zgl_id

        wynik = await silnik.przetworz(zgl_id)
        assert wynik
        self.assertEqual(wynik.status, "zrobione")
        self.assertEqual(wynik.kategoria, "notatka")
        self.assertEqual(stan["wake"], 1)
        self.assertGreaterEqual(stan["nc_proby"], 3)

    async def test_kalendarz_z_modelu_zawsze_wymaga_potwierdzenia(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if method == "GET" and url == "http://ollama.local/api/version":
                return FakeResponse(200, {"version": "0.5"})
            if method == "POST" and url == "http://ollama.local/api/chat":
                return FakeResponse(200, {"message": {"content": '{"kategoria": "kalendarz"}'}})
            if method == "POST" and url == "http://panel.local/api/kalendarz":
                return FakeResponse(200, {"ok": True, "dodane": True, "msg": "OK"})
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        kolejka, silnik, sesja = self._zbuduj(handler)
        # Sama data bez godziny i bez słów kluczowych -> niepewne -> model mówi kalendarz.
        zgl_id = kolejka.dodaj("wizyta u mechanika 28.12", discord_msg_id="301", utworzone=TERAZ)
        assert zgl_id

        wynik = await silnik.przetworz(zgl_id)
        assert wynik
        self.assertEqual(wynik.status, "pytanie")
        self.assertEqual(wynik.kategoria, "kalendarz")
        self.assertEqual(wynik.termin, "2026-12-28")
        # Panel NIE został jeszcze wywołany.
        self.assertFalse(any(w["url"].endswith("/api/kalendarz") for w in sesja.wywolania))

        # Po zatwierdzeniu przez użytkownika — dodaje do kalendarza.
        wynik2 = await silnik.zatwierdz(zgl_id, "kalendarz")
        self.assertEqual(wynik2.status, "zrobione")
        self.assertTrue(any(w["url"].endswith("/api/kalendarz") for w in sesja.wywolania))

    async def test_kategoria_poza_wykonywanymi_dostaje_status_pozniej(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            raise AssertionError(f"Nie powinno być żądań sieciowych: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler)
        zgl_id = kolejka.dodaj("na pc: docker compose logs -f", discord_msg_id="401", utworzone=TERAZ)
        assert zgl_id

        wynik = await silnik.przetworz(zgl_id)
        assert wynik
        self.assertEqual(wynik.status, "pozniej")
        self.assertEqual(wynik.kategoria, "schowek")
        self.assertEqual(wynik.komunikat, KOMUNIKAT_POZNIEJ)

    async def test_blokada_per_id_i_cofanie_przez_silnik(self) -> None:
        todo_wykonania = 0

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            nonlocal todo_wykonania
            if method == "POST" and url == "http://todo.local/api/todos":
                todo_wykonania += 1
                return FakeResponse(201, {"id": 77})
            if method == "DELETE" and url == "http://todo.local/api/todos/77":
                return FakeResponse(204, "")
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler)
        zgl_id = kolejka.dodaj("kup kawę ziarnistą", discord_msg_id="501", utworzone=TERAZ)
        assert zgl_id

        # Równoczesne przetworzenie tego samego id nie może wykonać go dwa razy.
        w1, w2 = await asyncio.gather(silnik.przetworz(zgl_id), silnik.przetworz(zgl_id))
        self.assertEqual(todo_wykonania, 1)
        self.assertEqual(sum(1 for w in (w1, w2) if w is not None), 1)

        ok, msg = await silnik.cofnij(zgl_id)
        self.assertTrue(ok)
        self.assertIn("Cofnięto", msg)
        self.assertEqual(kolejka.pobierz(zgl_id)["status"], "cofniete")  # type: ignore[index]

        # Drugie cofnięcie nic już nie usuwa.
        ok2, _ = await silnik.cofnij(zgl_id)
        self.assertFalse(ok2)

    async def test_blad_przejsciowy_i_limit_10_prob(self) -> None:
        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            return FakeResponse(blad=TimeoutError("brak odpowiedzi"))

        kolejka, silnik, _ = self._zbuduj(handler, limit_budzenia=0.02, max_prob=3)
        zgl_id = kolejka.dodaj("kup baterie", discord_msg_id="601", utworzone=TERAZ)
        assert zgl_id

        for proba in (1, 2):
            w = await silnik.przetworz(zgl_id)
            assert w
            self.assertEqual(w.status, "nowe")
            self.assertEqual(kolejka.pobierz(zgl_id)["proby"], proba)  # type: ignore[index]

        w_ost = await silnik.przetworz(zgl_id)
        assert w_ost
        self.assertEqual(w_ost.status, "blad")
        self.assertEqual(kolejka.pobierz(zgl_id)["proby"], 3)  # type: ignore[index]

    async def test_obrazek_odrzucony_przez_paperless_idzie_do_nextclouda(self) -> None:
        from unittest.mock import AsyncMock

        from inbox.cele import BladTrwaly

        with tempfile.TemporaryDirectory() as tmp:
            sc = Path(tmp) / "0_foto.jpg"
            sc.write_bytes(b"jpg")
            kolejka = Kolejka(Path(tmp) / "k.db")
            cele = SimpleNamespace(
                ma_paperless=lambda: True,
                ma_nextcloud=lambda: True,
                wyslij_do_paperless=AsyncMock(return_value="tid"),
                czekaj_na_paperless=AsyncMock(side_effect=BladTrwaly("SubprocessOutputError")),
                wyslij_plik_nc=AsyncMock(return_value={"url": "http://nc/foto.jpg", "nazwa": "foto.jpg"}),
            )
            silnik = Silnik(kolejka, cele, None, KonfigSilnika())  # type: ignore[arg-type]
            silnik.zapewnij_serwer = AsyncMock()  # type: ignore[method-assign]
            pliki = [{"nazwa": "foto.jpg", "mime": "image/jpeg", "sciezka": str(sc)}]
            zgl = kolejka.dodaj("", zrodlo="app", discord_msg_id="app:1", pliki=pliki)
            assert zgl is not None

            wynik = await silnik._wykonaj_dokument(zgl, "foto", "", pliki, datetime.now())

            self.assertEqual(wynik.status, "zrobione")
            self.assertEqual(wynik.cofnij, {"cel": "plik", "urls": ["http://nc/foto.jpg"]})
            self.assertIn("Zapisano w Nextcloudzie", wynik.komunikat)
            kolejka.zamknij()

    async def test_dokument_przy_uspionym_serwerze_budzi_paperless_bez_ollamy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc = Path(tmp) / "pliki" / "u1" / "0_faktura.pdf"
            sc.parent.mkdir(parents=True, exist_ok=True)
            sc.write_bytes(b"%PDF-1.4 faktura")

            stan = {"obudzony": False, "wake": 0}

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
                if "ollama.local" in url:
                    raise AssertionError("Rozpoznanie dokumentu regułami nie powinno dotykać Ollamy")
                if method == "GET" and url == "http://paperless.local/accounts/login/":
                    if not stan["obudzony"]:
                        return FakeResponse(blad=OSError("śpi"))
                    return FakeResponse(200, "login")
                if method == "POST" and url == "http://panel.local/api/serwer/wake":
                    stan["wake"] += 1
                    stan["obudzony"] = True
                    return FakeResponse(200, {"ok": True})
                if method == "POST" and url == "http://paperless.local/api/documents/post_document/":
                    return FakeResponse(200, "tid-1")
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=tid-1":
                    return FakeResponse(200, [{"status": "SUCCESS", "result": "OK", "related_document": "123"}])
                if method == "DELETE" and url == "http://paperless.local/api/documents/123/":
                    return FakeResponse(204, "")
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            kolejka, silnik, _ = self._zbuduj(handler)
            zgl_id = kolejka.dodaj(
                "faktura za prąd",
                zrodlo="app",
                discord_msg_id="app:u1",
                pliki=[{"nazwa": "faktura.pdf", "mime": "application/pdf", "sciezka": str(sc)}],
                utworzone=TERAZ,
            )
            assert zgl_id

            wynik = await silnik.przetworz(zgl_id)
            assert wynik
            self.assertEqual(wynik.status, "zrobione")
            self.assertEqual(wynik.kategoria, "dokument")
            self.assertIn("Dodano do Paperlessa: faktura.pdf (#123)", wynik.komunikat)
            self.assertEqual(stan["wake"], 1)
            self.assertFalse(sc.exists())

            ok, msg = await silnik.cofnij(zgl_id)
            self.assertTrue(ok)
            self.assertIn("Paperless", msg)

    async def test_paperless_wciaz_trwa_ponowienie_bez_drugiego_uploadu_oraz_plik_nie_ginie(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc = Path(tmp) / "pliki" / "u2" / "0_umowa.pdf"
            sc.parent.mkdir(parents=True, exist_ok=True)
            sc.write_bytes(b"%PDF-1.4 umowa")

            stan = {"uploady": 0, "gotowe": False}

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
                if method == "GET" and url == "http://paperless.local/accounts/login/":
                    return FakeResponse(200, "ok")
                if method == "POST" and url == "http://paperless.local/api/documents/post_document/":
                    stan["uploady"] += 1
                    return FakeResponse(200, "tid-dlugie")
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=tid-dlugie":
                    if not stan["gotowe"]:
                        return FakeResponse(200, [{"status": "STARTED", "result": None, "related_document": None}])
                    return FakeResponse(200, [{"status": "SUCCESS", "result": "OK", "related_document": "88"}])
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            kolejka, silnik, _ = self._zbuduj(handler)
            zgl_id = kolejka.dodaj(
                "",
                zrodlo="app",
                discord_msg_id="app:u2",
                pliki=[{"nazwa": "umowa.pdf", "mime": "application/pdf", "sciezka": str(sc)}],
                utworzone=TERAZ,
            )
            assert zgl_id

            # Pierwsza próba: zadanie nie kończy się w limicie -> błąd przejściowy, task_id zapisane, plik zostaje.
            w1 = await silnik.przetworz(zgl_id)
            assert w1
            self.assertEqual(w1.status, "nowe")
            self.assertEqual(stan["uploady"], 1)
            self.assertTrue(sc.exists())
            rek = kolejka.pobierz(zgl_id)
            assert rek is not None
            self.assertEqual(rek["pliki"][0]["paperless_task_id"], "tid-dlugie")

            # Ponowienie: NIE wysyła pliku drugi raz, tylko sprawdza zapisany task_id i po SUCCESS kasuje plik.
            stan["gotowe"] = True
            w2 = await silnik.przetworz(zgl_id)
            assert w2
            self.assertEqual(w2.status, "zrobione")
            self.assertEqual(stan["uploady"], 1)
            self.assertFalse(sc.exists())
            self.assertIn("#88", w2.komunikat)

    async def test_paperless_duplikat_i_blad_trwaly_zachowuje_plik(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc_dup = Path(tmp) / "dup.pdf"
            sc_dup.write_bytes(b"%PDF dup")
            sc_bad = Path(tmp) / "bad.pdf"
            sc_bad.write_bytes(b"uszkodzony")

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
                if method == "GET" and url == "http://paperless.local/accounts/login/":
                    return FakeResponse(200, "ok")
                if method == "POST" and url == "http://paperless.local/api/documents/post_document/":
                    return FakeResponse(200, "tid-dup" if "dup" in str(kwargs["data"]._fields) else "tid-bad")
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=tid-dup":
                    return FakeResponse(
                        200,
                        [{"status": "FAILURE", "result": "Not consuming: duplicate of (#77)", "related_document": None}],
                    )
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=tid-bad":
                    return FakeResponse(
                        200,
                        [{"status": "FAILURE", "result": "Corrupted file", "related_document": None}],
                    )
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            kolejka, silnik, _ = self._zbuduj(handler)
            id_dup = kolejka.dodaj(
                "",
                discord_msg_id="app:dup",
                pliki=[{"nazwa": "dup.pdf", "mime": "application/pdf", "sciezka": str(sc_dup)}],
                utworzone=TERAZ,
            )
            id_bad = kolejka.dodaj(
                "",
                discord_msg_id="app:bad",
                pliki=[{"nazwa": "bad.pdf", "mime": "application/pdf", "sciezka": str(sc_bad)}],
                utworzone=TERAZ,
            )
            assert id_dup and id_bad

            w_dup = await silnik.przetworz(id_dup)
            assert w_dup
            self.assertEqual(w_dup.status, "zrobione")
            self.assertEqual(w_dup.komunikat, "Już jest w Paperlessie (#77)")
            self.assertIsNone(w_dup.cofnij)
            self.assertFalse(sc_dup.exists())

            w_bad = await silnik.przetworz(id_bad)
            assert w_bad
            self.assertEqual(w_bad.status, "blad")
            self.assertIn("Corrupted file", w_bad.komunikat)
            self.assertTrue(sc_bad.exists())  # plik nie ginie przy błędzie!

    async def test_wielofile_pdf_i_heic_oraz_brak_konfiguracji_i_stary_wpis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc_pdf = Path(tmp) / "rachunek.pdf"
            sc_pdf.write_bytes(b"%PDF")
            sc_heic = Path(tmp) / "IMG_1.heic"
            sc_heic.write_bytes(b"HEIC-bytes")

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
                if method == "GET" and url in (
                    "http://paperless.local/accounts/login/",
                    "http://nc.local/status.php",
                ):
                    return FakeResponse(200, "ok")
                if method == "POST" and url == "http://paperless.local/api/documents/post_document/":
                    return FakeResponse(200, "tid-mix")
                if method == "GET" and url == "http://paperless.local/api/tasks/?task_id=tid-mix":
                    return FakeResponse(200, [{"status": "SUCCESS", "result": "OK", "related_document": "50"}])
                if method == "MKCOL":
                    return FakeResponse(405, "")
                if method == "PUT":
                    return FakeResponse(201, "")
                if method == "DELETE":
                    return FakeResponse(204, "")
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            kolejka, silnik, sesja = self._zbuduj(handler)
            zgl_id = kolejka.dodaj(
                "",
                discord_msg_id="app:mix",
                pliki=[
                    {"nazwa": "rachunek.pdf", "mime": "application/pdf", "sciezka": str(sc_pdf)},
                    {"nazwa": "IMG_1.heic", "mime": "image/heic", "sciezka": str(sc_heic)},
                ],
                utworzone=TERAZ,
            )
            assert zgl_id

            w = await silnik.przetworz(zgl_id)
            assert w
            self.assertEqual(w.status, "zrobione")
            self.assertIn("Paperless", w.komunikat)
            self.assertIn("Nextcloud", w.komunikat)
            self.assertFalse(sc_pdf.exists())
            self.assertFalse(sc_heic.exists())

            ok, _ = await silnik.cofnij(zgl_id)
            self.assertTrue(ok)
            delete_urls = [c["url"] for c in sesja.wywolania if c["method"] == "DELETE"]
            self.assertTrue(any("paperless.local/api/documents/50/" in u for u in delete_urls))
            self.assertTrue(any("nc.local/remote.php/dav/files/jan/Skrzynka/" in u for u in delete_urls))

            # Stary wpis bez klucza 'sciezka' nie wywraca przetwarzania.
            id_stary = kolejka.dodaj(
                "",
                discord_msg_id="dc:stary",
                pliki=[{"nazwa": "dawna.pdf", "mime": "application/pdf"}],
                utworzone=TERAZ,
            )
            assert id_stary
            w_stary = await silnik.przetworz(id_stary)
            assert w_stary
            self.assertEqual(w_stary.status, "pozniej")

            # Brak konfiguracji Paperlessa -> pozniej, plik zostaje na dysku.
            sc_keep = Path(tmp) / "zachowaj.pdf"
            sc_keep.write_bytes(b"%PDF")
            kolejka2, silnik2, _ = self._zbuduj(
                lambda m, u, k: (_ for _ in ()).throw(AssertionError("Brak sieci")),
                cele_nadpisania={"paperless_url": "", "paperless_token": ""},
            )
            id_brak = kolejka2.dodaj(
                "",
                discord_msg_id="app:brak",
                pliki=[{"nazwa": "zachowaj.pdf", "mime": "application/pdf", "sciezka": str(sc_keep)}],
                utworzone=TERAZ,
            )
            assert id_brak
            w_brak = await silnik2.przetworz(id_brak)
            assert w_brak
            self.assertEqual(w_brak.status, "pozniej")
            self.assertTrue(sc_keep.exists())

    async def test_plik_blad_put_nie_kasuje_pliku_i_tekst_obok_nie_ginie(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sc = Path(tmp) / "archiwum.zip"
            sc.write_bytes(b"ZIP-DATA")
            stan = {"fail": True, "puts": []}

            def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
                if method == "GET" and url == "http://nc.local/status.php":
                    return FakeResponse(200, {"installed": True})
                if method == "MKCOL":
                    return FakeResponse(405, "")
                if method == "PUT":
                    if stan["fail"]:
                        return FakeResponse(blad=OSError("zerwane połączenie"))
                    stan["puts"].append(url)
                    return FakeResponse(201, "")
                raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

            kolejka, silnik, _ = self._zbuduj(handler)
            zgl_id = kolejka.dodaj(
                "projekt ze studiów",
                discord_msg_id="app:zip",
                pliki=[{"nazwa": "archiwum.zip", "mime": "application/zip", "sciezka": str(sc)}],
                utworzone=TERAZ,
            )
            assert zgl_id

            w1 = await silnik.przetworz(zgl_id)
            assert w1
            self.assertEqual(w1.status, "nowe")
            self.assertTrue(sc.exists())  # plik nie zginął przy błędzie PUT!

            stan["fail"] = False
            w2 = await silnik.przetworz(zgl_id)
            assert w2
            self.assertEqual(w2.status, "zrobione")
            self.assertFalse(sc.exists())
            self.assertEqual(len(stan["puts"]), 2)  # archiwum.zip + opis .md
            self.assertTrue(any(u.endswith(".md") for u in stan["puts"]))

    async def test_film_radarr_potwierdzenie_serial_i_juz_w_bibliotece(self) -> None:
        stan = {"obudzony": False, "wake": 0, "post_movie": 0}

        def handler(method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
            if "ollama.local" in url:
                raise AssertionError("Film z linku nie powinien wymagać Ollamy")
            if method == "GET" and url == "http://radarr.local/ping":
                if not stan["obudzony"]:
                    return FakeResponse(blad=OSError("Radarr śpi"))
                return FakeResponse(200, {"status": "OK"})
            if method == "POST" and url == "http://panel.local/api/serwer/wake":
                stan["wake"] += 1
                stan["obudzony"] = True
                return FakeResponse(200, {"ok": True})
            if method == "GET" and url == "http://radarr.local/api/v3/movie/lookup?term=Interstellar":
                return FakeResponse(
                    200,
                    [
                        {"tmdbId": 157336, "title": "Interstellar", "year": 2014},
                        {"tmdbId": 999999, "title": "Interstellar Wars", "year": 2016},
                    ],
                )
            if method == "GET" and url == "http://radarr.local/api/v3/movie/lookup?term=imdb%3Att0816692":
                return FakeResponse(
                    200,
                    [{"id": 7, "tmdbId": 157336, "title": "Interstellar", "year": 2014}],
                )
            if method == "GET" and url == "http://radarr.local/api/v3/movie/lookup?term=tmdb%3A157336":
                return FakeResponse(
                    200,
                    [{"tmdbId": 157336, "title": "Interstellar", "year": 2014}],
                )
            if method == "GET" and url == "http://radarr.local/api/v3/rootfolder":
                return FakeResponse(200, [{"path": "/filmy"}])
            if method == "GET" and url == "http://radarr.local/api/v3/movie":
                return FakeResponse(200, [{"id": 1, "qualityProfileId": 5}])
            if method == "POST" and url == "http://radarr.local/api/v3/movie":
                stan["post_movie"] += 1
                return FakeResponse(201, {**kwargs["json"], "id": 33})
            if method == "GET" and url == "http://radarr.local/api/v3/queue/details?movieId=33":
                return FakeResponse(200, [])
            if method == "DELETE" and url == "http://radarr.local/api/v3/movie/33?deleteFiles=true":
                return FakeResponse(200, {})
            raise AssertionError(f"Nieoczekiwane wywołanie: {method} {url}")

        kolejka, silnik, _ = self._zbuduj(handler)

        # 1. Serial -> pozniej, bez Radarra.
        id_ser = kolejka.dodaj("pobierz serial Severance", discord_msg_id="701", utworzone=TERAZ)
        assert id_ser
        w_ser = await silnik.przetworz(id_ser)
        assert w_ser
        self.assertEqual(w_ser.status, "pozniej")
        self.assertEqual(stan["wake"], 0)

        # 2. Film -> budzi Radarr (/ping), status pytanie, NIE dodaje bez potwierdzenia!
        id_film = kolejka.dodaj(
            "https://www.filmweb.pl/film/Interstellar-2014-375629",
            discord_msg_id="702",
            utworzone=TERAZ,
        )
        assert id_film
        w_pyt = await silnik.przetworz(id_film)
        assert w_pyt
        self.assertEqual(w_pyt.status, "pytanie")
        self.assertEqual(stan["wake"], 1)
        self.assertEqual(stan["post_movie"], 0)
        assert w_pyt.kandydaci is not None
        self.assertEqual(w_pyt.kandydaci[0]["tmdb_id"], 157336)

        # Zatwierdzenie przez użytkownika -> POST /api/v3/movie + możliwość cofnięcia.
        w_dod = await silnik.zatwierdz_film(id_film, 157336)
        self.assertEqual(w_dod.status, "zrobione")
        self.assertEqual(stan["post_movie"], 1)
        self.assertIsNotNone(w_dod.cofnij)

        ok, msg = await silnik.cofnij(id_film)
        self.assertTrue(ok)
        self.assertIn("Radarr", msg)

        # 3. Film już w bibliotece -> komunikat bez cofania.
        id_ist = kolejka.dodaj("https://www.imdb.com/title/tt0816692/", discord_msg_id="703", utworzone=TERAZ)
        assert id_ist
        w_ist = await silnik.przetworz(id_ist)
        assert w_ist
        self.assertEqual(w_ist.status, "zrobione")
        self.assertIn("Ten film już jest w Radarrze", w_ist.komunikat)
        self.assertIsNone(w_ist.cofnij)


if __name__ == "__main__":
    unittest.main()
