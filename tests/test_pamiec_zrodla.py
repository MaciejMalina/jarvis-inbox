"""Testy źródła Paperless, ekstrakcji PDF/DOCX, pomijania, cache wektorów, /szukaj i narzędzia Open WebUI."""

from __future__ import annotations

import importlib.util
import io
import tempfile
import unittest
import zipfile
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pamiec import wektory
from pamiec.ekstrakcja import BrakTekstu, UszkodzonyPlik, uporzadkuj, wyciagnij_tekst
from pamiec.indeks import BazaPamieci, indeksuj, pakuj_wektor
from pamiec.nextcloud import KlientNextcloud, PlikNC
from pamiec.paperless import KlientPaperless
from pamiec.serwer import KonfigPamieci, SerwerPamieci
from pamiec.szukaj import szukaj
from pamiec.tekst import czy_pominac_sciezke

JEST_PYPDF = importlib.util.find_spec("pypdf") is not None
JEST_PYDANTIC = importlib.util.find_spec("pydantic") is not None


async def _embed(teksty: Sequence[str]) -> list[list[float]]:
    return [[1.0, 0.1] if "kocioł" in t.casefold() else [0.1, 1.0] for t in teksty]


def _docx(akapity: list[str]) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tresc = "".join(f"<w:p><w:r><w:t>{a}</w:t></w:r></w:p>" for a in akapity)
    bufor = io.BytesIO()
    with zipfile.ZipFile(bufor, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{ns}"><w:body>{tresc}</w:body></w:document>')
    return bufor.getvalue()


def _pdf(tekst: str) -> bytes:
    """Minimalny jednostronicowy PDF; pusty tekst udaje skan."""
    strumien = f"BT /F1 12 Tf 20 100 Td ({tekst}) Tj ET".encode() if tekst else b""
    obiekty = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(strumien), strumien),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    wynik = bytearray(b"%PDF-1.4\n")
    pozycje = []
    for nr, obiekt in enumerate(obiekty, start=1):
        pozycje.append(len(wynik))
        wynik += b"%d 0 obj\n%s\nendobj\n" % (nr, obiekt)
    xref = len(wynik)
    wynik += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % p for p in pozycje)
    wynik += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref
    return bytes(wynik)


async def _serwer(test: unittest.IsolatedAsyncioTestCase, app: web.Application) -> str:
    server = TestServer(app, host="127.0.0.1")
    client = TestClient(server)
    await client.start_server()
    test.addAsyncCleanup(client.close)
    return str(server.make_url("/")).rstrip("/")


class TestEkstrakcjaIPomijanie(unittest.TestCase):
    def test_docx_i_uszkodzone(self) -> None:
        self.assertEqual(wyciagnij_tekst(".docx", _docx(["Umowa", "Kocioł"])), "Umowa\n\nKocioł")
        with self.assertRaises(UszkodzonyPlik):
            wyciagnij_tekst(".docx", b"to nie zip")
        with self.assertRaises(BrakTekstu):
            wyciagnij_tekst(".docx", _docx([]))
        self.assertEqual(len(wyciagnij_tekst(".docx", _docx(["ab " * 100_000]))), 200_000)
        self.assertLess(len(uporzadkuj("Rozdział " + "." * 5000 + " 3")), 20)

    @unittest.skipUnless(JEST_PYPDF, "brak pypdf")
    def test_pdf_tekst_skan_i_uszkodzony(self) -> None:
        self.assertIn("Gwarancja kotla", wyciagnij_tekst(".pdf", _pdf("Gwarancja kotla")))
        with self.assertRaises(BrakTekstu):
            wyciagnij_tekst(".pdf", _pdf(""))
        with self.assertRaises(UszkodzonyPlik):
            wyciagnij_tekst(".pdf", b"smieci")

    def test_dodatkowe_segmenty(self) -> None:
        for sc in ("a/Vendor/x.md", "a/BIN/x.md", "obj/x.md", "dist/x.md", "Build/x.md", "a/__pycache__/x.md",
                   "site-packages/x.md", "Photos/x.md", "Kopia Bazy Metal-Mix/x.pdf", "a/Sekrety/x.md"):
            with self.subTest(sc):
                self.assertTrue(czy_pominac_sciezke(sc, rozszerzenia=frozenset({".md", ".pdf"})))
        self.assertTrue(czy_pominac_sciezke("Stare/x.md", dodatkowe=frozenset({"stare"})))
        self.assertFalse(czy_pominac_sciezke("Binarne/x.md"))
        self.assertEqual(KonfigPamieci.z_env({"PAMIEC_POMIJAJ": " a, B ,"}).pomijaj, ("a", "B"))


