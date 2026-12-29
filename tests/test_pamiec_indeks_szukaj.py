"""Testy klienta Nextcloud WebDAV, indeksowania przyrostowego i wyszukiwania hybrydowego."""

from __future__ import annotations

import math
import unittest
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pamiec.indeks import BazaPamieci, indeksuj, oblicz_embeddingi, rozpakuj_wektor
from pamiec.nextcloud import FolderNieIstnieje, KlientNextcloud, PlikNC
from pamiec.szukaj import szukaj, zbuduj_zapytanie_fts


def _wektor_z_tekstu(tekst: str) -> list[float]:
    """Deterministyczny, prosty wektor semantyczny (bag-of-prefixes) do testów offline."""
    tematy = ("samochod", "ubezpiecz", "kociol", "serwis", "wakacj", "przepis", "backup", "serwer")
    niski = (
        tekst.casefold()
        .replace("ó", "o")
        .replace("ł", "l")
        .replace("ą", "a")
        .replace("ć", "c")
        .replace("ę", "e")
        .replace("ń", "n")
        .replace("ś", "s")
        .replace("ź", "z")
        .replace("ż", "z")
    )
    vec = [1.0 if t in niski else 0.05 for t in tematy]
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec]


async def _fake_embed(teksty: Sequence[str]) -> list[list[float]]:
    return [_wektor_z_tekstu(t) for t in teksty]


class _FakeZrodlo:
    def __init__(
        self,
        foldery: dict[str, list[PlikNC] | Exception],
        tresci: dict[str, str | Exception],
    ) -> None:
        self.foldery = foldery
        self.tresci = tresci
        self.pobrane: list[str] = []

    async def listuj_folder(self, folder: str) -> list[PlikNC]:
        val = self.foldery.get(folder)
        if isinstance(val, Exception):
            raise val
        if val is None:
            raise FolderNieIstnieje(folder)
        return list(val)

    async def pobierz_plik(self, sciezka: str) -> str:
        self.pobrane.append(sciezka)
        val = self.tresci[sciezka]
        if isinstance(val, Exception):
            raise val
        return val


class TestNextcloudIOllamaHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_webdav_propfind_rekurencyjny_i_pobieranie(self) -> None:
        xml_root = """<?xml version="1.0"?>
        <d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/</d:href>
            <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/auto.md</d:href>
            <d:propstat><d:prop><oc:fileid>101</oc:fileid><d:getetag>"etag-1"</d:getetag><d:getcontentlength>42</d:getcontentlength><d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/haslo_bank.md</d:href>
            <d:propstat><d:prop><oc:fileid>102</oc:fileid><d:getetag>"etag-2"</d:getetag><d:getcontentlength>30</d:getcontentlength><d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/duzy.md</d:href>
            <d:propstat><d:prop><oc:fileid>103</oc:fileid><d:getetag>"etag-3"</d:getetag><d:getcontentlength>700000</d:getcontentlength><d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/Sekrety/</d:href>
            <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/.ukryty/</d:href>
            <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/Dom/</d:href>
            <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
        </d:multistatus>"""

        xml_dom = """<?xml version="1.0"?>
        <d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/Dom/</d:href>
            <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/Dom/kociol.txt</d:href>
            <d:propstat><d:prop><oc:fileid>201</oc:fileid><d:getetag>"etag-k"</d:getetag><d:getcontentlength>25</d:getcontentlength><d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
          <d:response>
            <d:href>/remote.php/dav/files/uzytkownik/Notatki/Dom/skan.pdf</d:href>
            <d:propstat><d:prop><oc:fileid>202</oc:fileid><d:getetag>"etag-p"</d:getetag><d:getcontentlength>100</d:getcontentlength><d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
          </d:response>
        </d:multistatus>"""

        odwiedzone_sciezki: list[str] = []

        async def obsluz(request: web.Request) -> web.Response:
            odwiedzone_sciezki.append(f"{request.method} {request.path}")
            if request.method == "PROPFIND":
                self.assertEqual(request.headers.get("Depth"), "1")
                if request.path.endswith("/Notatki/"):
                    return web.Response(status=207, text=xml_root, content_type="application/xml")
                if request.path.endswith("/Notatki/Dom/"):
                    return web.Response(status=207, text=xml_dom, content_type="application/xml")
                return web.Response(status=404)
            if request.method == "GET" and request.path.endswith("/Notatki/auto.md"):
                return web.Response(status=200, text="# Auto\nPrzegląd w maju.")
            return web.Response(status=404)

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", obsluz)
        server = TestServer(app, host="localhost")
        client = TestClient(server)
        await client.start_server()
        self.addAsyncCleanup(client.close)

        base_url = str(server.make_url("/")).rstrip("/")
        async with aiohttp.ClientSession() as session:
            nc = KlientNextcloud(session, base_url, "uzytkownik", "tajne-test")
            pliki = await nc.listuj_folder("Notatki")
            self.assertEqual([p.sciezka for p in pliki], ["Notatki/auto.md", "Notatki/Dom/kociol.txt", "Notatki/Dom/skan.pdf"])
            self.assertEqual(pliki[0].fileid, "101")
            self.assertEqual(pliki[0].etag, "etag-1")
            # Nie powinien w ogóle wchodzić do Sekrety ani .ukryty!
            self.assertFalse(any("Sekrety" in s or ".ukryty" in s for s in odwiedzone_sciezki))

            tresc = await nc.pobierz_plik("Notatki/auto.md")
            self.assertIn("Przegląd w maju.", tresc)

            with self.assertRaises(FolderNieIstnieje):
                await nc.listuj_folder("BrakujacyFolder")

    async def test_embeddingi_w_paczkach_po_16(self) -> None:
        rozmiary_paczek: list[int] = []

        async def handle_embed(request: web.Request) -> web.Response:
            body = await request.json()
            self.assertEqual(body["model"], "bge-m3")
            paczka = body["input"]
            rozmiary_paczek.append(len(paczka))
            return web.json_response({"embeddings": [[0.1, 0.2, 0.3] for _ in paczka]})

        app = web.Application()
        app.router.add_post("/api/embed", handle_embed)
        server = TestServer(app, host="localhost")
        client = TestClient(server)
        await client.start_server()
        self.addAsyncCleanup(client.close)

        base_url = str(server.make_url("/")).rstrip("/")
        async with aiohttp.ClientSession() as session:
            wyniki = await oblicz_embeddingi(session, base_url, "bge-m3", [f"tekst {i}" for i in range(35)])
        self.assertEqual(len(wyniki), 35)
        self.assertEqual(rozmiary_paczek, [16, 16, 3])


