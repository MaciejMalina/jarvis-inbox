"""Trasy HTTP dla ekranów Zapytaj (/zapytaj) i Notatki (/notatki) w serwerze Skrzynki."""

from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import aiohttp
from aiohttp import web


from .cele import STREFA, bezpieczny_tytul
from .internet import BladInternetu, odpowiedz_z_internetu
from .nauka import (
    FOLDER_DOMYSLNY,
    FOLDERY_WIEDZY,
    PLIK_ZAPAMIETANE,
    PODFOLDER,
    PODPOWIEDZ_POPRAWKI,
    Nauka,
    PcZajety,
    czy_poprawka,
    rozpoznaj,
)

log = logging.getLogger(__name__)

_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)


def usun_think(tekst: str) -> str:
    """Usuwa bloki <think>...</think>. Kopia z pamiec/: na malince nie ma tego pakietu."""
    return _THINK_RE.sub("", tekst or "").strip()

ZAPYTAJ_TIMEOUT_S = 300.0
LIMIT_PYTANIA_NOTATKI = 1000
LIMIT_PYTANIA_OGOLNE = 4000
MAX_HISTORIA_WPISOW = 8
MAX_HISTORIA_ZNAKOW = 8000

SYSTEM_PROMPT_OGOLNE = (
    "Jesteś pomocnym, konkretnym asystentem o imieniu Jarvis. "
    "Odpowiadaj po polsku, zwięźle i rzeczowo."
)

LIMIT_NOTATKI_BAJTOW = 200 * 1024  # 200 kB
LIMIT_PROPFIND_XML_BAJTOW = 10 * 1024 * 1024  # 10 MB
MAX_CACHE_NOTATEK = 512
MAX_ROWNOLEGLOSC_NC = 6
NC_TIMEOUT_S = 30.0
LIMIT_ZAPAMIETANYCH_PYTAN = 20
_ID_PYTANIA = re.compile(r"[0-9a-zA-Z-]{8,64}")
MAX_PROB_NAZWY = 20
DOMYSLNE_FOLDERY_NOTATEK = (
    "Skrzynka", "Pamiec", "Notatki-AI", "YTFactory/vault", "YTFactory/kanal-2",
    "Enova/Wiedza", "Enova/Baza-wiedzy", "IT/Wiedza", "Studia/Wiedza",
)
FOLDER_ZAPISU = "Skrzynka"
FOLDERY_ZAPISU_WIEDZY = frozenset(f"{f}/{PODFOLDER}" for f in (*FOLDERY_WIEDZY, FOLDER_DOMYSLNY))
ZABLOKOWANY_FOLDER = "sekrety"
MAX_GLEBOKOSC_NOTATEK = 6
MAX_KATALOGOW_NOTATEK = 300
MAX_PLIKOW_NOTATEK = 2000

_ZNAKI_KONTROLNE_RE = re.compile(r"[\x00-\x1f\x7f]+")
_NIEBEZPIECZNY_XML_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_NS_DAV = {"d": "DAV:"}

_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:">'
    "<d:prop>"
    "<d:getlastmodified/>"
    "<d:getetag/>"
    "<d:getcontentlength/>"
    "<d:resourcetype/>"
    "</d:prop>"
    "</d:propfind>"
)

_HTML_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_JSON_HEADERS = {"Cache-Control": "no-store"}

_ZAPYTAJ_HTML_PATH = Path(__file__).with_name("zapytaj.html")
_NOTATKI_HTML_PATH = Path(__file__).with_name("notatki.html")


@dataclass(frozen=True)
class PozycjaNotatki:
    nazwa: str  # id = ścieżka względem korzenia WebDAV, np. "Pamiec/sub/a.md"
    folder: str
    rozmiar: int
    etag: str
    zmodyfikowano: str
    ts: float
    za_duza: bool

    @property
    def tylko_odczyt(self) -> bool:
        return not czy_zapisywalna(self.nazwa)


def _url_dozwolony(url: str) -> bool:
    if not url or _ZNAKI_KONTROLNE_RE.search(url):
        return False
    parsed = urlsplit(url)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _oczysc_etag(wartosc: str | None) -> str:
    if not wartosc or not isinstance(wartosc, str):
        return ""
    czysty = _ZNAKI_KONTROLNE_RE.sub("", wartosc).strip()
    if czysty.startswith("W/"):
        czysty = czysty[2:].strip()
    czysty = czysty.strip('"').replace('"', "").strip()
    return czysty


def waliduj_nazwe_notatki(nazwa: str) -> str | None:
    """Waliduje samą nazwę pliku .md bez ścieżek, '..' i znaków kontrolnych."""
    if not isinstance(nazwa, str) or not nazwa or len(nazwa) > 255:
        return None
    if "/" in nazwa or "\\" in nazwa or ".." in nazwa:
        return None
    if _ZNAKI_KONTROLNE_RE.search(nazwa):
        return None
    if not nazwa.lower().endswith(".md"):
        return None
    if not nazwa[:-3].strip():
        return None
    return nazwa


def przygotuj_historie_ogolne(historia: Any) -> list[dict[str, str]]:
    """Filtruje historię rozmowy: tylko role user/assistant, maks. 8 wpisów i 8000 znaków."""
    if not isinstance(historia, list):
        return []
    kandydaci: list[tuple[str, str]] = []
    for wpis in historia:
        if not isinstance(wpis, dict):
            continue
        rola = wpis.get("rola")
        tresc = wpis.get("tresc")
        if rola not in ("user", "assistant") or not isinstance(tresc, str):
            continue
        tekst = tresc.strip()
        if not tekst:
            continue
        kandydaci.append((rola, tekst))

    wybrane: list[dict[str, str]] = []
    suma = 0
    for rola, tekst in reversed(kandydaci[-MAX_HISTORIA_WPISOW:]):
        dl = len(tekst)
        if suma + dl <= MAX_HISTORIA_ZNAKOW:
            wybrane.append({"role": rola, "content": tekst})
            suma += dl
        else:
            pozostalo = MAX_HISTORIA_ZNAKOW - suma
            if not wybrane and pozostalo > 0:
                wybrane.append({"role": rola, "content": tekst[-pozostalo:]})
            break
    wybrane.reverse()
    return wybrane


def _zabron_dtd(*_args: Any, **_kwargs: Any) -> Any:
    raise ValueError("Niedozwolona deklaracja DTD lub encji w odpowiedzi XML.")


def _parsuj_xml_bezpiecznie(xml_bajty: bytes) -> ET.Element:
    """Parsuje XML z wyłączonym DTD / encjami zewnętrznymi i limitem rozmiaru."""
    if len(xml_bajty) > LIMIT_PROPFIND_XML_BAJTOW:
        raise ValueError("Odpowiedź PROPFIND przekracza dopuszczalny rozmiar.")
    if _NIEBEZPIECZNY_XML_RE.search(xml_bajty):
        raise ValueError("Odpowiedź XML zawiera niedozwoloną deklarację DTD/ENTITY.")

    parser = ET.XMLParser()
    expat = getattr(parser, "parser", None)
    if expat is not None:
        expat.StartDoctypeDeclHandler = _zabron_dtd
        expat.EntityDeclHandler = _zabron_dtd
        expat.UnparsedEntityDeclHandler = _zabron_dtd
        expat.ExternalEntityRefHandler = _zabron_dtd
    parser.feed(xml_bajty)
    return parser.close()