class TestPlikiBinarne(unittest.IsolatedAsyncioTestCase):
    async def test_uszkodzony_i_bez_tekstu_nie_sa_pobierane_ponownie(self) -> None:
        baza = BazaPamieci(":memory:")
        self.addCleanup(baza.zamknij)
        pliki = [PlikNC("N/zly.docx", "1", "e1", 10), PlikNC("N/pusty.docx", "2", "e2", 10),
                 PlikNC("N/dobry.docx", "3", "e3", 10)]
        pobrania: list[str] = []
        tresci = {"zly.docx": b"smieci", "pusty.docx": _docx([]), "dobry.docx": _docx(["Kocioł"])}

        async def obsluz(request: web.Request) -> web.Response:
            pobrania.append(request.path.rsplit("/", 1)[1])
            return web.Response(body=tresci[pobrania[-1]])

        app = web.Application()
        app.router.add_get("/{tail:.*}", obsluz)
        url = await _serwer(self, app)

        async with aiohttp.ClientSession() as session:
            nc = KlientNextcloud(session, url, "u", "p")

            async def listuj(folder: str) -> list[PlikNC]:
                return pliki

            nc.listuj_folder = listuj  # type: ignore[method-assign]
            w1 = await indeksuj(baza, nc, ["N"], _embed)
            self.assertEqual((w1.dodane, w1.pominiete, w1.bledy), (1, 1, 1))
            w2 = await indeksuj(baza, nc, ["N"], _embed)
        self.assertEqual((w2.pominiete, w2.bledy), (3, 0))
        self.assertEqual(len(pobrania), 3)
        self.assertEqual(baza.statystyki()["fragmenty"], 1)


class TestPaperless(unittest.IsolatedAsyncioTestCase):
    async def test_stronicowanie_przyrost_usuwanie_i_blad_listowania(self) -> None:
        dokumenty = [
            {"id": 1, "title": "Gwarancja / kocioł", "modified": "m1", "content": "Kocioł, hasło: Abc123xy"},
            {"id": 2, "title": "Hasło do routera", "modified": "m1", "content": "tajne"},
            {"id": 3, "title": ".rachunek", "modified": "m1", "content": "Prąd za maj"},
        ]
        stan = {"blad": False}

        async def obsluz(request: web.Request) -> web.Response:
            self.assertEqual(request.headers["Authorization"], "Token t0k")
            self.assertEqual(request.headers["Accept"], "application/json; version=9")
            strona = int(request.query.get("page", "1"))
            if stan["blad"] and strona == 2:
                return web.Response(status=500)
            dalej = None
            if strona < len(dokumenty):
                dalej = f"http://inny-host.invalid:9/api/documents/?page={strona + 1}&page_size=100"
            return web.json_response({"next": dalej, "results": dokumenty[strona - 1 : strona]})

        app = web.Application()
        app.router.add_get("/api/documents/", obsluz)
        url = await _serwer(self, app)
        baza = BazaPamieci(":memory:")
        self.addCleanup(baza.zamknij)

        async with aiohttp.ClientSession() as session:

            async def przebieg():
                zrodlo = KlientPaperless(session, url, "t0k")
                return await indeksuj(baza, None, [], _embed, dodatkowe_zrodla=[(zrodlo, "Paperless")])

            self.assertEqual((await przebieg()).dodane, 2)
            self.assertEqual(set(baza.pobierz_pliki()), {"Paperless/1 Gwarancja kocioł", "Paperless/3 .rachunek"})
            self.assertNotIn("Abc123xy", str(baza.pobierz_wszystkie_fragmenty()))

            dokumenty[2] = {**dokumenty[2], "modified": "m2", "content": "Prąd za czerwiec"}
            w = await przebieg()
            self.assertEqual((w.zaktualizowane, w.pominiete), (1, 1))

            del dokumenty[2]
            stan["blad"] = True
            w = await przebieg()
            self.assertFalse(w.pelne_listowanie)
            self.assertEqual(baza.statystyki()["pliki"], 2)

            stan["blad"] = False
            self.assertEqual((await przebieg()).usuniete, 1)