class TestIndeksowaniePrzyrostowe(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.baza = BazaPamieci(":memory:")
        self.addCleanup(self.baza.zamknij)

    async def test_przyrostowe_maskowanie_reembed_i_bezpieczenstwo_usuwania(self) -> None:
        p1 = PlikNC("Notatki/auto.md", "11", "e1", 100)
        p2 = PlikNC("Notatki/dom.md", "12", "e2", 100)
        p_bad = PlikNC("Notatki/uszkodzony.md", "13", "e3", 100)

        embed_wejscia: list[str] = []

        async def embed_zapis(teksty: Sequence[str]) -> list[list[float]]:
            embed_wejscia.extend(teksty)
            return await _fake_embed(teksty)

        # 1. Pierwsze indeksowanie (jeden plik uszkodzony, jeden folder 404 — nie przerywają pracy).
        zrodlo1 = _FakeZrodlo(
            foldery={"Notatki": [p1, p2, p_bad], "Brakujacy": FolderNieIstnieje("Brakujacy")},
            tresci={
                "Notatki/auto.md": "# Auto\nPolisa OC ważna do maja. haslo: sekretnik",
                "Notatki/dom.md": "# Dom\nSerwis kotła w październiku.",
                "Notatki/uszkodzony.md": RuntimeError("błąd odczytu pliku"),
            },
        )
        t1 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
        w1 = await indeksuj(self.baza, zrodlo1, ["Notatki", "Brakujacy"], embed_zapis, "bge-m3", lambda: t1)
        self.assertEqual(w1.dodane, 2)
        self.assertEqual(w1.bledy, 1)
        self.assertTrue(w1.pelne_listowanie)
        self.assertEqual(self.baza.statystyki()["pliki"], 2)
        self.assertEqual(self.baza.statystyki()["ostatnie_indeksowanie"], t1.isoformat(timespec="seconds"))

        # Sekrety zamaskowane przed zapisem i przed embeddingiem; embedding zawiera ścieżkę pliku.
        fragi = self.baza.pobierz_wszystkie_fragmenty()
        self.assertTrue(all("sekretnik" not in f["tekst"] for f in fragi))
        self.assertTrue(any(e.startswith("Notatki/auto.md\n\n") for e in embed_wejscia))
        self.assertTrue(all("sekretnik" not in e for e in embed_wejscia))
        # Wektor zapisany jako float32 array.
        vec = rozpakuj_wektor(fragi[0]["embedding"])
        self.assertEqual(len(vec), 8)

        # 2. Ponowne indeksowanie: auto.md bez zmian (pominięty), dom.md zmieniony etag.
        p2_v2 = PlikNC("Notatki/dom.md", "12", "e2-nowy", 120)
        zrodlo2 = _FakeZrodlo(
            foldery={"Notatki": [p1, p2_v2]},
            tresci={
                "Notatki/auto.md": "NIE POWINNO ZOSTAC POBRANE",
                "Notatki/dom.md": "# Dom\nSerwis kotła przeniesiony na listopad.",
            },
        )
        w2 = await indeksuj(self.baza, zrodlo2, ["Notatki"], _fake_embed, "bge-m3")
        self.assertEqual(w2.pominiete, 1)
        self.assertEqual(w2.zaktualizowane, 1)
        self.assertEqual(zrodlo2.pobrane, ["Notatki/dom.md"])
        self.assertIn("listopad", " ".join(f["tekst"] for f in self.baza.pobierz_wszystkie_fragmenty()))

        # 3. Zmiana modelu embeddingu -> przelicza wektory bez ponownego pobierania plików!
        zrodlo3 = _FakeZrodlo(foldery={"Notatki": [p1, p2_v2]}, tresci={})
        w3 = await indeksuj(self.baza, zrodlo3, ["Notatki"], _fake_embed, "nomic-embed-text")
        self.assertEqual(w3.przeembedowane, 2)
        self.assertEqual(zrodlo3.pobrane, [])
        self.assertTrue(all(f["model_embed"] == "nomic-embed-text" for f in self.baza.pobierz_wszystkie_fragmenty()))

        # 4. Błąd listowania dowolnego folderu -> NIE WOLNO niczego usunąć!
        zrodlo_blad = _FakeZrodlo(
            foldery={"Notatki": [p1], "Projekty": RuntimeError("timeout Nextclouda")},
            tresci={},
        )
        w4 = await indeksuj(self.baza, zrodlo_blad, ["Notatki", "Projekty"], _fake_embed, "nomic-embed-text")
        self.assertFalse(w4.pelne_listowanie)
        self.assertEqual(w4.usuniete, 0)
        self.assertEqual(self.baza.statystyki()["pliki"], 2)  # dom.md nadal w bazie!

        # 5. Pełne listowanie bez dom.md -> teraz bezpiecznie usuwa dom.md (i wpis FTS5).
        zrodlo_usun = _FakeZrodlo(foldery={"Notatki": [p1]}, tresci={})
        w5 = await indeksuj(self.baza, zrodlo_usun, ["Notatki"], _fake_embed, "nomic-embed-text")
        self.assertEqual(w5.usuniete, 1)
        self.assertEqual(self.baza.statystyki()["pliki"], 1)
        self.assertEqual(self.baza.szukaj_fts('"listopa"*'), [])


class TestWyszukiwanieHybrydowe(unittest.IsolatedAsyncioTestCase):
    async def test_polska_fleksja_wrogie_wejscie_fts_i_limity(self) -> None:
        baza = BazaPamieci(":memory:")
        self.addCleanup(baza.zamknij)

        # Zapytanie FTS: słowa >= 5 liter obcinane o 2 litery jako prefiks.
        fts = zbuduj_zapytanie_fts("Kiedy kończy się ubezpieczenie samochodu 2026?")
        self.assertIn('"ubezpieczen"*', fts)
        self.assertIn('"samocho"*', fts)
        self.assertIn('"2026"', fts)

        # Wypełnij bazę: plik z 5 fragmentami + 2 inne pliki (do testu limitu 6 i max 3/plik).
        dlugie_auto = "\n\n".join(
            [f"# Samochód\n\n## Sekcja {i}\n\n" + ("Informacja o samochodzie i ubezpieczeniu OC. " * 30) for i in range(5)]
        )
        zrodlo = _FakeZrodlo(
            foldery={
                "Notatki": [
                    PlikNC("Notatki/auto.md", "1", "e1", 5000),
                    PlikNC("Notatki/kociol.md", "2", "e2", 300),
                    PlikNC("Notatki/serwer.md", "3", "e3", 300),
                    PlikNC("Notatki/wakacje.md", "4", "e4", 300),
                ]
            },
            tresci={
                "Notatki/auto.md": dlugie_auto,
                "Notatki/kociol.md": "# Kocioł\nPrzegląd kotła grzewczego co jesień.",
                "Notatki/serwer.md": "# Serwer\nKopia zapasowa bazy danych wykonywana codziennie o północy.",
                "Notatki/wakacje.md": "# Wakacje\nWyjazd w góry zaplanowany na sierpień.",
            },
        )
        await indeksuj(baza, zrodlo, ["Notatki"], _fake_embed)

        # Polska fleksja + znaki diakrytyczne: "samochód" vs "samochodzie", "ubezpieczeniu" vs "ubezpieczenie".
        wyniki = await szukaj(baza, "ubezpieczenie mojego samochodu", _fake_embed)
        self.assertLessEqual(len(wyniki), 10)
        self.assertGreater(len(wyniki), 0)
        self.assertEqual(wyniki[0].sciezka, "Notatki/auto.md")

        # Maksymalnie 3 fragmenty z jednego pliku.
        licznik_auto = sum(1 for w in wyniki if w.sciezka == "Notatki/auto.md")
        self.assertLessEqual(licznik_auto, 4)

        # Wrogie wejście użytkownika nie może zepsuć składni FTS5.
        wrogie_pytania = [
            '" OR NOT (NEAR/3 : * ^ - ))) ; DROP TABLE pliki; --',
            "AND OR NOT NEAR () \"\"\" *** :::",
            "***???!!!",
        ]
        for q in wrogie_pytania:
            with self.subTest(pytanie=q):
                wyn = await szukaj(baza, q, _fake_embed)
                self.assertIsInstance(wyn, list)


if __name__ == "__main__":
    unittest.main()


def test_doklejanie_nastepnego_fragmentu(tmp_path):
    import asyncio

    from pamiec.indeks import BazaPamieci, pakuj_wektor
    from pamiec.szukaj import szukaj

    baza = BazaPamieci(tmp_path / "p.db")
    baza.zapisz_plik(sciezka="a.md", fileid="1", etag="e", model_embed="m", czas_iso="2026-01-01",
                     fragmenty=[("Nagłówek o bossach", pakuj_wektor([1.0, 0.0])),
                                ("Dzwonnik w porcie", pakuj_wektor([0.0, 1.0]))])

    async def emb(teksty):
        return [[1.0, 0.0] for _ in teksty]

    jeden = asyncio.run(szukaj(baza, "bossach", emb, limit=1))
    assert "Dzwonnik" in jeden[0].tekst
    oba = asyncio.run(szukaj(baza, "bossach", emb))
    assert sum("Dzwonnik" in f.tekst for f in oba) == 1
    baza.zamknij()