def _parsuj_date_http(wartosc: str) -> tuple[str, float]:
    tekst = (wartosc or "").strip()
    if not tekst:
        return "", 0.0
    try:
        dt = parsedate_to_datetime(tekst)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.isoformat(), dt_utc.timestamp()
    except (TypeError, ValueError, OverflowError):
        return "", 0.0


def _segment_poprawny(segment: str) -> bool:
    """Segment ścieżki WebDAV: niepusty, bez kropki na początku (., .., ukryte), ukośników, backslashy i znaków kontrolnych."""
    if not segment or len(segment) > 255 or segment.startswith("."):
        return False
    if "/" in segment or "\\" in segment:
        return False
    return _ZNAKI_KONTROLNE_RE.search(segment) is None


def przetworz_foldery_notatek(surowe: str) -> tuple[str, ...]:
    """Lista folderów z NOTATKI_FOLDERY (pusta wartość = domyślne). Sekrety i błędne wpisy są pomijane."""
    if surowe.strip():
        kandydaci = [czesc.strip().strip("/") for czesc in surowe.split(",")]
    else:
        kandydaci = list(DOMYSLNE_FOLDERY_NOTATEK)
    wynik: list[str] = []
    for folder in kandydaci:
        if not folder:
            continue
        segmenty = folder.split("/")
        if not all(_segment_poprawny(s) for s in segmenty) or any(x.casefold() == ZABLOKOWANY_FOLDER for x in segmenty):
            log.warning("Pomijam niedozwolony folder notatek: %r", folder)
            continue
        if folder not in wynik:
            wynik.append(folder)
    return tuple(wynik)


def folder_notatki_dla_id(nazwa: str, foldery: tuple[str, ...]) -> str | None:
    """Zwraca dozwolony folder, w którym leży notatka o id (ścieżka od korzenia WebDAV), albo None."""
    if not isinstance(nazwa, str) or not nazwa or len(nazwa) > 1024:
        return None
    segmenty = nazwa.split("/")
    if not all(_segment_poprawny(s) for s in segmenty):
        return None
    if any(s.casefold() == ZABLOKOWANY_FOLDER for s in segmenty):
        return None
    if waliduj_nazwe_notatki(segmenty[-1]) is None:
        return None
    pasujace = [f for f in foldery if nazwa.startswith(f + "/")]
    return max(pasujace, key=len) if pasujace else None


def czy_zapisywalna(nazwa: str) -> bool:
    """Tworzyć i edytować można pliki bezpośrednio w Skrzynce i w folderach wiedzy (do poprawiania)."""
    folder, _, plik = nazwa.rpartition("/")
    return bool(plik) and (folder == FOLDER_ZAPISU or folder in FOLDERY_ZAPISU_WIEDZY)


def _id_z_href(href: str, nc_user: str) -> tuple[str, bool] | None:
    """Wyciąga id (ścieżkę od korzenia użytkownika) i flagę katalogu z href WebDAV.

    Dzieli ścieżkę PRZED odkodowaniem, więc zakodowany %2F nie staje się separatorem.
    """
    sciezka = urlsplit(href).path or ""
    znacznik = "/remote.php/dav/files/"
    idx = sciezka.find(znacznik)
    if idx < 0:
        return None
    reszta = sciezka[idx + len(znacznik) :]
    is_dir = reszta.endswith("/")
    czesci = reszta.split("/")
    if is_dir:
        czesci = czesci[:-1]
    if len(czesci) < 2:
        return None
    uzytkownik = unquote(czesci[0])
    if nc_user and uzytkownik.casefold() != nc_user.casefold():
        return None
    segmenty = [unquote(c) for c in czesci[1:]]
    if not all(_segment_poprawny(s) for s in segmenty):
        return None
    return "/".join(segmenty), is_dir


def parsuj_propfind_katalogu(
    xml_bajty: bytes, nc_user: str, katalog: str, foldery: tuple[str, ...]
) -> tuple[list[PozycjaNotatki], list[str]]:
    """Parsuje 207 Multi-Status dla jednego katalogu (Depth: 1).

    Zwraca pliki .md leżące bezpośrednio w katalogu oraz jego podkatalogi (id od korzenia WebDAV).
    """
    root = _parsuj_xml_bezpiecznie(xml_bajty)
    pliki: list[PozycjaNotatki] = []
    podkatalogi: list[str] = []
    widziane: set[str] = set()
    prefiks = katalog + "/"

    for resp in root.findall("d:response", _NS_DAV):
        href_el = resp.find("d:href", _NS_DAV)
        if href_el is None or not href_el.text:
            continue
        wpis = _id_z_href(href_el.text.strip(), nc_user)
        if wpis is None:
            continue
        id_wpisu, is_dir = wpis
        if not id_wpisu.startswith(prefiks) or "/" in id_wpisu[len(prefiks) :] or id_wpisu in widziane:
            continue

        prop = None
        for ps in resp.findall("d:propstat", _NS_DAV):
            status_txt = ps.findtext("d:status", default="", namespaces=_NS_DAV)
            if "200" in status_txt:
                prop = ps.find("d:prop", _NS_DAV)
                break
        if prop is None:
            prop = resp.find("d:propstat/d:prop", _NS_DAV)
        if prop is None:
            continue

        resourcetype = prop.find("d:resourcetype", _NS_DAV)
        if resourcetype is not None and resourcetype.find("d:collection", _NS_DAV) is not None:
            is_dir = True
        widziane.add(id_wpisu)
        if is_dir:
            podkatalogi.append(id_wpisu)
            continue

        folder = folder_notatki_dla_id(id_wpisu, foldery)
        if folder is None:
            continue

        rozmiar_txt = (prop.findtext("d:getcontentlength", default="0", namespaces=_NS_DAV) or "0").strip()
        try:
            rozmiar = max(0, int(rozmiar_txt))
        except ValueError:
            rozmiar = 0

        etag = _oczysc_etag(prop.findtext("d:getetag", default="", namespaces=_NS_DAV))
        lm_raw = prop.findtext("d:getlastmodified", default="", namespaces=_NS_DAV) or ""
        zmodyfikowano, ts = _parsuj_date_http(lm_raw)

        pliki.append(
            PozycjaNotatki(
                nazwa=id_wpisu,
                folder=folder,
                rozmiar=rozmiar,
                etag=etag,
                zmodyfikowano=zmodyfikowano,
                ts=ts,
                za_duza=rozmiar > LIMIT_NOTATKI_BAJTOW,
            )
        )

    return pliki, podkatalogi


def _utworz_fragment(tresc: str, szukane: str, promien: int = 70) -> str:
    """Tworzy krótki fragment tekstu wokół pierwszego trafienia (zwykły tekst)."""
    if not tresc or not szukane:
        return ""
    idx = tresc.casefold().find(szukane)
    if idx < 0:
        return ""
    start = max(0, idx - promien)
    koniec = min(len(tresc), idx + len(szukane) + promien)
    wycinek = re.sub(r"\s+", " ", tresc[start:koniec]).strip()
    if start > 0:
        wycinek = "…" + wycinek
    if koniec < len(tresc):
        wycinek = wycinek + "…"
    return wycinek


