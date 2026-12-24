"""Łowca okazji: szukania ogłoszeń na OLX i promocji z Pepper (RSS), trasy /okazje w serwerze Skrzynki."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import math
import random
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp import web

from .ekrany import _parsuj_xml_bezpiecznie

log = logging.getLogger(__name__)

ZRODLA = ("olx", "pepper")
MAX_SZUKAN = 30
FRAZA_MIN = 2
FRAZA_MAX = 80
WYKLUCZ_MAX = 200
TRAFIENIA_NA_STRONIE = 100
HORYZONT_S = 60 * 86400  # trafienia nieobecne w źródle tyle czasu są kasowane
POWIADOMIENIE_MAX = 5
PRZEBIEG_MIN_S = 13 * 60
PRZEBIEG_MAX_S = 17 * 60
RECZNY_ODSTEP_S = 60.0
ODSTEP_SERWIS_S = 3.0
WSTRZYMANIE_S = 2 * 3600.0
TIMEOUT_S = 20.0
LIMIT_ODPOWIEDZI = 5 * 1024 * 1024
UA = "jarvis-okazje/1.0 (prywatny uzytek)"

OLX_BAZA = "https://www.olx.pl"
OLX_URL = f"{OLX_BAZA}/api/v1/offers/"
PEPPER_URL = "https://www.pepper.pl/rss/wszystkie"
DOMENY_OLX = ("olx.pl", "otomoto.pl", "otodom.pl")
DOMENY_PEPPER = ("pepper.pl",)
NS_PEPPER = "{http://www.pepper.com/rss}"

_ZNAKI_KONTROLNE_RE = re.compile(r"[\x00-\x1f\x7f]+")
_CENA_RE = re.compile(r"\d+(?:\.\d+)?")
_POLA_KRYTERIOW = ("fraza", "zrodlo", "cena_min", "cena_max", "wyklucz")
_HTML_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_JSON_HEADERS = {"Cache-Control": "no-store"}
_STRONA_PATH = Path(__file__).with_name("okazje.html")

_SCHEMAT = """
CREATE TABLE IF NOT EXISTS szukania (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fraza TEXT NOT NULL,
    zrodlo TEXT NOT NULL,
    cena_min REAL,
    cena_max REAL,
    wyklucz TEXT NOT NULL DEFAULT '',
    aktywne INTEGER NOT NULL DEFAULT 1,
    ostatnie_sprawdzenie REAL,
    blad TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS trafienia (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    szukanie_id INTEGER NOT NULL,
    id_zewnetrzne TEXT NOT NULL,
    tytul TEXT NOT NULL,
    cena REAL,
    url TEXT NOT NULL,
    miejsce TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '',
    znalezione REAL NOT NULL,
    ostatnio_widziane REAL NOT NULL,
    nowe INTEGER NOT NULL DEFAULT 0,
    UNIQUE (szukanie_id, id_zewnetrzne)
);
"""


class _Bledne(Exception):
    """Błąd walidacji wejścia – komunikat trafia do odpowiedzi 400."""


class _Wstrzymany(Exception):
    """Serwis wstrzymany po 403/429 albo w trakcie wstrzymania."""


class _BladSerwisu(Exception):
    """Serwis zwrócił nieoczekiwaną odpowiedź albo za duży wynik."""


def _blad(komunikat: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "blad": komunikat}, status=status, headers=_JSON_HEADERS)


def _czysty_tekst(wartosc: Any, limit: int) -> str:
    if not isinstance(wartosc, str):
        wartosc = "" if wartosc is None else str(wartosc)
    return _ZNAKI_KONTROLNE_RE.sub("", wartosc).strip()[:limit]


def _adres_dozwolony(url: str, domeny: tuple[str, ...]) -> bool:
    """Przyjmuje wyłącznie https z hostem równym domenie albo jej subdomeną."""
    if not url or _ZNAKI_KONTROLNE_RE.search(url):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    try:
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return any(host == d or host.endswith("." + d) for d in domeny)


def _cena_z_tekstu(tekst: str) -> float | None:
    """Wyciąga cenę z tekstu w rodzaju „1 299,99zł”."""
    czysty = re.sub(r"[\s\xa0]", "", tekst or "").replace("zł", "").replace("PLN", "")
    if "," in czysty and "." in czysty:
        czysty = czysty.replace(".", "")
    czysty = czysty.replace(",", ".")
    m = _CENA_RE.search(czysty)
    if m is None:
        return None
    wartosc = float(m.group(0))
    return wartosc if math.isfinite(wartosc) else None


def _cena_olx(parametry: Any) -> float | None:
    if not isinstance(parametry, list):
        return None
    for p in parametry:
        if not isinstance(p, dict) or p.get("key") != "price":
            continue
        wartosc = p.get("value")
        if not isinstance(wartosc, dict):
            return None
        waluta = wartosc.get("currency")
        if waluta not in (None, "PLN"):
            return None
        surowa = wartosc.get("value")
        if isinstance(surowa, bool):
            return None
        if isinstance(surowa, (int, float)):
            return float(surowa) if math.isfinite(float(surowa)) else None
        if isinstance(surowa, str):
            return _cena_z_tekstu(surowa)
        return None
    return None


def _parsuj_olx(dane: Any) -> list[dict[str, Any]]:
    if not isinstance(dane, dict) or not isinstance(dane.get("data"), list):
        raise _BladSerwisu("Nieoczekiwana odpowiedź OLX.")
    wynik: list[dict[str, Any]] = []
    for oferta in dane["data"]:
        if not isinstance(oferta, dict):
            continue
        url_raw = oferta.get("url")
        id_raw = oferta.get("id")
        tytul = _czysty_tekst(oferta.get("title"), 200)
        if not isinstance(url_raw, str) or not url_raw or id_raw is None or not tytul:
            continue
        url = urljoin(OLX_BAZA + "/", url_raw)
        if not _adres_dozwolony(url, DOMENY_OLX):
            continue
        lokalizacja = oferta.get("location")
        miasto = lokalizacja.get("city") if isinstance(lokalizacja, dict) else None
        nazwa_miasta = miasto.get("name") if isinstance(miasto, dict) else None
        wynik.append(
            {
                "id_zewnetrzne": _czysty_tekst(id_raw, 300),
                "tytul": tytul,
                "cena": _cena_olx(oferta.get("params")),
                "url": url[:500],
                "miejsce": _czysty_tekst(nazwa_miasta, 100),
                "data": _czysty_tekst(oferta.get("created_time"), 40),
            }
        )
    return wynik


def _parsuj_pepper(xml_bajty: bytes) -> list[dict[str, Any]]:
    korzen = _parsuj_xml_bezpiecznie(xml_bajty)
    wynik: list[dict[str, Any]] = []
    for item in korzen.iter("item"):
        tytul = _czysty_tekst(item.findtext("title"), 200)
        link = _czysty_tekst(item.findtext("link"), 500)
        guid = _czysty_tekst(item.findtext("guid"), 300) or link
        if not tytul or not guid or not _adres_dozwolony(link, DOMENY_PEPPER):
            continue
        merchant = item.find(NS_PEPPER + "merchant")
        cena = _cena_z_tekstu(merchant.get("price", "")) if merchant is not None else None
        wynik.append(
            {
                "id_zewnetrzne": guid,
                "tytul": tytul,
                "cena": cena,
                "url": link,
                "miejsce": "",
                "data": _czysty_tekst(item.findtext("pubDate"), 40),
            }
        )
    return wynik


def _normalizuj_wyklucz(tekst: str) -> str:
    slowa = [s.strip().lower() for s in tekst.split(",")]
    return ", ".join(s for s in slowa if s)


def _lista_wyklucz(szukanie: dict[str, Any]) -> list[str]:
    return [w.strip() for w in szukanie["wyklucz"].split(",") if w.strip()]


def _pasuje(szukanie: dict[str, Any], trafienie: dict[str, Any]) -> bool:
    tytul = trafienie["tytul"].lower()
    if szukanie["zrodlo"] == "pepper" and not all(s in tytul for s in szukanie["fraza"].lower().split()):
        return False
    cena = trafienie["cena"]
    if cena is not None:
        if szukanie["cena_min"] is not None and cena < szukanie["cena_min"]:
            return False
        if szukanie["cena_max"] is not None and cena > szukanie["cena_max"]:
            return False
    return not any(w in tytul for w in _lista_wyklucz(szukanie))


def _cena_wejscie(wartosc: Any, nazwa: str) -> float | None:
    if wartosc is None:
        return None
    if isinstance(wartosc, bool) or not isinstance(wartosc, (int, float)):
        raise _Bledne(f"{nazwa} musi być liczbą albo pusta.")
    liczba = float(wartosc)
    if not math.isfinite(liczba) or liczba < 0:
        raise _Bledne(f"{nazwa} musi być liczbą >= 0.")
    return liczba


def _waliduj(dane: Any) -> dict[str, Any]:
    """Zwraca tylko te pola, które przyszły w danych, już oczyszczone."""
    if not isinstance(dane, dict):
        raise _Bledne("Oczekiwano obiektu JSON.")
    wynik: dict[str, Any] = {}
    if "fraza" in dane:
        fraza = _ZNAKI_KONTROLNE_RE.sub("", dane["fraza"]) if isinstance(dane["fraza"], str) else ""
        fraza = fraza.strip()
        if not FRAZA_MIN <= len(fraza) <= FRAZA_MAX:
            raise _Bledne(f"Fraza musi mieć od {FRAZA_MIN} do {FRAZA_MAX} znaków.")
        wynik["fraza"] = fraza
    if "zrodlo" in dane:
        if not isinstance(dane["zrodlo"], str) or dane["zrodlo"] not in ZRODLA:
            raise _Bledne("Nieznane źródło (olx albo pepper).")
        wynik["zrodlo"] = dane["zrodlo"]
    for klucz in ("cena_min", "cena_max"):
        if klucz in dane:
            wynik[klucz] = _cena_wejscie(dane[klucz], klucz)
    if "wyklucz" in dane:
        surowy = dane["wyklucz"]
        if not isinstance(surowy, str) or len(surowy) > WYKLUCZ_MAX:
            raise _Bledne(f"Wykluczenia: tekst do {WYKLUCZ_MAX} znaków.")
        wynik["wyklucz"] = _normalizuj_wyklucz(surowy)
    if "aktywne" in dane:
        if not isinstance(dane["aktywne"], bool):
            raise _Bledne("Pole aktywne musi być true albo false.")
        wynik["aktywne"] = dane["aktywne"]
    return wynik


def _sprawdz_zakres(cena_min: float | None, cena_max: float | None) -> None:
    if cena_min is not None and cena_max is not None and cena_min > cena_max:
        raise _Bledne("Cena minimalna nie może być większa od maksymalnej.")


def _szukanie_z_wiersza(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "fraza": row["fraza"],
        "zrodlo": row["zrodlo"],
        "cena_min": row["cena_min"],
        "cena_max": row["cena_max"],
        "wyklucz": row["wyklucz"],
        "aktywne": bool(row["aktywne"]),
        "ostatnie_sprawdzenie": row["ostatnie_sprawdzenie"],
        "blad": row["blad"],
    }


def _tekst_powiadomienia(szukanie: dict[str, Any], nowe: list[dict[str, Any]]) -> str:
    zrodlo = "OLX" if szukanie["zrodlo"] == "olx" else "Pepper"
    linie = [f"Okazje: „{szukanie['fraza']}” ({zrodlo}), nowe: {len(nowe)}"]
    for t in nowe[:POWIADOMIENIE_MAX]:
        cena = f"{t['cena']:.2f}".replace(".", ",") + " zł" if t["cena"] is not None else "cena nieznana"
        miejsce = f", {t['miejsce']}" if t["miejsce"] else ""
        linie.append(f"• {t['tytul']} – {cena}{miejsce}\n<{t['url']}>")
    if len(nowe) > POWIADOMIENIE_MAX:
        linie.append(f"i jeszcze {len(nowe) - POWIADOMIENIE_MAX}")
    return "\n".join(linie)


class Okazje:
    """Szukania okazji i przebiegi wyszukiwania; rejestrowane w aplikacji aiohttp SerwerHTTP."""

    def __init__(
        self,
        cfg: Any,
        autoryzacja_ok: Callable[[web.Request], bool],
        pobierz_sesje: Callable[[], aiohttp.ClientSession],
        *,
        powiadom: Callable[[str], Awaitable[Any] | Any] | None = None,
        teraz_fn: Callable[[], float] | None = None,
        odstep_s: float = ODSTEP_SERWIS_S,
    ) -> None:
        self.cfg = cfg
        self._autoryzacja_ok = autoryzacja_ok
        self._pobierz_sesje = pobierz_sesje
        self._powiadom = powiadom
        self._teraz_fn = teraz_fn or time.time
        self._odstep_s = odstep_s
        self._wstrzymane_do: dict[str, float] = {}
        self._ostatnio_zapytano: dict[str, float] = {}
        self._ostatni_reczny: float | None = None
        self._blokada: asyncio.Lock = asyncio.Lock()
        self._zadania: set[asyncio.Task[Any]] = set()
        self._petla: asyncio.Task[Any] | None = None

    # ── Baza danych ────────────────────────────────────────────────────────

    @property
    def _sciezka_db(self) -> Path:
        return Path(self.cfg.pliki_dir).parent / "okazje.db"

    def _polacz(self) -> sqlite3.Connection:
        # Bez połączenia trzymanego na stałe: nie blokuje plików przy sprzątaniu w testach.
        self._sciezka_db.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self._sciezka_db, timeout=30)
        db.row_factory = sqlite3.Row
        db.executescript(_SCHEMAT)
        return db

    def _aktywne_szukania(self) -> list[dict[str, Any]]:
        with contextlib.closing(self._polacz()) as db:
            wiersze = db.execute("SELECT * FROM szukania WHERE aktywne=1 ORDER BY id").fetchall()
        return [_szukanie_z_wiersza(w) for w in wiersze]

    def _odczytaj_stan(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        with contextlib.closing(self._polacz()) as db:
            szukania = [
                _szukanie_z_wiersza(w) for w in db.execute("SELECT * FROM szukania ORDER BY id").fetchall()
            ]
            wiersze = db.execute(
                """
                SELECT t.id, t.szukanie_id, t.tytul, t.cena, t.url, t.miejsce, t.data,
                       t.znalezione, t.nowe, s.zrodlo, s.fraza AS szukanie_fraza
                FROM trafienia t JOIN szukania s ON s.id = t.szukanie_id
                ORDER BY t.znalezione DESC, t.id DESC LIMIT ?
                """,
                (TRAFIENIA_NA_STRONIE,),
            ).fetchall()
        trafienia = [
            {
                "id": w["id"],
                "szukanie_id": w["szukanie_id"],
                "szukanie_fraza": w["szukanie_fraza"],
                "zrodlo": w["zrodlo"],
                "tytul": w["tytul"],
                "cena": w["cena"],
                "url": w["url"],
                "miejsce": w["miejsce"],
                "data": w["data"],
                "znalezione": w["znalezione"],
                "nowe": bool(w["nowe"]),
            }
            for w in wiersze
        ]
        return szukania, trafienia

    def _zapisz_wyniki(
        self, szukanie_id: int, trafienia: list[dict[str, Any]], pierwszy: bool
    ) -> list[dict[str, Any]]:
        """Zapisuje znalezione trafienia; zwraca nowe (puste przy pierwszym przebiegu)."""
        teraz = self._teraz_fn()
        nowe: list[dict[str, Any]] = []
        with contextlib.closing(self._polacz()) as db, db:
            db.execute("UPDATE trafienia SET nowe=0 WHERE szukanie_id=?", (szukanie_id,))
            for t in trafienia:
                kur = db.execute(
                    """
                    INSERT OR IGNORE INTO trafienia
                        (szukanie_id, id_zewnetrzne, tytul, cena, url, miejsce, data,
                         znalezione, ostatnio_widziane, nowe)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        szukanie_id,
                        t["id_zewnetrzne"],
                        t["tytul"],
                        t["cena"],
                        t["url"],
                        t["miejsce"],
                        t["data"],
                        teraz,
                        teraz,
                        0 if pierwszy else 1,
                    ),
                )
                if kur.rowcount == 1:
                    if not pierwszy:
                        nowe.append(t)
                else:
                    db.execute(
                        "UPDATE trafienia SET ostatnio_widziane=? WHERE szukanie_id=? AND id_zewnetrzne=?",
                        (teraz, szukanie_id, t["id_zewnetrzne"]),
                    )
            db.execute("DELETE FROM trafienia WHERE ostatnio_widziane < ?", (teraz - HORYZONT_S,))
            db.execute(
                "UPDATE szukania SET ostatnie_sprawdzenie=?, blad='' WHERE id=?",
                (teraz, szukanie_id),
            )
        return nowe

    def _zapisz_blad(self, szukanie_id: int, komunikat: str) -> None:
        with contextlib.closing(self._polacz()) as db, db:
            db.execute("UPDATE szukania SET blad=? WHERE id=?", (komunikat[:300], szukanie_id))

    # ── Sieć (jedyny punkt ruchu; testy go podmieniają) ────────────────────

    async def _pobierz(self, serwis: str, url: str, params: dict[str, str] | None = None) -> bytes:
        nazwa = "OLX" if serwis == "olx" else "Pepper"
        if self._wstrzymane_do.get(serwis, 0.0) > time.monotonic():
            raise _Wstrzymany(f"Serwis {nazwa} wstrzymany po błędzie – ponowię próbę później.")

        ostatnio = self._ostatnio_zapytano.get(serwis)
        if ostatnio is not None:
            brak = ostatnio + self._odstep_s - time.monotonic()
            if brak > 0:
                await asyncio.sleep(brak)
        self._ostatnio_zapytano[serwis] = time.monotonic()

        timeout = aiohttp.ClientTimeout(total=TIMEOUT_S)
        async with self._pobierz_sesje().get(
            url, params=params, headers={"User-Agent": UA}, timeout=timeout
        ) as resp:
            if resp.status in (403, 429):
                self._wstrzymane_do[serwis] = time.monotonic() + WSTRZYMANIE_S
                raise _Wstrzymany(f"Serwis {nazwa} odrzucił zapytanie (HTTP {resp.status}) – wstrzymany na 2 h.")
            if resp.status != 200:
                raise _BladSerwisu(f"Serwis {nazwa} odpowiedział HTTP {resp.status}.")
            bufor = bytearray()
            async for kawalek in resp.content.iter_chunked(64 * 1024):
                bufor.extend(kawalek)
                if len(bufor) > LIMIT_ODPOWIEDZI:
                    raise _BladSerwisu(f"Odpowiedź serwisu {nazwa} przekracza 5 MB.")
            return bytes(bufor)

    async def _olx(self, szukanie: dict[str, Any]) -> list[dict[str, Any]]:
        params = {"offset": "0", "limit": "40", "query": szukanie["fraza"], "sort_by": "created_at:desc"}
        if szukanie["cena_min"] is not None:
            params["filter_float_price:from"] = str(szukanie["cena_min"])
        if szukanie["cena_max"] is not None:
            params["filter_float_price:to"] = str(szukanie["cena_max"])
        surowe = await self._pobierz("olx", OLX_URL, params)
        try:
            dane = json.loads(surowe)
        except ValueError as exc:
            raise _BladSerwisu("Nieczytelna odpowiedź OLX.") from exc
        return _parsuj_olx(dane)

    async def _pepper_kanal(self, cache: dict[str, Any]) -> list[dict[str, Any]]:
        """Jedno pobranie RSS Pepper na przebieg; błąd też zapamiętany dla pozostałych szukań."""
        if "pepper" not in cache:
            try:
                cache["pepper"] = _parsuj_pepper(await self._pobierz("pepper", PEPPER_URL))
            except Exception as exc:
                cache["pepper"] = exc
        wynik = cache["pepper"]
        if isinstance(wynik, Exception):
            raise wynik
        return wynik

    # ── Przebieg ───────────────────────────────────────────────────────────

    async def przebieg(self) -> None:
        async with self._blokada:
            cache: dict[str, Any] = {}
            for szukanie in self._aktywne_szukania():
                pierwszy = szukanie["ostatnie_sprawdzenie"] is None
                try:
                    if szukanie["zrodlo"] == "olx":
                        kandydaci = await self._olx(szukanie)
                    else:
                        kandydaci = await self._pepper_kanal(cache)
                    trafienia = [t for t in kandydaci if _pasuje(szukanie, t)]
                    nowe = self._zapisz_wyniki(szukanie["id"], trafienia, pierwszy)
                except Exception as exc:
                    log.warning("Szukanie okazji %s nie powiodło się: %s", szukanie["id"], exc)
                    self._zapisz_blad(szukanie["id"], str(exc) or type(exc).__name__)
                    continue
                if nowe and self._powiadom is not None:
                    await self._powiadom_o(_tekst_powiadomienia(szukanie, nowe))

    async def _powiadom_o(self, tekst: str) -> None:
        assert self._powiadom is not None
        try:
            wynik = self._powiadom(tekst)
            if inspect.isawaitable(wynik):
                await wynik
        except Exception as exc:
            log.warning("Nie udało się wysłać powiadomienia o okazjach: %s", exc)

    async def _petla_przebiegow(self) -> None:
        while True:
            await asyncio.sleep(random.uniform(PRZEBIEG_MIN_S, PRZEBIEG_MAX_S))
            try:
                await self.przebieg()
            except Exception:
                log.exception("Przebieg łowcy okazji zakończył się błędem.")

    def _uruchom_w_tle(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._zadania.add(task)
        task.add_done_callback(self._zadania.discard)

    def uruchom(self) -> None:
        if self._petla is None:
            self._petla = asyncio.create_task(self._petla_przebiegow())

    async def zatrzymaj(self) -> None:
        zadania = list(self._zadania)
        if self._petla is not None:
            zadania.append(self._petla)
            self._petla = None
        for task in zadania:
            task.cancel()
        if zadania:
            await asyncio.gather(*zadania, return_exceptions=True)

    # ── Trasy ──────────────────────────────────────────────────────────────

    def zarejestruj(self, app: web.Application) -> None:
        app.router.add_get("/okazje", self._strona)
        app.router.add_get("/okazje/api", self._stan)
        app.router.add_post("/okazje/api", self._dodaj)
        app.router.add_post("/okazje/api/sprawdz", self._sprawdz_teraz)
        app.router.add_put(r"/okazje/api/{id:\d+}", self._edytuj)
        app.router.add_delete(r"/okazje/api/{id:\d+}", self._usun)

    def _sprawdz_zapis(self, request: web.Request) -> web.Response | None:
        if not self._autoryzacja_ok(request):
            return _blad("Brak uprawnień.", 403)
        if request.headers.get("X-Skrzynka", "").strip() != "1":
            return _blad("Brak wymaganego nagłówka X-Skrzynka.", 403)
        return None

    async def _strona(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return _blad("Brak uprawnień.", 403)
        try:
            html = _STRONA_PATH.read_text(encoding="utf-8")
        except OSError:
            return _blad("Brak pliku strony Okazje.", 500)
        return web.Response(text=html, content_type="text/html", charset="utf-8", headers=_HTML_HEADERS)

    async def _stan(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return _blad("Brak uprawnień.", 403)
        szukania, trafienia = self._odczytaj_stan()
        mon = time.monotonic()
        wstrzymane = {s: round(do - mon) for s, do in self._wstrzymane_do.items() if do > mon}
        return web.json_response(
            {"ok": True, "szukania": szukania, "trafienia": trafienia, "wstrzymane_s": wstrzymane},
            headers=_JSON_HEADERS,
        )

    async def _json_wejscie(self, request: web.Request) -> Any:
        try:
            return await request.json()
        except ValueError as exc:
            raise _Bledne("Nieprawidłowe dane JSON.") from exc

    async def _dodaj(self, request: web.Request) -> web.Response:
        if (blad := self._sprawdz_zapis(request)) is not None:
            return blad
        try:
            pola = _waliduj(await self._json_wejscie(request))
            if "fraza" not in pola or "zrodlo" not in pola:
                raise _Bledne("Podaj frazę i źródło.")
            pola.setdefault("cena_min", None)
            pola.setdefault("cena_max", None)
            pola.setdefault("wyklucz", "")
            pola.setdefault("aktywne", True)
            _sprawdz_zakres(pola["cena_min"], pola["cena_max"])
        except _Bledne as exc:
            return _blad(str(exc))

        with contextlib.closing(self._polacz()) as db, db:
            liczba = db.execute("SELECT COUNT(*) FROM szukania").fetchone()[0]
            if liczba >= MAX_SZUKAN:
                return _blad(f"Można mieć najwyżej {MAX_SZUKAN} szukań.", 409)
            kur = db.execute(
                """
                INSERT INTO szukania (fraza, zrodlo, cena_min, cena_max, wyklucz, aktywne)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    pola["fraza"],
                    pola["zrodlo"],
                    pola["cena_min"],
                    pola["cena_max"],
                    pola["wyklucz"],
                    int(pola["aktywne"]),
                ),
            )
            nowy_id = kur.lastrowid
        return web.json_response({"ok": True, "id": nowy_id}, status=201, headers=_JSON_HEADERS)

    async def _edytuj(self, request: web.Request) -> web.Response:
        if (blad := self._sprawdz_zapis(request)) is not None:
            return blad
        uid = int(request.match_info["id"])
        try:
            pola = _waliduj(await self._json_wejscie(request))
            if not pola:
                raise _Bledne("Brak pól do zmiany.")
        except _Bledne as exc:
            return _blad(str(exc))

        with contextlib.closing(self._polacz()) as db, db:
            row = db.execute("SELECT * FROM szukania WHERE id=?", (uid,)).fetchone()
            if row is None:
                return _blad("Nie ma takiego szukania.", 404)
            stare = _szukanie_z_wiersza(row)
            nowe = {**stare, **pola}
            try:
                _sprawdz_zakres(nowe["cena_min"], nowe["cena_max"])
            except _Bledne as exc:
                return _blad(str(exc))
            zmieniono = any(nowe[k] != stare[k] for k in _POLA_KRYTERIOW) or (
                nowe["aktywne"] and not stare["aktywne"]
            )
            # Po zmianie kryteriów (albo włączeniu) pierwszy przebieg znów jest cichy.
            ostatnie = None if zmieniono else stare["ostatnie_sprawdzenie"]
            blad = "" if zmieniono else stare["blad"]
            db.execute(
                """
                UPDATE szukania SET fraza=?, zrodlo=?, cena_min=?, cena_max=?, wyklucz=?,
                       aktywne=?, ostatnie_sprawdzenie=?, blad=?
                WHERE id=?
                """,
                (
                    nowe["fraza"],
                    nowe["zrodlo"],
                    nowe["cena_min"],
                    nowe["cena_max"],
                    nowe["wyklucz"],
                    int(nowe["aktywne"]),
                    ostatnie,
                    blad,
                    uid,
                ),
            )
        return web.json_response({"ok": True}, headers=_JSON_HEADERS)

    async def _usun(self, request: web.Request) -> web.Response:
        if (blad := self._sprawdz_zapis(request)) is not None:
            return blad
        uid = int(request.match_info["id"])
        with contextlib.closing(self._polacz()) as db, db:
            kur = db.execute("DELETE FROM szukania WHERE id=?", (uid,))
            if kur.rowcount == 0:
                return _blad("Nie ma takiego szukania.", 404)
            db.execute("DELETE FROM trafienia WHERE szukanie_id=?", (uid,))
        return web.json_response({"ok": True}, headers=_JSON_HEADERS)

    async def _sprawdz_teraz(self, request: web.Request) -> web.Response:
        if (blad := self._sprawdz_zapis(request)) is not None:
            return blad
        mon = time.monotonic()
        if self._ostatni_reczny is not None and mon - self._ostatni_reczny < RECZNY_ODSTEP_S:
            return _blad("Przebieg można uruchomić najwyżej co 60 s.", 429)
        self._ostatni_reczny = mon
        self._uruchom_w_tle(self.przebieg())
        return web.json_response({"ok": True}, status=202, headers=_JSON_HEADERS)