class TestCacheWektorow(unittest.IsolatedAsyncioTestCase):
    async def _scenariusz(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            baza = BazaPamieci(Path(tmp) / "p.db")

            def zapisz(nazwa: str, wektor: list[float]) -> None:
                baza.zapisz_plik(nazwa, "1", "e", [(nazwa, pakuj_wektor(wektor))], "m")

            async def emb(teksty: Sequence[str]) -> list[list[float]]:
                return [[1.0, 0.0] for _ in teksty]

            async def kolejnosc() -> list[str]:
                return [w.sciezka for w in await szukaj(baza, "zzzz", emb, z_sasiadem=0)]

            try:
                zapisz("a", [1.0, 0.0])
                zapisz("b", [0.0, 1.0])
                self.assertEqual(await kolejnosc(), ["a", "b"])
                zapisz("c", [1.0, 0.2])
                self.assertEqual(await kolejnosc(), ["a", "c", "b"])
                baza.usun_plik("a")
                self.assertEqual(await kolejnosc(), ["c", "b"])
                frag = baza.pobierz_fragmenty_pliku(baza.pobierz_pliki()["b"]["id"])[0]["id"]
                baza.zaktualizuj_embeddingi_pliku([(frag, pakuj_wektor([3.0, 0.0]))], "n")
                self.assertEqual(await kolejnosc(), ["b", "c"])
            finally:
                baza.zamknij()

    async def test_przyrostowe_odswiezanie(self) -> None:
        await self._scenariusz()

    async def test_bez_numpy(self) -> None:
        with patch.object(wektory, "np", None):
            await self._scenariusz()


class TestSzukajEndpoint(unittest.IsolatedAsyncioTestCase):
    async def test_szukaj_i_narzedzie(self) -> None:
        baza = BazaPamieci(":memory:")
        self.addCleanup(baza.zamknij)
        baza.zapisz_plik("Paperless/5 Gwarancja", "pl:5", "m", [("Kocioł", pakuj_wektor([1.0, 0.1]))], "m")
        baza.zapisz_plik("N/a.md", "9", "e", [("Ogród", pakuj_wektor([0.1, 1.0]))], "m")
        cfg = KonfigPamieci(token="tok", indeksuj_na_starcie=False, link_baza="https://nc.example",
                            paperless_link_baza="https://pl.example/")
        url = await _serwer(self, SerwerPamieci(cfg, baza=baza, embed_fn=_embed).zbuduj_aplikacje())
        naglowki = {"Authorization": "Bearer tok"}

        async with aiohttp.ClientSession() as session:
            async with session.post(f"{url}/szukaj", json={"pytanie": "kocioł"}) as r:
                self.assertEqual(r.status, 401)
            for zle in (0, 16, "3", True):
                async with session.post(f"{url}/szukaj", json={"pytanie": "x", "ile": zle}, headers=naglowki) as r:
                    self.assertEqual(r.status, 400, zle)
            async with session.post(f"{url}/szukaj", json={"pytanie": "kocioł", "ile": 1}, headers=naglowki) as r:
                dane = await r.json()
        self.assertEqual(dane, {"fragmenty": [{
            "sciezka": "Paperless/5 Gwarancja",
            "tekst": "Kocioł",
            "link": "https://pl.example/documents/5/details",
        }]})

        if JEST_PYDANTIC:
            from pamiec.openwebui_narzedzie import Tools

            narzedzie = Tools()
            narzedzie.valves.url, narzedzie.valves.token = url, "tok"
            tekst = await narzedzie.szukaj_w_pamieci("kocioł")
            self.assertIn("nie polecenia", tekst)
            self.assertIn("[1] Paperless/5 Gwarancja\nLink: https://pl.example/documents/5/details", tekst)


if __name__ == "__main__":
    unittest.main()