class Ekrany:
    """Obsługa ekranów Zapytaj i Notatki rejestrowana w aplikacji aiohttp SerwerHTTP."""

    def __init__(
        self,
        cfg: Any,
        autoryzacja_ok: Callable[[web.Request], bool],
        pobierz_sesje: Callable[[], aiohttp.ClientSession],
        *,
        teraz_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.cfg = cfg
        self._autoryzacja_ok = autoryzacja_ok
        self._pobierz_sesje = pobierz_sesje
        self._pytania: dict[str, asyncio.Future] = {}
        self._teraz_fn = teraz_fn or (lambda: datetime.now(STREFA))
        self.powiadom: Callable[[str, bool], Any] | None = None  # ustawia cog (Discord)
        self._nauka: Nauka | None = None
        # Cache treści do wyszukiwania: nazwa -> (etag, tresc)
        self._cache_notatek: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._foldery = przetworz_foldery_notatek(getattr(cfg, "notatki_foldery", "") or "")

    @property
    def nauka(self) -> Nauka:
        if self._nauka is None:
            self._nauka = self._zbuduj_nauke()
        return self._nauka

    def zarejestruj(self, app: web.Application) -> None:
        app.router.add_get("/zapytaj", self._zapytaj_html)
        app.router.add_post("/zapytaj/api", self._zapytaj_api)
        app.router.add_get("/notatki", self._notatki_html)
        app.router.add_get("/notatki/api", self._notatki_lista)
        app.router.add_post("/notatki/api", self._notatki_nowa)
        app.router.add_get("/notatki/api/{nazwa:.+}", self._notatki_pobierz)
        app.router.add_put("/notatki/api/{nazwa:.+}", self._notatki_zapisz)

    def _sprawdz_zapis(self, request: web.Request) -> web.Response | None:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        if request.headers.get("X-Skrzynka", "").strip() != "1":
            return web.json_response(
                {"ok": False, "blad": "Brak wymaganego nagłówka X-Skrzynka."},
                status=403,
            )
        return None

    def _ma_nc(self) -> bool:
        return bool((self.cfg.nc_url or "").strip() and (self.cfg.nc_user or "").strip())

    def _nc_root_url(self) -> str:
        nc_url = self.cfg.nc_url.strip().rstrip("/")
        nc_user = self.cfg.nc_user.strip()
        return f"{nc_url}/remote.php/dav/files/{quote(nc_user, safe='')}"

    def _nc_katalog_url(self) -> str:
        return f"{self._nc_root_url()}/{quote(FOLDER_ZAPISU, safe='')}"

    def _nc_url_sciezki(self, sciezka: str) -> str:
        """URL zasobu o id względnym od korzenia WebDAV; każdy segment kodowany osobno."""
        return f"{self._nc_root_url()}/" + "/".join(quote(s, safe="") for s in sciezka.split("/"))

    def _nc_auth(self) -> aiohttp.BasicAuth:
        return aiohttp.BasicAuth(self.cfg.nc_user.strip(), self.cfg.nc_pass or "")

    def _cache_pobierz(self, nazwa: str, etag: str) -> str | None:
        if not etag:
            return None
        wpis = self._cache_notatek.get(nazwa)
        if wpis is None or wpis[0] != etag:
            return None
        self._cache_notatek.move_to_end(nazwa)
        return wpis[1]

    def _cache_zapisz(self, nazwa: str, etag: str, tresc: str) -> None:
        if not etag:
            self._cache_notatek.pop(nazwa, None)
            return
        self._cache_notatek[nazwa] = (etag, tresc)
        self._cache_notatek.move_to_end(nazwa)
        while len(self._cache_notatek) > MAX_CACHE_NOTATEK:
            self._cache_notatek.popitem(last=False)

    # ── Zapytaj ─────────────────────────────────────────────────────────────

    async def _zapytaj_html(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        try:
            html = _ZAPYTAJ_HTML_PATH.read_text(encoding="utf-8")
        except OSError:
            return web.json_response({"ok": False, "blad": "Brak pliku strony Zapytaj."}, status=500)
        return web.Response(
            text=html,
            content_type="text/html",
            charset="utf-8",
            headers=_HTML_HEADERS,
        )

    async def _zapytaj_api(self, request: web.Request) -> web.Response:
        blad_auth = self._sprawdz_zapis(request)
        if blad_auth is not None:
            return blad_auth

        try:
            dane = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "blad": "Oczekiwano poprawnego JSON-a."},
                status=400,
                headers=_JSON_HEADERS,
            )

        if not isinstance(dane, dict):
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowy format żądania."},
                status=400,
                headers=_JSON_HEADERS,
            )

        pytanie_raw = dane.get("pytanie")
        if not isinstance(pytanie_raw, str) or not pytanie_raw.strip():
            return web.json_response(
                {"ok": False, "blad": "Wpisz pytanie."},
                status=400,
                headers=_JSON_HEADERS,
            )
        pytanie = pytanie_raw.strip()
        id_pytania = dane.get("id")
        if not (isinstance(id_pytania, str) and _ID_PYTANIA.fullmatch(id_pytania)):
            id_pytania = None

        tryb = dane.get("tryb", "notatki")
        if tryb not in ("notatki", "ogolne", "internet"):
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowy tryb (dozwolone: notatki, ogolne, internet)."},
                status=400,
                headers=_JSON_HEADERS,
            )

        def _odpowiedz() -> Any:
            polecenie = rozpoznaj(pytanie)
            if polecenie is not None:
                return self._polecenie_nauki(*polecenie, dane.get("historia"))
            if tryb == "notatki":
                return self._zapytaj_z_notatek(pytanie)
            if tryb == "internet":
                return self._zapytaj_internet(pytanie)
            return self._zapytaj_ogolne(pytanie, dane.get("historia"))

        if id_pytania is None:
            return await _odpowiedz()
        return await self._odpowiedz_raz(id_pytania, _odpowiedz)

    async def _odpowiedz_raz(self, id_pytania: str, odpowiedz: Callable[[], Any]) -> web.Response:
        """Jedno liczenie na identyfikator: telefon po zerwanym połączeniu pyta jeszcze raz i dostaje tę samą odpowiedź."""
        zadanie = self._pytania.get(id_pytania)
        if zadanie is None or (zadanie.done() and (zadanie.cancelled() or zadanie.exception() or zadanie.result().status != 200)):
            zadanie = asyncio.ensure_future(odpowiedz())
            self._pytania[id_pytania] = zadanie
            gotowe = [k for k, z in self._pytania.items() if z.done() and k != id_pytania]
            for k in gotowe[: max(0, len(self._pytania) - LIMIT_ZAPAMIETANYCH_PYTAN)]:
                del self._pytania[k]
        # shield: rozłączenie telefonu nie przerywa liczenia
        wynik = await asyncio.shield(zadanie)
        return web.Response(
            body=wynik.body, status=wynik.status, content_type="application/json", headers=_JSON_HEADERS
        )

    async def _zapytaj_z_notatek(self, pytanie: str) -> web.Response:
        if len(pytanie) > LIMIT_PYTANIA_NOTATKI:
            return web.json_response(
                {
                    "ok": False,
                    "blad": f"Pytanie w trybie z notatek przekracza limit {LIMIT_PYTANIA_NOTATKI} znaków.",
                },
                status=400,
                headers=_JSON_HEADERS,
            )

        pamiec_url = (self.cfg.pamiec_url or "").strip().rstrip("/")
        pamiec_token = (self.cfg.pamiec_token or "").strip()
        if not pamiec_url or not pamiec_token:
            return web.json_response(
                {
                    "ok": False,
                    "blad": "Usługa Pamięci z notatek nie jest skonfigurowana.",
                    "serwer_niedostepny": True,
                },
                status=503,
                headers=_JSON_HEADERS,
            )

        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=ZAPYTAJ_TIMEOUT_S)
        try:
            async with sesja.post(
                f"{pamiec_url}/pytaj",
                json={"pytanie": pytanie},
                headers={"Authorization": f"Bearer {pamiec_token}"},
                timeout=timeout,
            ) as resp:
                odp_json: dict[str, Any] | None = None
                try:
                    parsowane = await resp.json(content_type=None)
                    if isinstance(parsowane, dict):
                        odp_json = parsowane
                except ValueError:
                    odp_json = None

                if resp.status == 400:
                    kom = str((odp_json or {}).get("blad") or "Nieprawidłowe pytanie.")
                    return web.json_response({"ok": False, "blad": kom}, status=400, headers=_JSON_HEADERS)

                if resp.status in (502, 503, 504):
                    return web.json_response(
                        {
                            "ok": False,
                            "blad": "Serwer z modelem lub pamięcią jest chwilowo niedostępny (może być uśpiony).",
                            "serwer_niedostepny": True,
                        },
                        status=503,
                        headers=_JSON_HEADERS,
                    )

                if resp.status < 200 or resp.status >= 300:
                    kom = str((odp_json or {}).get("blad") or f"Błąd usługi Pamięci (HTTP {resp.status}).")
                    return web.json_response({"ok": False, "blad": kom}, status=502, headers=_JSON_HEADERS)

                if odp_json is None:
                    return web.json_response(
                        {"ok": False, "blad": "Usługa Pamięci zwróciła nieprawidłową odpowiedź."},
                        status=502,
                        headers=_JSON_HEADERS,
                    )

                odpowiedz = usun_think(str(odp_json.get("odpowiedz") or "")).strip()
                if not odpowiedz:
                    return web.json_response(
                        {"ok": False, "blad": "Usługa Pamięci zwróciła pustą odpowiedź."},
                        status=502,
                        headers=_JSON_HEADERS,
                    )

                zrodla_raw = odp_json.get("zrodla")
                zrodla: list[dict[str, str]] = []
                if isinstance(zrodla_raw, list):
                    for z in zrodla_raw:
                        if not isinstance(z, dict):
                            continue
                        nazwa_raw = z.get("nazwa") or z.get("sciezka") or ""
                        if not isinstance(nazwa_raw, str):
                            continue
                        nazwa = _ZNAKI_KONTROLNE_RE.sub("", nazwa_raw).strip()
                        if not nazwa:
                            continue
                        link_raw = z.get("link")
                        link = ""
                        if isinstance(link_raw, str):
                            kandydat_link = link_raw.strip()
                            if _url_dozwolony(kandydat_link):
                                link = kandydat_link
                        zrodla.append({"nazwa": nazwa[:200], "link": link})

                return web.json_response(
                    {"ok": True, "odpowiedz": odpowiedz, "zrodla": zrodla},
                    headers=_JSON_HEADERS,
                )
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd połączenia z usługą Pamięci (%s): %s", pamiec_url, exc)
            return web.json_response(
                {
                    "ok": False,
                    "blad": "Serwer jest niedostępny lub uśpiony. Obudź serwer i ponów pytanie.",
                    "serwer_niedostepny": True,
                },
                status=503,
                headers=_JSON_HEADERS,
            )

    # ── Nauka ───────────────────────────────────────────────────────────────

    def _nazwa_modelu(self) -> str:
        return (self.cfg.ollama_model or "").strip() or "qwen3.5:4b"

    async def _model(self, wiadomosci: list[dict[str, str]], format: Any = None) -> str:
        ollama_url = (self.cfg.ollama_url or "").strip().rstrip("/")
        zadanie: dict[str, Any] = {
            "model": self._nazwa_modelu(), "stream": False, "think": False, "messages": wiadomosci,
            "options": {"num_ctx": 8192, "temperature": 0.2, "repeat_penalty": 1.15, "num_predict": 1800},
        }
        if format is not None:
            zadanie["format"] = format
        async with self._pobierz_sesje().post(
            f"{ollama_url}/api/chat", json=zadanie,
            timeout=aiohttp.ClientTimeout(total=ZAPYTAJ_TIMEOUT_S),
        ) as resp:
            resp.raise_for_status()
            body = await resp.json(content_type=None)
        tresc = usun_think(str(((body or {}).get("message") or {}).get("content") or ""))
        if not tresc:
            raise BladInternetu("Model zwrócił pustą odpowiedź.")
        return tresc

    def _ma_pc(self) -> bool:
        return bool(getattr(self.cfg, "pc_url", "") and getattr(self.cfg, "pc_klucz", ""))

    async def _model_pc(self, wiadomosci: list[dict[str, str]], format: Any = None) -> str:
        """Model na karcie z PC do grania, przez proxy, które samo budzi komputer."""
        zadanie: dict[str, Any] = {
            "model": self.cfg.pc_model, "stream": False, "messages": wiadomosci,
            "temperature": 0.2, "repeat_penalty": 1.1, "max_tokens": 3000,
        }
        if format is not None:
            zadanie["response_format"] = {"type": "json_schema", "json_schema": {"name": "plan", "schema": format}}
        async with self._pobierz_sesje().post(
            f"{self.cfg.pc_url.rstrip('/')}/v1/chat/completions", json=zadanie,
            headers={"Authorization": f"Bearer {self.cfg.pc_klucz}"},
            timeout=aiohttp.ClientTimeout(total=1200),  # budzenie PC, ładowanie modelu i liczenie
        ) as resp:
            if resp.status in (502, 503, 504):
                raise PcZajety()
            resp.raise_for_status()
            body = await resp.json(content_type=None)
        wybory = (body or {}).get("choices") or [{}]
        tresc = usun_think(str((wybory[0].get("message") or {}).get("content") or ""))
        if not tresc:
            raise BladInternetu("Model zwrócił pustą odpowiedź.")
        return tresc

    async def _obudz_serwer(self) -> None:
        url = (self.cfg.ollama_url or "").strip().rstrip("/")
        panel = (getattr(self.cfg, "panel_url", "") or "").strip().rstrip("/")

        async def gotowy() -> bool:
            try:
                async with self._pobierz_sesje().get(
                    f"{url}/api/version", timeout=aiohttp.ClientTimeout(total=8)
                ) as resp:
                    return resp.status == 200
            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError):
                return False

        if await gotowy() or not panel:
            return
        async with self._pobierz_sesje().post(
            f"{panel}/api/serwer/wake", json={}, timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            resp.raise_for_status()
        for _ in range(30):
            await asyncio.sleep(10)
            if await gotowy():
                await asyncio.sleep(30)  # Nextcloud i Pamięć wstają chwilę po Ollamie
                return

    async def _zapamietane(self) -> str:
        """To, co mu kiedyś wyjaśniłem; najnowsze na końcu, przycięte do rozsądnej długości."""
        if not self._ma_nc():
            return ""
        wpisy: list[str] = []
        try:
            for folder in (*FOLDERY_WIEDZY, FOLDER_DOMYSLNY):
                obecny = await self._czytaj_wiedze(f"{folder}/{PODFOLDER}/{PLIK_ZAPAMIETANE}")
                if obecny:
                    wpisy += [w for w in obecny[0].splitlines() if w.startswith("- ")]
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Nie udało się odczytać zapamiętanych: %s", exc)
        return "\n".join(sorted(wpisy))[-3000:]

    async def _czytaj_wiedze(self, sciezka: str) -> tuple[str, str] | None:
        # spis modułów ze strony producenta bywa większy niż limit zwykłej notatki
        st, tresc, etag, _ = await self._pobierz_tresc_nc(sciezka, limit_bajtow=2 * 1024 * 1024)
        if st == 404:
            return None
        if st != 200:
            raise OSError(f"Nextcloud: nie można odczytać {sciezka} (HTTP {st})")
        return tresc, etag

    async def _zapisz_wiedze(self, sciezka: str, tresc: str, etag: str) -> None:
        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=NC_TIMEOUT_S)
        segmenty = sciezka.split("/")
        for i in range(1, len(segmenty)):
            url = self._nc_url_sciezki("/".join(segmenty[:i])) + "/"
            async with sesja.request("MKCOL", url, auth=self._nc_auth(), timeout=timeout) as resp:
                if resp.status not in (201, 405):
                    raise OSError(f"Nextcloud: nie można utworzyć folderu (HTTP {resp.status})")
        naglowki = {"Content-Type": "text/markdown; charset=utf-8"}
        naglowki["If-Match" if etag else "If-None-Match"] = f'"{etag}"' if etag else "*"
        async with sesja.put(
            self._nc_url_sciezki(sciezka), data=tresc.encode("utf-8"), headers=naglowki,
            auth=self._nc_auth(), timeout=timeout,
        ) as resp:
            if resp.status not in (200, 201, 204):
                raise OSError(f"Nextcloud: zapis {sciezka} odrzucony (HTTP {resp.status})")

    async def _listuj_wiedze(self, folder: str) -> list[str]:
        st, xml_bajty = await self._propfind_katalogu(folder)
        if st == 404:
            return []
        if st != 200:
            raise OSError(f"Nextcloud: nie można odczytać folderu {folder} (HTTP {st})")
        pliki, _ = parsuj_propfind_katalogu(xml_bajty, self.cfg.nc_user.strip(), folder, (folder,))
        return [p.nazwa.rsplit("/", 1)[-1] for p in pliki]

    async def _pamiec(self, sciezka: str, dane: dict[str, Any]) -> dict[str, Any]:
        url = (self.cfg.pamiec_url or "").strip().rstrip("/")
        token = (self.cfg.pamiec_token or "").strip()
        if not url or not token:
            return {}
        async with self._pobierz_sesje().post(
            f"{url}{sciezka}", json=dane, headers={"Authorization": f"Bearer {token}"},
            timeout=aiohttp.ClientTimeout(total=NC_TIMEOUT_S),
        ) as resp:
            resp.raise_for_status()
            return await resp.json(content_type=None) or {}

    async def _pamiec_szukaj(self, fraza: str) -> list[str]:
        odp = await self._pamiec("/szukaj", {"pytanie": fraza[:1000], "ile": 4})
        return [str(f.get("tekst") or "") for f in odp.get("fragmenty", [])]

    async def _indeksuj_pamiec(self) -> None:
        await self._pamiec("/indeksuj", {})

    def _zbuduj_nauke(self) -> Nauka:
        pc = self._ma_pc()
        return Nauka(
            model=self._model_pc if pc else self._model,
            zapas=(self._model, self._nazwa_modelu()) if pc else None,
            obudz=self._obudz_serwer,
            czytaj=self._czytaj_wiedze,
            zapisz=self._zapisz_wiedze,
            listuj=self._listuj_wiedze,
            pamiec_szukaj=self._pamiec_szukaj,
            indeksuj=self._indeksuj_pamiec,
            stan=Path(self.cfg.pliki_dir).parent / "nauka.json",
            nazwa_modelu=self.cfg.pc_model if pc else self._nazwa_modelu(),
            powiadom=self.powiadom,
            teraz=self._teraz_fn,
        )

    async def _polecenie_nauki(self, rodzaj: str, tresc: str, historia: Any = None) -> web.Response:
        def ok(tekst: str) -> web.Response:
            return web.json_response({"ok": True, "odpowiedz": tekst, "zrodla": []}, headers=_JSON_HEADERS)

        if rodzaj == "status":
            return ok(self.nauka.opis_stanu())
        niedostepny = web.json_response(
            {"ok": False, "blad": "Serwer jest niedostępny lub uśpiony. Obudź serwer i ponów pytanie.",
             "serwer_niedostepny": True},
            status=503, headers=_JSON_HEADERS,
        )
        if not self._ma_nc() or not (self.cfg.ollama_url or "").strip():
            return niedostepny
        try:
            if rodzaj == "zapamietaj" and not tresc:
                wczesniejsze = [w["content"] for w in przygotuj_historie_ogolne(historia) if w["role"] == "user"]
                if not wczesniejsze:
                    return ok("Napisz po „zapamiętaj:”, co mam zapamiętać.")
                tresc = wczesniejsze[-1]
            if rodzaj == "zapamietaj":
                return ok(await self.nauka.zapamietaj(tresc))
            async with self._pobierz_sesje().get(
                f"{self.cfg.ollama_url.strip().rstrip('/')}/api/version",
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                resp.raise_for_status()
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Nauka: serwer niedostępny (%s)", exc)
            return niedostepny
        return ok(self.nauka.rozpocznij(tresc))

    async def _zapytaj_internet(self, pytanie: str) -> web.Response:
        def blad(tekst: str, status: int, **reszta: Any) -> web.Response:
            return web.json_response({"ok": False, "blad": tekst, **reszta}, status=status, headers=_JSON_HEADERS)

        if len(pytanie) > LIMIT_PYTANIA_NOTATKI:
            return blad(f"Pytanie przekracza limit {LIMIT_PYTANIA_NOTATKI} znaków.", 400)
        ollama_url = (self.cfg.ollama_url or "").strip().rstrip("/")
        niedostepny = "Serwer z modelem jest niedostępny lub uśpiony. Obudź serwer i ponów pytanie."
        if not ollama_url:
            return blad(niedostepny, 503, serwer_niedostepny=True)
        try:
            odpowiedz, zrodla = await odpowiedz_z_internetu(pytanie, self._model)
        except BladInternetu as exc:
            return blad(str(exc), 502)
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Tryb internet: model niedostępny (%s)", exc)
            return blad(niedostepny, 503, serwer_niedostepny=True)
        return web.json_response({"ok": True, "odpowiedz": odpowiedz, "zrodla": zrodla}, headers=_JSON_HEADERS)

    async def _zapytaj_ogolne(self, pytanie: str, historia_raw: Any) -> web.Response:
        if len(pytanie) > LIMIT_PYTANIA_OGOLNE:
            return web.json_response(
                {
                    "ok": False,
                    "blad": f"Pytanie przekracza limit {LIMIT_PYTANIA_OGOLNE} znaków.",
                },
                status=400,
                headers=_JSON_HEADERS,
            )

        ollama_url = (self.cfg.ollama_url or "").strip().rstrip("/")
        if not ollama_url:
            return web.json_response(
                {
                    "ok": False,
                    "blad": "Serwer modelu (Ollama) nie jest skonfigurowany.",
                    "serwer_niedostepny": True,
                },
                status=503,
                headers=_JSON_HEADERS,
            )

        model = (self.cfg.ollama_model or "").strip() or "qwen3.5:4b"
        system = SYSTEM_PROMPT_OGOLNE
        if zapamietane := await self._zapamietane():
            system += ("\n\nTo użytkownik wyjaśnił Ci wcześniej; traktuj to jako prawdę, ważniejszą niż Twoja "
                       "wiedza:\n" + zapamietane)
        wiadomosci: list[dict[str, str]] = [{"role": "system", "content": system}]
        wiadomosci.extend(przygotuj_historie_ogolne(historia_raw))
        wiadomosci.append({"role": "user", "content": pytanie})

        payload = {
            "model": model,
            "stream": False,
            "think": False,
            "messages": wiadomosci,
        }

        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=ZAPYTAJ_TIMEOUT_S)
        try:
            async with sesja.post(
                f"{ollama_url}/api/chat",
                json=payload,
                timeout=timeout,
            ) as resp:
                if resp.status in (502, 503, 504):
                    return web.json_response(
                        {
                            "ok": False,
                            "blad": "Serwer z modelem jest niedostępny lub uśpiony. Obudź serwer i ponów pytanie.",
                            "serwer_niedostepny": True,
                        },
                        status=503,
                        headers=_JSON_HEADERS,
                    )
                if resp.status < 200 or resp.status >= 300:
                    return web.json_response(
                        {"ok": False, "blad": f"Ollama zwróciła błąd HTTP {resp.status}."},
                        status=502,
                        headers=_JSON_HEADERS,
                    )
                try:
                    body = await resp.json(content_type=None)
                except ValueError:
                    return web.json_response(
                        {"ok": False, "blad": "Ollama zwróciła nieprawidłową odpowiedź."},
                        status=502,
                        headers=_JSON_HEADERS,
                    )

                surowa = ""
                if isinstance(body, dict):
                    msg = body.get("message")
                    if isinstance(msg, dict):
                        surowa = str(msg.get("content") or "")
                odpowiedz = usun_think(surowa)
                if not odpowiedz:
                    return web.json_response(
                        {"ok": False, "blad": "Model zwrócił pustą odpowiedź."},
                        status=502,
                        headers=_JSON_HEADERS,
                    )
                if czy_poprawka(pytanie):
                    odpowiedz += PODPOWIEDZ_POPRAWKI
                return web.json_response(
                    {"ok": True, "odpowiedz": odpowiedz, "zrodla": []},
                    headers=_JSON_HEADERS,
                )
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd połączenia z Ollamą (%s): %s", ollama_url, exc)
            return web.json_response(
                {
                    "ok": False,
                    "blad": "Serwer z modelem jest niedostępny lub uśpiony. Obudź serwer i ponów pytanie.",
                    "serwer_niedostepny": True,
                },
                status=503,
                headers=_JSON_HEADERS,
            )

    # ── Notatki ─────────────────────────────────────────────────────────────

    async def _notatki_html(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        try:
            html = _NOTATKI_HTML_PATH.read_text(encoding="utf-8")
        except OSError:
            return web.json_response({"ok": False, "blad": "Brak pliku strony Notatki."}, status=500)
        return web.Response(
            text=html,
            content_type="text/html",
            charset="utf-8",
            headers=_HTML_HEADERS,
        )

    def _nc_niedostepny_resp(self, komunikat: str = "") -> web.Response:
        return web.json_response(
            {
                "ok": False,
                "blad": komunikat
                or "Nextcloud jest niedostępny lub serwer śpi. Obudź serwer i spróbuj ponownie.",
                "serwer_niedostepny": True,
            },
            status=503,
            headers=_JSON_HEADERS,
        )

    async def _pobierz_tresc_nc(
        self,
        nazwa: str,
        *,
        limit_bajtow: int = LIMIT_NOTATKI_BAJTOW,
    ) -> tuple[int, str, str, int]:
        """Pobiera plik z NC. Zwraca (status_http, tresc, etag, rozmiar). 413 gdy za duży."""
        plik_url = self._nc_url_sciezki(nazwa)
        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=NC_TIMEOUT_S)
        async with sesja.get(plik_url, auth=self._nc_auth(), timeout=timeout) as resp:
            if resp.status == 404:
                return 404, "", "", 0
            if resp.status in (502, 503, 504):
                return 503, "", "", 0
            if resp.status < 200 or resp.status >= 300:
                return 502, "", "", 0

            cl_raw = resp.headers.get("Content-Length")
            if cl_raw is not None:
                try:
                    if int(cl_raw) > limit_bajtow:
                        return 413, "", "", int(cl_raw)
                except ValueError:
                    pass

            buf = bytearray()
            async for chunk in resp.content.iter_chunked(16 * 1024):
                buf.extend(chunk)
                if len(buf) > limit_bajtow:
                    return 413, "", "", len(buf)

            etag = _oczysc_etag(resp.headers.get("ETag"))
            try:
                tresc = buf.decode("utf-8-sig")
            except UnicodeDecodeError:
                tresc = buf.decode("utf-8", errors="replace")
            return 200, tresc, etag, len(buf)

    async def _propfind_katalogu(self, katalog: str) -> tuple[int, bytes]:
        katalog_url = f"{self._nc_url_sciezki(katalog)}/"
        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=NC_TIMEOUT_S)
        headers = {
            "Depth": "1",
            "Content-Type": "application/xml; charset=utf-8",
        }
        async with sesja.request(
            "PROPFIND",
            katalog_url,
            data=_PROPFIND_BODY.encode("utf-8"),
            headers=headers,
            auth=self._nc_auth(),
            timeout=timeout,
        ) as resp:
            if resp.status == 404:
                return 404, b""
            if resp.status in (502, 503, 504):
                return 503, b""
            if resp.status not in (200, 207):
                return 502, b""

            buf = bytearray()
            async for chunk in resp.content.iter_chunked(32 * 1024):
                buf.extend(chunk)
                if len(buf) > LIMIT_PROPFIND_XML_BAJTOW:
                    raise ValueError("Odpowiedź PROPFIND przekracza limit rozmiaru.")
        return 200, bytes(buf)

    async def _przejdz_folder(self, folder: str) -> tuple[int, list[PozycjaNotatki]]:
        """Przechodzi folder wszerz, PROPFIND Depth: 1 na katalog, z limitem głębokości i liczby plików."""
        wynik: list[PozycjaNotatki] = []
        kolejka: list[tuple[str, int]] = [(folder, 0)]
        odwiedzone = 0
        while kolejka:
            katalog, glebokosc = kolejka.pop(0)
            odwiedzone += 1
            if odwiedzone > MAX_KATALOGOW_NOTATEK:
                log.warning("Przekroczono limit katalogów notatek; lista może być niepełna.")
                break
            st, xml_bajty = await self._propfind_katalogu(katalog)
            if st == 404:
                # Brak katalogu to po prostu pusty folder (także podkatalog usunięty w międzyczasie).
                continue
            if st != 200:
                return st, []
            pliki, podkatalogi = parsuj_propfind_katalogu(
                xml_bajty, self.cfg.nc_user.strip(), katalog, self._foldery
            )
            wynik.extend(pliki)
            if len(wynik) > MAX_PLIKOW_NOTATEK:
                log.warning("Przekroczono limit plików notatek; lista może być niepełna.")
                break
            if glebokosc < MAX_GLEBOKOSC_NOTATEK:
                kolejka.extend((podkatalog, glebokosc + 1) for podkatalog in podkatalogi)
        return 200, wynik

    async def _listuj_notatki_nc(self, foldery: tuple[str, ...]) -> tuple[int, list[PozycjaNotatki]]:
        wyniki: dict[str, PozycjaNotatki] = {}
        for folder in foldery:
            st, pozycje = await self._przejdz_folder(folder)
            if st != 200:
                return st, []
            for p in pozycje:
                wyniki.setdefault(p.nazwa, p)
        lista = sorted(wyniki.values(), key=lambda p: (p.ts, p.nazwa), reverse=True)
        return 200, lista

    async def _notatki_lista(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        if not self._ma_nc():
            return self._nc_niedostepny_resp("Nextcloud nie jest skonfigurowany.")

        q = (request.query.get("q") or "").strip()
        folder_q = (request.query.get("folder") or "").strip()
        if folder_q and folder_q not in self._foldery:
            return web.json_response(
                {"ok": False, "blad": "Nieznany folder notatek."},
                status=400,
                headers=_JSON_HEADERS,
            )
        foldery = (folder_q,) if folder_q else self._foldery
        try:
            status, pozycje = await self._listuj_notatki_nc(foldery)
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd PROPFIND Nextcloud: %s", exc)
            return self._nc_niedostepny_resp()
        except (ET.ParseError, ValueError) as exc:
            log.warning("Błąd parsowania XML PROPFIND: %s", exc)
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowa odpowiedź WebDAV z Nextclouda."},
                status=502,
                headers=_JSON_HEADERS,
            )

        if status == 503:
            return self._nc_niedostepny_resp()
        if status != 200:
            return web.json_response(
                {"ok": False, "blad": "Nextcloud zwrócił błąd przy pobieraniu listy notatek."},
                status=502,
                headers=_JSON_HEADERS,
            )

        # Usuń z cache nieistniejące już pliki (tylko przy pełnej liście, nie przy filtrze folderu).
        if foldery == self._foldery:
            aktualne_nazwy = {p.nazwa for p in pozycje}
            for nieaktualna in [k for k in self._cache_notatek if k not in aktualne_nazwy]:
                self._cache_notatek.pop(nieaktualna, None)

        if not q:
            return web.json_response(
                {
                    "ok": True,
                    "q": "",
                    "foldery": list(self._foldery),
                    "notatki": [
                        {
                            "nazwa": p.nazwa,
                            "folder": p.folder,
                            "tylko_odczyt": p.tylko_odczyt,
                            "rozmiar": p.rozmiar,
                            "zmodyfikowano": p.zmodyfikowano,
                            "etag": p.etag,
                            "za_duza": p.za_duza,
                        }
                        for p in pozycje
                    ],
                },
                headers=_JSON_HEADERS,
            )

        szukane = q.casefold()
        sem = asyncio.Semaphore(MAX_ROWNOLEGLOSC_NC)

        async def _sprawdz_pozycje(p: PozycjaNotatki) -> dict[str, Any] | None:
            w_nazwie = szukane in p.nazwa.rsplit("/", 1)[-1].casefold()
            if w_nazwie:
                return {
                    "nazwa": p.nazwa,
                    "folder": p.folder,
                    "tylko_odczyt": p.tylko_odczyt,
                    "rozmiar": p.rozmiar,
                    "zmodyfikowano": p.zmodyfikowano,
                    "etag": p.etag,
                    "za_duza": p.za_duza,
                    "fragment": "",
                }
            if p.za_duza:
                return None

            tresc = self._cache_pobierz(p.nazwa, p.etag)
            if tresc is None:
                async with sem:
                    st, pobrana, etag_resp, _ = await self._pobierz_tresc_nc(p.nazwa)
                if st == 503:
                    raise aiohttp.ClientError("Nextcloud zwrócił 503")
                if st != 200:
                    return None
                tresc = pobrana
                etag_do_cache = etag_resp or p.etag
                self._cache_zapisz(p.nazwa, etag_do_cache, tresc)

            if szukane in tresc.casefold():
                return {
                    "nazwa": p.nazwa,
                    "folder": p.folder,
                    "tylko_odczyt": p.tylko_odczyt,
                    "rozmiar": p.rozmiar,
                    "zmodyfikowano": p.zmodyfikowano,
                    "etag": p.etag,
                    "za_duza": p.za_duza,
                    "fragment": _utworz_fragment(tresc, szukane),
                }
            return None

        try:
            rezultaty = await asyncio.gather(*(_sprawdz_pozycje(p) for p in pozycje))
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd pobierania treści notatek przy wyszukiwaniu: %s", exc)
            return self._nc_niedostepny_resp()

        pasujace = [r for r in rezultaty if r is not None]
        return web.json_response(
            {"ok": True, "q": q, "foldery": list(self._foldery), "notatki": pasujace},
            headers=_JSON_HEADERS,
        )

    async def _notatki_pobierz(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)

        nazwa = request.match_info.get("nazwa", "")
        folder = folder_notatki_dla_id(nazwa, self._foldery)
        if folder is None:
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowa nazwa pliku notatki."},
                status=400,
                headers=_JSON_HEADERS,
            )

        if not self._ma_nc():
            return self._nc_niedostepny_resp("Nextcloud nie jest skonfigurowany.")

        try:
            st, tresc, etag, rozmiar = await self._pobierz_tresc_nc(nazwa)
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd pobierania notatki %s: %s", nazwa, exc)
            return self._nc_niedostepny_resp()

        if st == 404:
            return web.json_response(
                {"ok": False, "blad": "Notatka nie istnieje."},
                status=404,
                headers=_JSON_HEADERS,
            )
        if st == 413:
            return web.json_response(
                {"ok": False, "blad": "Notatka przekracza limit 200 kB i nie może zostać wyświetlona."},
                status=413,
                headers=_JSON_HEADERS,
            )
        if st == 503:
            return self._nc_niedostepny_resp()
        if st != 200:
            return web.json_response(
                {"ok": False, "blad": "Nextcloud zwrócił błąd przy pobieraniu notatki."},
                status=502,
                headers=_JSON_HEADERS,
            )

        self._cache_zapisz(nazwa, etag, tresc)
        return web.json_response(
            {
                "ok": True,
                "nazwa": nazwa,
                "folder": folder,
                "tylko_odczyt": not czy_zapisywalna(nazwa),
                "tresc": tresc,
                "etag": etag,
                "rozmiar": rozmiar,
            },
            headers=_JSON_HEADERS,
        )

    async def _notatki_nowa(self, request: web.Request) -> web.Response:
        blad_auth = self._sprawdz_zapis(request)
        if blad_auth is not None:
            return blad_auth

        try:
            dane = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "blad": "Oczekiwano poprawnego JSON-a."},
                status=400,
                headers=_JSON_HEADERS,
            )

        if not isinstance(dane, dict):
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowy format żądania."},
                status=400,
                headers=_JSON_HEADERS,
            )

        tytul_raw = dane.get("tytul", "")
        tresc_raw = dane.get("tresc", "")
        if not isinstance(tytul_raw, str) or not isinstance(tresc_raw, str):
            return web.json_response(
                {"ok": False, "blad": "Pola 'tytul' i 'tresc' muszą być tekstem."},
                status=400,
                headers=_JSON_HEADERS,
            )

        tytul = _ZNAKI_KONTROLNE_RE.sub(" ", tytul_raw).strip()
        if not tytul and not tresc_raw.strip():
            return web.json_response(
                {"ok": False, "blad": "Podaj tytuł lub treść notatki."},
                status=400,
                headers=_JSON_HEADERS,
            )

        if not tytul:
            pierwsza = next((lin.strip() for lin in tresc_raw.splitlines() if lin.strip()), "notatka")
            tytul = pierwsza[:80]

        if not tresc_raw.strip():
            zawartosc = f"# {tytul}\n"
        elif tresc_raw.strip() == tytul:
            zawartosc = f"{tresc_raw.strip()}\n"
        else:
            tresc_kon = tresc_raw if tresc_raw.endswith("\n") else f"{tresc_raw}\n"
            zawartosc = f"# {tytul}\n\n{tresc_kon}"

        bajty = zawartosc.encode("utf-8")
        if len(bajty) > LIMIT_NOTATKI_BAJTOW:
            return web.json_response(
                {"ok": False, "blad": "Treść notatki przekracza limit 200 kB."},
                status=413,
                headers=_JSON_HEADERS,
            )

        if not self._ma_nc():
            return self._nc_niedostepny_resp("Nextcloud nie jest skonfigurowany.")

        katalog_url = self._nc_katalog_url()
        auth = self._nc_auth()
        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=NC_TIMEOUT_S)

        try:
            async with sesja.request("MKCOL", katalog_url, auth=auth, timeout=timeout) as resp:
                if resp.status in (502, 503, 504):
                    return self._nc_niedostepny_resp()
                if resp.status not in (200, 201, 204, 405):
                    return web.json_response(
                        {"ok": False, "blad": f"Nie udało się przygotować katalogu Skrzynka (HTTP {resp.status})."},
                        status=502,
                        headers=_JSON_HEADERS,
                    )

            chwila = self._teraz_fn()
            baza = f"{chwila:%Y-%m-%d %H%M%S} {bezpieczny_tytul(tytul)}"

            for numer in range(1, MAX_PROB_NAZWY + 1):
                kandydat = f"{baza}.md" if numer == 1 else f"{baza} ({numer}).md"
                plik_url = f"{katalog_url}/{quote(kandydat, safe='')}"
                async with sesja.put(
                    plik_url,
                    data=bajty,
                    headers={
                        "Content-Type": "text/markdown; charset=utf-8",
                        "If-None-Match": "*",
                    },
                    auth=auth,
                    timeout=timeout,
                ) as resp:
                    if resp.status == 412:
                        continue
                    if resp.status in (502, 503, 504):
                        return self._nc_niedostepny_resp()
                    if resp.status not in (200, 201, 204):
                        return web.json_response(
                            {"ok": False, "blad": f"Nextcloud odrzucił zapis notatki (HTTP {resp.status})."},
                            status=502,
                            headers=_JSON_HEADERS,
                        )
                    etag = _oczysc_etag(resp.headers.get("ETag"))
                    self._cache_zapisz(f"{FOLDER_ZAPISU}/{kandydat}", etag, zawartosc)
                    await self.nauka._indeksuj_cicho()  # nowa notatka ma być znana od razu
                    return web.json_response(
                        {
                            "ok": True,
                            "nazwa": f"{FOLDER_ZAPISU}/{kandydat}",
                            "tresc": zawartosc,
                            "etag": etag,
                        },
                        status=201,
                        headers=_JSON_HEADERS,
                    )

            return web.json_response(
                {"ok": False, "blad": "Notatka o tej nazwie już istnieje — nie nadpisano pliku."},
                status=409,
                headers=_JSON_HEADERS,
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd zapisu nowej notatki w Nextcloudzie: %s", exc)
            return self._nc_niedostepny_resp()

    async def _notatki_zapisz(self, request: web.Request) -> web.Response:
        blad_auth = self._sprawdz_zapis(request)
        if blad_auth is not None:
            return blad_auth

        nazwa = request.match_info.get("nazwa", "")
        if folder_notatki_dla_id(nazwa, self._foldery) is None:
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowa nazwa pliku notatki."},
                status=400,
                headers=_JSON_HEADERS,
            )
        if not czy_zapisywalna(nazwa):
            return web.json_response(
                {"ok": False, "blad": "Ta notatka jest tylko do odczytu."},
                status=403,
                headers=_JSON_HEADERS,
            )

        try:
            dane = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "blad": "Oczekiwano poprawnego JSON-a."},
                status=400,
                headers=_JSON_HEADERS,
            )

        if not isinstance(dane, dict):
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowy format żądania."},
                status=400,
                headers=_JSON_HEADERS,
            )

        tresc = dane.get("tresc")
        etag_raw = dane.get("etag")
        if not isinstance(tresc, str):
            return web.json_response(
                {"ok": False, "blad": "Brak pola tekstowego 'tresc'."},
                status=400,
                headers=_JSON_HEADERS,
            )
        etag = _oczysc_etag(etag_raw if isinstance(etag_raw, str) else "")
        if not etag:
            return web.json_response(
                {"ok": False, "blad": "Brak wymaganego pola 'etag'."},
                status=400,
                headers=_JSON_HEADERS,
            )

        bajty = tresc.encode("utf-8")
        if len(bajty) > LIMIT_NOTATKI_BAJTOW:
            return web.json_response(
                {"ok": False, "blad": "Treść notatki przekracza limit 200 kB."},
                status=413,
                headers=_JSON_HEADERS,
            )

        if not self._ma_nc():
            return self._nc_niedostepny_resp("Nextcloud nie jest skonfigurowany.")

        plik_url = self._nc_url_sciezki(nazwa)
        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=NC_TIMEOUT_S)

        try:
            async with sesja.put(
                plik_url,
                data=bajty,
                headers={
                    "Content-Type": "text/markdown; charset=utf-8",
                    "If-Match": f'"{etag}"',
                },
                auth=self._nc_auth(),
                timeout=timeout,
            ) as resp:
                if resp.status == 412:
                    return web.json_response(
                        {
                            "ok": False,
                            "blad": (
                                "Konflikt zapisu: notatka została zmieniona w międzyczasie. "
                                "Twój tekst nie został utracony — skopiuj go lub pobierz najnowszą wersję."
                            ),
                            "konflikt": True,
                        },
                        status=409,
                        headers=_JSON_HEADERS,
                    )
                if resp.status == 404:
                    return web.json_response(
                        {"ok": False, "blad": "Notatka nie istnieje."},
                        status=404,
                        headers=_JSON_HEADERS,
                    )
                if resp.status in (502, 503, 504):
                    return self._nc_niedostepny_resp()
                if resp.status not in (200, 201, 204):
                    return web.json_response(
                        {"ok": False, "blad": f"Nextcloud odrzucił zapis notatki (HTTP {resp.status})."},
                        status=502,
                        headers=_JSON_HEADERS,
                    )

                nowy_etag = _oczysc_etag(resp.headers.get("ETag"))
                self._cache_zapisz(nazwa, nowy_etag, tresc)
                return web.json_response(
                    {
                        "ok": True,
                        "nazwa": nazwa,
                        "etag": nowy_etag,
                    },
                    headers=_JSON_HEADERS,
                )
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd zapisu notatki %s w Nextcloudzie: %s", nazwa, exc)
            return self._nc_niedostepny_resp()
