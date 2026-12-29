"""Klient WebDAV dla Nextclouda: rekurencyjne listowanie (PROPFIND Depth: 1) i pobieranie plików."""

from __future__ import annotations

import asyncio
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urlparse

import aiohttp

from .ekstrakcja import UszkodzonyPlik, wyciagnij_tekst
from .tekst import (
    DOZWOLONE_ROZSZ_SERWISU,
    czy_pominac_sciezke,
    czy_pominac_segment,
    limit_rozmiaru,
)

log = logging.getLogger(__name__)

PREFIKS_PAPERLESS = "pl:"  # fileid dokumentów z Paperless (patrz paperless.py)
TIMEOUT_DOKUMENTU_S = 300.0

_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    "<d:prop>"
    "<oc:fileid/>"
    "<d:getetag/>"
    "<d:getcontentlength/>"
    "<d:resourcetype/>"
    "</d:prop>"
    "</d:propfind>"
)

_NS = {
    "d": "DAV:",
    "oc": "http://owncloud.org/ns",
}


class FolderNieIstnieje(Exception):
    """Sygnalizuje, że wskazany folder w Nextcloudzie nie istnieje (HTTP 404)."""


@dataclass(frozen=True)
class PlikNC:
    sciezka: str
    fileid: str
    etag: str
    rozmiar: int


def zbuduj_link(fileid: str, link_baza: str = "", nc_url: str = "") -> str:
    """Buduje link do pliku w Nextcloudzie: {PAMIEC_LINK_BAZA}/f/{fileid} (fallback: NC_URL)."""
    baza = (link_baza or nc_url or "").strip().rstrip("/")
    fid = (fileid or "").strip()
    if not baza or not fid:
        return ""
    return f"{baza}/f/{quote(fid, safe='')}"


def _wyciagnij_sciezke_wzgledna(href: str, nc_user: str) -> str | None:
    """Wyciąga ścieżkę względną względem katalogu głównego plików użytkownika w Nextcloudzie."""
    sciezka = unquote(urlparse(href).path or "")
    znacznik = "/remote.php/dav/files/"
    idx = sciezka.find(znacznik)
    if idx < 0:
        return None
    reszta = sciezka[idx + len(znacznik) :].lstrip("/")
    if not reszta:
        return ""
    czesci = reszta.split("/", 1)
    uzytkownik = czesci[0]
    if nc_user and uzytkownik != nc_user:
        # Nextcloud może zwrócić zakodowaną lub równoważną nazwę użytkownika; w razie różnicy logujemy ostrożnie.
        if uzytkownik.casefold() != nc_user.casefold():
            return None
    wzgledna = czesci[1] if len(czesci) > 1 else ""
    return wzgledna.strip("/")


def _parsuj_multistatus(
    xml_tekst: str,
    nc_user: str,
    biezacy_katalog: str,
    pomijaj: frozenset[str] = frozenset(),
) -> tuple[list[str], list[PlikNC]]:
    """Parsuje odpowiedź XML 207 Multi-Status z PROPFIND Depth: 1."""
    root = ET.fromstring(xml_tekst)
    podkatalogi: list[str] = []
    pliki: list[PlikNC] = []
    katalog_norm = biezacy_katalog.strip("/")

    for resp in root.findall("d:response", _NS):
        href_el = resp.find("d:href", _NS)
        if href_el is None or not href_el.text:
            continue
        href = href_el.text.strip()
        wzgledna = _wyciagnij_sciezke_wzgledna(href, nc_user)
        if wzgledna is None or wzgledna == katalog_norm:
            continue

        # Wybierz propstat ze statusem 200 (jeśli jest kilka).
        prop = None
        for ps in resp.findall("d:propstat", _NS):
            st = ps.findtext("d:status", default="", namespaces=_NS)
            if "200" in st:
                prop = ps.find("d:prop", _NS)
                break
        if prop is None:
            prop = resp.find("d:propstat/d:prop", _NS)
        if prop is None:
            continue

        resourcetype = prop.find("d:resourcetype", _NS)
        czy_katalog = (
            resourcetype is not None and resourcetype.find("d:collection", _NS) is not None
        ) or href.endswith("/")

        if czy_katalog:
            segmenty = [s for s in wzgledna.split("/") if s]
            if not any(czy_pominac_segment(s, dodatkowe=pomijaj) for s in segmenty):
                podkatalogi.append(wzgledna)
            continue

        rozmiar_txt = (prop.findtext("d:getcontentlength", default="0", namespaces=_NS) or "0").strip()
        try:
            rozmiar = int(rozmiar_txt)
        except ValueError:
            rozmiar = 0

        if czy_pominac_sciezke(
            wzgledna, rozmiar=rozmiar, rozszerzenia=DOZWOLONE_ROZSZ_SERWISU, dodatkowe=pomijaj
        ):
            continue

        fileid = (prop.findtext("oc:fileid", default="", namespaces=_NS) or "").strip()
        etag = (prop.findtext("d:getetag", default="", namespaces=_NS) or "").strip().strip('"')
        pliki.append(
            PlikNC(
                sciezka=wzgledna,
                fileid=fileid,
                etag=etag,
                rozmiar=rozmiar,
            )
        )

    return podkatalogi, pliki


