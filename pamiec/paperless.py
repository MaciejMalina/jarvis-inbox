"""Źródło dokumentów z Paperless-ngx 3.x (REST API, tekst OCR z pola `content`)."""

from __future__ import annotations

import logging
import re
from urllib.parse import quote, urlsplit, urlunsplit

import aiohttp

from .ekstrakcja import BrakTekstu, uporzadkuj
from .nextcloud import PREFIKS_PAPERLESS, PlikNC
from .tekst import czy_wrazliwa_nazwa, zamaskuj

log = logging.getLogger(__name__)

FOLDER_PAPERLESS = "Paperless"
_BIALE_RE = re.compile(r"[\s\x00-\x1f/\\]+")


def sciezka_dokumentu(doc_id: int, tytul: str) -> str:
    czysty = _BIALE_RE.sub(" ", zamaskuj(tytul or "")).strip()
    return f"{FOLDER_PAPERLESS}/{doc_id} {czysty}".rstrip()


class KlientPaperless:
    """Listuje i udostępnia dokumenty Paperless. Jedna instancja na jeden przebieg indeksowania."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        token: str,
        timeout_s: float = 60.0,
    ) -> None:
        self.session = session
        self.url = (url or "").strip().rstrip("/")
        self.token = (token or "").strip()
        self.timeout_s = timeout_s
        self._tresci: dict[str, str] = {}

    def _adres_next(self, nastepny: str) -> str:
        # "next" bywa zbudowany z innym hostem (proxy) — bierzemy tylko ścieżkę i zapytanie.
        baza = urlsplit(self.url)
        cel = urlsplit(nastepny)
        return urlunsplit((baza.scheme, baza.netloc, cel.path, cel.query, ""))

    async def listuj_folder(self, folder: str) -> list[PlikNC]:
        """Zwraca wszystkie dokumenty; każdy błąd strony przerywa listowanie wyjątkiem."""
        naglowki = {
            "Authorization": f"Token {self.token}",
            "Accept": "application/json; version=9",
        }
        timeout = aiohttp.ClientTimeout(total=self.timeout_s)
        adres: str | None = f"{self.url}/api/documents/?page_size=100&ordering=id"
        odwiedzone: set[str] = set()
        wynik: dict[str, PlikNC] = {}
        self._tresci = {}

        while adres:
            if adres in odwiedzone:
                raise RuntimeError("Paperless: pętla w stronicowaniu.")
            odwiedzone.add(adres)
            async with self.session.get(adres, headers=naglowki, timeout=timeout) as resp:
                resp.raise_for_status()
                dane = await resp.json()
            if not isinstance(dane, dict) or not isinstance(dane.get("results"), list):
                raise RuntimeError("Paperless: nieprawidłowa odpowiedź /api/documents/.")

            for dok in dane["results"]:
                doc_id = int(dok["id"])
                tytul = str(dok.get("title") or "")
                if czy_wrazliwa_nazwa(tytul):
                    continue
                sciezka = sciezka_dokumentu(doc_id, tytul)
                tresc = str(dok.get("content") or "")
                self._tresci[sciezka] = tresc
                wynik[sciezka] = PlikNC(
                    sciezka=sciezka,
                    fileid=f"{PREFIKS_PAPERLESS}{doc_id}",
                    etag=str(dok.get("modified") or ""),
                    rozmiar=len(tresc),
                )

            nastepny = dane.get("next")
            adres = self._adres_next(str(nastepny)) if nastepny else None

        return list(wynik.values())

    async def pobierz_plik(self, sciezka: str) -> str:
        tresc = uporzadkuj(self._tresci.pop(sciezka))
        if not tresc.strip():
            raise BrakTekstu("Dokument bez tekstu OCR.")
        return tresc


def zbuduj_link_paperless(doc_id: str, link_baza: str) -> str:
    baza = (link_baza or "").strip().rstrip("/")
    if not baza or not doc_id:
        return ""
    return f"{baza}/documents/{quote(doc_id, safe='')}/details"