class KlientNextcloud:
    """Asynchroniczny klient WebDAV do odczytu notatek z Nextclouda."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        nc_url: str,
        nc_user: str,
        nc_pass: str,
        timeout_s: float = 30.0,
        pomijaj: frozenset[str] = frozenset(),
    ) -> None:
        self.session = session
        self.nc_url = (nc_url or "").strip().rstrip("/")
        self.nc_user = (nc_user or "").strip()
        self.nc_pass = nc_pass or ""
        self.timeout_s = timeout_s
        self.pomijaj = frozenset(s.strip().casefold() for s in pomijaj if s.strip())

    @property
    def dav_root(self) -> str:
        return f"{self.nc_url}/remote.php/dav/files/{quote(self.nc_user, safe='')}"

    def _auth(self) -> aiohttp.BasicAuth:
        return aiohttp.BasicAuth(self.nc_user, self.nc_pass)

    def _url_sciezki(self, wzgledna: str, *, katalog: bool = False) -> str:
        czysta = wzgledna.strip("/")
        if not czysta:
            return f"{self.dav_root}/"
        zakodowana = quote(czysta, safe="/")
        sufiks = "/" if katalog else ""
        return f"{self.dav_root}/{zakodowana}{sufiks}"

    async def _propfind_jeden(self, katalog: str) -> tuple[list[str], list[PlikNC]]:
        url = self._url_sciezki(katalog, katalog=True)
        timeout = aiohttp.ClientTimeout(total=self.timeout_s)
        headers = {
            "Depth": "1",
            "Content-Type": "application/xml; charset=utf-8",
        }
        async with self.session.request(
            "PROPFIND",
            url,
            data=_PROPFIND_BODY.encode("utf-8"),
            headers=headers,
            auth=self._auth(),
            timeout=timeout,
        ) as resp:
            if resp.status == 404:
                raise FolderNieIstnieje(f"Folder nie istnieje w Nextcloudzie: {katalog or '/'}")
            if resp.status not in (200, 207):
                resp.raise_for_status()
            xml_tekst = await resp.text()
        return _parsuj_multistatus(xml_tekst, self.nc_user, katalog, self.pomijaj)

    async def listuj_folder(self, folder: str) -> list[PlikNC]:
        """Rekurencyjnie (PROPFIND Depth: 1) listuje dozwolone pliki .md/.txt/.pdf/.docx w podanym folderze."""
        start = (folder or "").replace("\\", "/").strip("/")
        if start:
            segmenty = [s for s in start.split("/") if s]
            if any(czy_pominac_segment(s, dodatkowe=self.pomijaj) for s in segmenty):
                return []

        kolejka: list[str] = [start]
        odwiedzone: set[str] = {start}
        wynik: list[PlikNC] = []

        pierwszy = True
        while kolejka:
            biezacy = kolejka.pop(0)
            try:
                podkatalogi, pliki = await self._propfind_jeden(biezacy)
            except FolderNieIstnieje:
                if pierwszy:
                    raise
                log.warning("Podkatalog zniknął podczas skanowania: %s", biezacy)
                continue
            pierwszy = False

            wynik.extend(pliki)
            for pod in podkatalogi:
                if pod not in odwiedzone:
                    odwiedzone.add(pod)
                    kolejka.append(pod)

        return wynik

    async def pobierz_plik(self, sciezka: str) -> str:
        """Pobiera plik i zwraca jego tekst (limity: md/txt 500 KiB, pdf/docx 25 MiB)."""
        url = self._url_sciezki(sciezka, katalog=False)
        rozsz = PurePosixPath(sciezka.casefold()).suffix
        binarny = rozsz in (".pdf", ".docx")
        limit = limit_rozmiaru(sciezka)
        timeout = aiohttp.ClientTimeout(total=TIMEOUT_DOKUMENTU_S if binarny else self.timeout_s)
        dane = bytearray()
        async with self.session.get(url, auth=self._auth(), timeout=timeout) as resp:
            resp.raise_for_status()
            async for porcja in resp.content.iter_chunked(64 * 1024):
                dane += porcja
                if len(dane) > limit:
                    blad = UszkodzonyPlik if binarny else ValueError
                    raise blad(f"Plik {sciezka} przekracza limit rozmiaru ({limit} B).")
        if binarny:
            return await asyncio.to_thread(wyciagnij_tekst, rozsz, bytes(dane))
        try:
            return dane.decode("utf-8-sig")
        except UnicodeDecodeError:
            return dane.decode("utf-8", errors="replace")
