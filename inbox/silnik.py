"""Silnik przetwarzania zgłoszeń: reguły, model, budzenie serwera, ponawianie i cofanie."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp

from . import KATEGORIE_WYBORY, KATEGORIE_WYKONYWANE
from .cele import BladCofania, BladTrwaly, Cele, czy_serial, wyciagnij_haslo_filmu
from .kolejka import Kolejka
from .model import klasyfikuj
from .reguly import czy_plik_do_paperless, rozpoznaj

log = logging.getLogger(__name__)
STREFA = ZoneInfo("Europe/Warsaw")

KOMUNIKAT_POZNIEJ = "Zapisane, tej kategorii jeszcze nie obsługuję"
MAX_PROB = 10


@dataclass
class KonfigSilnika:
    panel_url: str = ""
    ollama_url: str = ""
    ollama_model: str = "qwen3.5:4b"
    nc_url: str = ""
    paperless_url: str = ""
    radarr_url: str = ""
    pamiec_url: str = ""
    timeout_sondy: float = 3.0
    interwal_sondowania: float = 5.0
    limit_budzenia: float = 240.0
    max_prob: int = MAX_PROB


@dataclass
class WynikPrzetwarzania:
    zgloszenie_id: int
    status: str
    kategoria: str | None
    tytul: str
    termin: str | None
    komunikat: str
    cofnij: dict[str, Any] | None = None
    blad: str | None = None
    kandydaci: list[dict[str, Any]] | None = None


def _parsuj_czas_utworzenia(wartosc: str | None, zapasowy: Callable[[], datetime]) -> datetime:
    if wartosc:
        try:
            dt = datetime.fromisoformat(wartosc)
            return dt if dt.tzinfo else dt.replace(tzinfo=STREFA)
        except ValueError:
            pass
    return zapasowy()


def _usun_plik_lokalny(sciezka_str: str | None) -> None:
    if not sciezka_str:
        return
    p = Path(sciezka_str)
    try:
        p.unlink(missing_ok=True)
    except OSError:
        return
    # Sprzątnij pusty podkatalog zgłoszenia wewnątrz data/pliki/<id>.
    rodzic = p.parent
    if rodzic.parent.name == "pliki":
        try:
            rodzic.rmdir()
        except OSError:
            pass


def formatuj_odpowiedz_pamieci(
    odpowiedz: str,
    zrodla: Sequence[dict[str, Any]],
    limit: int = 1899,
) -> str:
    """Formatuje odpowiedź z Pamięci i listę źródeł jako linki Markdown `[nazwa](<link>)` (< 1900 znaków)."""
    tekst = (odpowiedz or "").strip()
    linie_zrodel: list[str] = []
    for zr in zrodla or ():
        if not isinstance(zr, dict):
            continue
        nazwa = str(zr.get("nazwa") or zr.get("sciezka") or "").strip()
        link = str(zr.get("link") or "").strip()
        if not nazwa:
            continue
        bezp_nazwa = nazwa.replace("[", "(").replace("]", ")")
        if link:
            linie_zrodel.append(f"- [{bezp_nazwa}](<{link}>)")
        else:
            linie_zrodel.append(f"- {bezp_nazwa}")

    if not linie_zrodel:
        if len(tekst) <= limit:
            return tekst
        return tekst[: max(1, limit - 1)].rstrip() + "…"

    # Zbuduj blok źródeł (z ograniczeniem, gdyby same linki były bardzo długie).
    naglowek = "\n\nŹródła:\n"
    dozwolone_zrodla = max(0, limit - 100)
    wybrane_linie: list[str] = []
    dl_zrodel = len(naglowek)
    for linia in linie_zrodel:
        dodatek = len(linia) + (1 if wybrane_linie else 0)
        if dl_zrodel + dodatek > dozwolone_zrodla:
            break
        wybrane_linie.append(linia)
        dl_zrodel += dodatek

    if not wybrane_linie:
        if len(tekst) <= limit:
            return tekst
        return tekst[: max(1, limit - 1)].rstrip() + "…"

    blok_zrodel = naglowek + "\n".join(wybrane_linie)
    budzet_odp = limit - len(blok_zrodel)
    if len(tekst) > budzet_odp:
        tekst = tekst[: max(1, budzet_odp - 1)].rstrip() + "…"
    return f"{tekst}{blok_zrodel}"


def _opis_wykonania(kategoria: str, tytul: str, termin: str | None, cofnij: dict[str, Any]) -> str:
    cel = cofnij.get("cel")
    if cel == "todo":
        lista = " (zakupy)" if cofnij.get("lista") == "zakupy" else ""
        ter = f" [{termin}]" if termin else ""
        return f"Dodano zadanie{lista}: {tytul}{ter}"
    if cel == "kalendarz":
        ter = f" [{termin}]" if termin else ""
        podstawa = f"Dodano do kalendarza: {tytul}{ter}"
        if not cofnij.get("dodane", True) and cofnij.get("msg"):
            return f"{podstawa} — {cofnij['msg']}"
        return podstawa
    if cel == "notatka":
        nazwa = cofnij.get("nazwa") or tytul
        return f"Zapisano notatkę: {nazwa}"
    return f"Wykonano ({kategoria}): {tytul}"


def _czy_obraz(plik: dict[str, Any]) -> bool:
    mime = str(plik.get("mime") or "").lower()
    rozsz = Path(str(plik.get("nazwa") or "")).suffix.lower()
    return mime.startswith("image/") or rozsz in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".gif")


class Silnik:
    """Koordynuje przetwarzanie zgłoszeń, budzenie serwera i bezpieczne cofanie."""

    def __init__(
        self,
        kolejka: Kolejka,
        cele: Cele,
        session: aiohttp.ClientSession,
        cfg: KonfigSilnika,
        teraz_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.kolejka = kolejka
        self.cele = cele
        self.session = session
        self.cfg = cfg
        self._teraz_fn = teraz_fn or (lambda: datetime.now(STREFA))
        self._wake_lock = asyncio.Lock()
        self._blokady_id: dict[int, asyncio.Lock] = {}

    def _blokada(self, zgl_id: int) -> asyncio.Lock:
        lock = self._blokady_id.get(zgl_id)
        if lock is None:
            lock = asyncio.Lock()
            self._blokady_id[zgl_id] = lock
        return lock

    async def _sonda_ok(self, url: str) -> bool:
        timeout = aiohttp.ClientTimeout(total=self.cfg.timeout_sondy)
        try:
            async with self.session.get(url, timeout=timeout) as resp:
                return resp.status == 200
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError):
            return False

    def _url_sondy(self, usluga: str) -> str | None:
        if usluga == "ollama":
            url = self.cfg.ollama_url.rstrip("/")
            return f"{url}/api/version" if url else None
        if usluga == "nextcloud":
            url = (self.cfg.nc_url or self.cele.nc_url).rstrip("/")
            return f"{url}/status.php" if url else None
        if usluga == "paperless":
            url = (self.cfg.paperless_url or self.cele.paperless_url).rstrip("/")
            return f"{url}/accounts/login/" if url else None
        if usluga == "radarr":
            url = (self.cfg.radarr_url or self.cele.radarr_url).rstrip("/")
            return f"{url}/ping" if url else None
        if usluga == "pamiec":
            url = (self.cfg.pamiec_url or self.cele.pamiec_url).rstrip("/")
            return f"{url}/zdrowie" if url else None
        return None

    async def _serwer_gotowy(self, uslugi: Sequence[str]) -> bool:
        for usluga in uslugi:
            url = self._url_sondy(usluga)
            if url and not await self._sonda_ok(url):
                return False
        return True

    async def zapewnij_serwer(
        self,
        potrzeba_nc: bool = False,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
        *,
        uslugi: Sequence[str] | None = None,
    ) -> bool:
        """Sprawdza gotowość wskazanych usług; jeśli serwer śpi, budzi go raz (pod blokadą) i czeka.

        Zwraca True, jeśli trzeba było obudzić serwer, False jeśli już działał.
        """
        if uslugi is None:
            docelowe: tuple[str, ...] = ("ollama", "nextcloud") if potrzeba_nc else ("ollama",)
        else:
            docelowe = tuple(dict.fromkeys(uslugi))

        if await self._serwer_gotowy(docelowe):
            return False

        # Jeśli inne żądanie już budzi serwer, od razu poinformuj użytkownika zanim poczekamy na lock.
        powiadomiono = False
        if self._wake_lock.locked() and na_budzenie is not None:
            await na_budzenie()
            powiadomiono = True

        async with self._wake_lock:
            if await self._serwer_gotowy(docelowe):
                return powiadomiono

            if na_budzenie is not None and not powiadomiono:
                await na_budzenie()
                powiadomiono = True

            wake_url = f"{self.cfg.panel_url.rstrip('/')}/api/serwer/wake"
            timeout = aiohttp.ClientTimeout(total=15)
            async with self.session.post(wake_url, json={}, timeout=timeout) as resp:
                resp.raise_for_status()

            loop = asyncio.get_running_loop()
            koniec = loop.time() + self.cfg.limit_budzenia
            while True:
                if await self._serwer_gotowy(docelowe):
                    return True
                zostalo = koniec - loop.time()
                if zostalo <= 0:
                    raise TimeoutError("Serwer nie odpowiedział w wyznaczonym czasie budzenia.")
                await asyncio.sleep(min(self.cfg.interwal_sondowania, zostalo))

    async def _wykonaj_cel(
        self,
        kategoria: str,
        tytul: str,
        termin: str | None,
        tekst: str,
        teraz: datetime,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        if kategoria == "zadanie":
            return await self.cele.dodaj_zadanie(tytul, termin=termin, tekst=tekst)
        if kategoria == "kalendarz":
            return await self.cele.dodaj_kalendarz(tytul, termin=termin, tekst=tekst)
        if kategoria == "notatka":
            await self.zapewnij_serwer(uslugi=("nextcloud",), na_budzenie=na_budzenie)
            return await self.cele.dodaj_notatke(tytul, tresc=tekst, teraz=teraz)
        raise ValueError(f"Nieobsługiwana kategoria: {kategoria}")

    def _oznacz_pozniej(
        self,
        zgl_id: int,
        kategoria: str,
        tytul: str,
        komunikat: str,
    ) -> WynikPrzetwarzania:
        self.kolejka.zaktualizuj(
            zgl_id,
            status="pozniej",
            kategoria=kategoria,
            tytul=tytul,
            termin=None,
            blad=None,
        )
        return WynikPrzetwarzania(
            zgloszenie_id=zgl_id,
            status="pozniej",
            kategoria=kategoria,
            tytul=tytul,
            termin=None,
            komunikat=komunikat,
        )

    async def _wykonaj_dokument(
        self,
        zgl_id: int,
        tytul: str,
        tekst: str,
        pliki: list[Any],
        teraz: datetime,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> WynikPrzetwarzania:
        wpisy = [p for p in pliki if isinstance(p, dict)]
        aktywne = [p for p in wpisy if p.get("sciezka") or p.get("paperless_done") or p.get("nc_done")]
        if not aktywne:
            return self._oznacz_pozniej(
                zgl_id,
                "dokument",
                tytul,
                "Brak zapisanego pliku na dysku (stary wpis bez załącznika).",
            )

        do_paperless = [
            p
            for p in aktywne
            if not p.get("paperless_odrzucony")
            and czy_plik_do_paperless(str(p.get("nazwa", "")), str(p.get("mime", "")), pozwol_txt=True)
        ]
        do_nextcloud = [p for p in aktywne if p not in do_paperless]

        if do_paperless and not self.cele.ma_paperless():
            return self._oznacz_pozniej(
                zgl_id,
                "dokument",
                tytul,
                "Brak konfiguracji Paperlessa (PAPERLESS_URL / PAPERLESS_TOKEN) — plik zachowany.",
            )
        if do_nextcloud and not self.cele.ma_nextcloud():
            return self._oznacz_pozniej(
                zgl_id,
                "dokument",
                tytul,
                "Brak konfiguracji Nextclouda (NC_URL / NC_USER) — plik zachowany.",
            )

        uslugi: list[str] = []
        if any(not p.get("paperless_done") for p in do_paperless):
            uslugi.append("paperless")
        if any(not p.get("nc_done") for p in do_nextcloud):
            uslugi.append("nextcloud")
        if uslugi:
            await self.zapewnij_serwer(uslugi=uslugi, na_budzenie=na_budzenie)

        tekst_czysty = re.sub(r"\s+", " ", tekst or "").strip()
        tytul_paperless = tekst_czysty if (tekst_czysty and len(tekst_czysty) <= 128) else None

        linie: list[str] = []
        dodane_doc_ids: list[str] = []
        nc_urls: list[str] = []
        wiele = len(aktywne) > 1

        for p in do_paperless:
            nazwa = str(p.get("nazwa") or "dokument")
            if not p.get("paperless_done"):
                task_id = str(p.get("paperless_task_id") or "").strip()
                if not task_id:
                    sciezka = Path(str(p.get("sciezka") or ""))
                    if not sciezka.is_file():
                        raise BladTrwaly(f"Brak pliku na dysku: {nazwa}")
                    task_id = await self.cele.wyslij_do_paperless(
                        sciezka,
                        nazwa=nazwa,
                        mime=str(p.get("mime") or "application/octet-stream"),
                        tytul=tytul_paperless,
                    )
                    # Zapisujemy task_id natychmiast po uploadzie, aby ponowienie nie wysłało pliku drugi raz.
                    p["paperless_task_id"] = task_id
                    self.kolejka.zaktualizuj(zgl_id, pliki=pliki)

                try:
                    wynik_task = await self.cele.czekaj_na_paperless(task_id)
                except BladTrwaly as exc:
                    # Zdjęcie bez tekstu wywraca OCR w Paperlessie - to nie dokument, więc idzie do Nextclouda.
                    if not (_czy_obraz(p) and self.cele.ma_nextcloud()):
                        raise
                    log.warning("Paperless odrzucił obrazek #%d, zapisuję w Nextcloudzie: %s", zgl_id, exc)
                    p["paperless_odrzucony"] = True
                    self.kolejka.zaktualizuj(zgl_id, pliki=pliki)
                    await self.zapewnij_serwer(uslugi=("nextcloud",), na_budzenie=na_budzenie)
                    do_nextcloud.append(p)
                    linie.append(f"Paperless nie odczytał obrazka {nazwa} (brak tekstu?).")
                    continue
                _usun_plik_lokalny(p.get("sciezka"))
                p["paperless_done"] = True
                p["paperless_duplikat"] = bool(wynik_task["duplikat"])
                p["paperless_doc_id"] = str(wynik_task.get("doc_id") or "")
                self.kolejka.zaktualizuj(zgl_id, pliki=pliki)

            doc_id = str(p.get("paperless_doc_id") or "")
            if p.get("paperless_duplikat"):
                nr_opis = f" (#{doc_id})" if doc_id else ""
                linia = f"Już jest w Paperlessie{nr_opis}"
                if wiele:
                    linia = f"{nazwa}: {linia}"
                linie.append(linia)
            else:
                if doc_id:
                    dodane_doc_ids.append(doc_id)
                nr_opis = f" (#{doc_id})" if doc_id else ""
                linie.append(f"Dodano do Paperlessa: {nazwa}{nr_opis}")

        uzyte_nazwy: set[str] = {str(p["nc_nazwa"]) for p in do_nextcloud if p.get("nc_nazwa")}
        for p in do_nextcloud:
            nazwa = str(p.get("nazwa") or "plik")
            if not p.get("nc_done"):
                sciezka = Path(str(p.get("sciezka") or ""))
                if not sciezka.is_file():
                    raise BladTrwaly(f"Brak pliku na dysku: {nazwa}")
                wynik_nc = await self.cele.wyslij_plik_nc(
                    sciezka,
                    nazwa=nazwa,
                    mime=str(p.get("mime") or "application/octet-stream"),
                    teraz=teraz,
                    uzyte_nazwy=uzyte_nazwy,
                )
                _usun_plik_lokalny(p.get("sciezka"))
                p["nc_done"] = True
                p["nc_url"] = wynik_nc["url"]
                p["nc_nazwa"] = wynik_nc["nazwa"]
                self.kolejka.zaktualizuj(zgl_id, pliki=pliki)
            nc_urls.append(str(p["nc_url"]))
            linie.append(f"Zapisano w Nextcloudzie: {p['nc_nazwa']}")

        cofnij_dane: dict[str, Any] | None
        if dodane_doc_ids:
            cofnij_dane = {"cel": "dokument", "dokumenty": dodane_doc_ids}
            if nc_urls:
                cofnij_dane["nc_urls"] = nc_urls
        elif nc_urls:
            cofnij_dane = {"cel": "plik", "urls": nc_urls}
        else:
            cofnij_dane = None

        komunikat = "\n".join(linie) if linie else "Przetworzono dokument."
        self.kolejka.zaktualizuj(
            zgl_id,
            status="zrobione",
            kategoria="dokument",
            tytul=tytul,
            termin=None,
            cofnij=cofnij_dane,
            blad=None,
        )
        return WynikPrzetwarzania(
            zgloszenie_id=zgl_id,
            status="zrobione",
            kategoria="dokument",
            tytul=tytul,
            termin=None,
            komunikat=komunikat,
            cofnij=cofnij_dane,
        )

    async def _wykonaj_plik(
        self,
        zgl_id: int,
        tytul: str,
        tekst: str,
        pliki: list[Any],
        teraz: datetime,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> WynikPrzetwarzania:
        wpisy = [p for p in pliki if isinstance(p, dict)]
        aktywne = [p for p in wpisy if p.get("sciezka") or p.get("nc_done")]
        if not aktywne:
            return self._oznacz_pozniej(
                zgl_id,
                "plik",
                tytul,
                "Brak zapisanego pliku na dysku (stary wpis bez załącznika).",
            )

        if not self.cele.ma_nextcloud():
            return self._oznacz_pozniej(
                zgl_id,
                "plik",
                tytul,
                "Brak konfiguracji Nextclouda (NC_URL / NC_USER) — plik zachowany.",
            )

        await self.zapewnij_serwer(uslugi=("nextcloud",), na_budzenie=na_budzenie)

        uzyte_nazwy: set[str] = {str(p["nc_nazwa"]) for p in aktywne if p.get("nc_nazwa")}
        urls: list[str] = []
        nazwy: list[str] = []

        for p in aktywne:
            if p.get("tekst_obok"):
                if p.get("nc_done") and p.get("nc_url"):
                    urls.append(str(p["nc_url"]))
                    nazwy.append(str(p.get("nc_nazwa") or "opis.md"))
                continue
            nazwa = str(p.get("nazwa") or "plik")
            if not p.get("nc_done"):
                sciezka = Path(str(p.get("sciezka") or ""))
                if not sciezka.is_file():
                    raise BladTrwaly(f"Brak pliku na dysku: {nazwa}")
                wynik_nc = await self.cele.wyslij_plik_nc(
                    sciezka,
                    nazwa=nazwa,
                    mime=str(p.get("mime") or "application/octet-stream"),
                    teraz=teraz,
                    uzyte_nazwy=uzyte_nazwy,
                )
                _usun_plik_lokalny(p.get("sciezka"))
                p["nc_done"] = True
                p["nc_url"] = wynik_nc["url"]
                p["nc_nazwa"] = wynik_nc["nazwa"]
                self.kolejka.zaktualizuj(zgl_id, pliki=pliki)
            urls.append(str(p["nc_url"]))
            nazwy.append(str(p["nc_nazwa"]))

        tekst_czysty = (tekst or "").strip()
        ma_tekst_obok = any(isinstance(p, dict) and p.get("tekst_obok") and p.get("nc_done") for p in pliki)
        if tekst_czysty and not ma_tekst_obok:
            wynik_md = await self.cele.wyslij_tekst_obok_nc(
                tekst_czysty,
                nazwy_plikow=list(nazwy),
                teraz=teraz,
                uzyte_nazwy=uzyte_nazwy,
            )
            pliki.append({
                "nazwa": wynik_md["nazwa"],
                "mime": "text/markdown",
                "tekst_obok": True,
                "nc_done": True,
                "nc_url": wynik_md["url"],
                "nc_nazwa": wynik_md["nazwa"],
            })
            self.kolejka.zaktualizuj(zgl_id, pliki=pliki)
            urls.append(wynik_md["url"])
            nazwy.append(wynik_md["nazwa"])

        cofnij_dane = {"cel": "plik", "urls": urls, "nazwy": nazwy}
        komunikat = f"Zapisano w Nextcloudzie: {', '.join(nazwy)}"
        self.kolejka.zaktualizuj(
            zgl_id,
            status="zrobione",
            kategoria="plik",
            tytul=tytul,
            termin=None,
            cofnij=cofnij_dane,
            blad=None,
        )
        return WynikPrzetwarzania(
            zgloszenie_id=zgl_id,
            status="zrobione",
            kategoria="plik",
            tytul=tytul,
            termin=None,
            komunikat=komunikat,
            cofnij=cofnij_dane,
        )

    async def _wykonaj_film(
        self,
        zgl_id: int,
        tytul: str,
        tekst: str,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> WynikPrzetwarzania:
        if czy_serial(tekst):
            return self._oznacz_pozniej(
                zgl_id,
                "film",
                tytul,
                "Seriali jeszcze nie obsługuję (zapisane na później).",
            )

        haslo, rok = wyciagnij_haslo_filmu(tekst)
        if not haslo:
            return self._oznacz_pozniej(
                zgl_id,
                "film",
                tytul,
                "Nie udało się rozpoznać tytułu filmu.",
            )

        if not self.cele.ma_radarr():
            return self._oznacz_pozniej(
                zgl_id,
                "film",
                haslo,
                "Brak konfiguracji Radarra (RADARR_URL / RADARR_KEY).",
            )

        await self.zapewnij_serwer(uslugi=("radarr",), na_budzenie=na_budzenie)

        kandydaci_raw = await self.cele.szukaj_filmu(haslo, rok=rok, limit=3)
        if not kandydaci_raw:
            return self._oznacz_pozniej(
                zgl_id,
                "film",
                haslo,
                f"Nie znaleziono filmu „{haslo}” w Radarrze.",
            )

        kandydaci = [
            {
                "tmdb_id": int(m["tmdbId"]),
                "tytul": str(m.get("title") or haslo),
                "rok": m.get("year"),
                "w_bibliotece": int(m.get("id") or 0) > 0,
            }
            for m in kandydaci_raw
        ]

        # Gdy jest jednoznaczny wynik i film już jest w bibliotece Radarra, informujemy od razu (bez cofania).
        if len(kandydaci) == 1 and kandydaci[0]["w_bibliotece"]:
            jedyny = kandydaci[0]
            etykieta = f"{jedyny['tytul']} ({jedyny['rok']})" if jedyny.get("rok") else jedyny["tytul"]
            self.kolejka.zaktualizuj(
                zgl_id,
                status="zrobione",
                kategoria="film",
                tytul=etykieta,
                termin=None,
                cofnij=None,
                blad=None,
            )
            return WynikPrzetwarzania(
                zgloszenie_id=zgl_id,
                status="zrobione",
                kategoria="film",
                tytul=etykieta,
                termin=None,
                komunikat=f"Ten film już jest w Radarrze: {etykieta}",
                cofnij=None,
            )

        self.kolejka.zaktualizuj(
            zgl_id,
            status="pytanie",
            kategoria="film",
            tytul=haslo,
            termin=None,
            blad=None,
        )
        return WynikPrzetwarzania(
            zgloszenie_id=zgl_id,
            status="pytanie",
            kategoria="film",
            tytul=haslo,
            termin=None,
            komunikat="Wybierz film do dodania w Radarrze:",
            kandydaci=kandydaci,
        )

    async def _wykonaj_pytanie(
        self,
        zgl_id: int,
        tytul: str,
        tekst: str,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> WynikPrzetwarzania:
        if not self.cele.ma_pamiec():
            return self._oznacz_pozniej(zgl_id, "pytanie", tytul, KOMUNIKAT_POZNIEJ)

        pytanie_tekst = (tekst or "").strip().lstrip("?").strip() or tytul
        await self.zapewnij_serwer(uslugi=("pamiec",), na_budzenie=na_budzenie)
        odp = await self.cele.zapytaj_pamiec(pytanie_tekst)
        komunikat = formatuj_odpowiedz_pamieci(odp["odpowiedz"], odp.get("zrodla") or [])

        self.kolejka.zaktualizuj(
            zgl_id,
            status="zrobione",
            kategoria="pytanie",
            tytul=tytul,
            termin=None,
            cofnij=None,
            blad=None,
        )
        return WynikPrzetwarzania(
            zgloszenie_id=zgl_id,
            status="zrobione",
            kategoria="pytanie",
            tytul=tytul,
            termin=None,
            komunikat=komunikat,
            cofnij=None,
        )

    async def przetworz(
        self,
        zgl_id: int,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> WynikPrzetwarzania | None:
        """Przetwarza jedno zgłoszenie o podanym id. Gwarantuje jednokrotne wykonanie."""
        async with self._blokada(zgl_id):
            row = self.kolejka.pobierz(zgl_id)
            if row is None or row["status"] != "nowe":
                return None

            tekst = row["tekst"]
            pliki = list(row["pliki"] or [])
            teraz = _parsuj_czas_utworzenia(row.get("utworzone"), self._teraz_fn)

            try:
                wynik_reg = rozpoznaj(tekst, teraz, pliki)
                tytul = wynik_reg.tytul
                termin = wynik_reg.termin

                if wynik_reg.pewne and wynik_reg.kategoria is not None:
                    kategoria = wynik_reg.kategoria
                    z_modelu = False
                else:
                    await self.zapewnij_serwer(uslugi=("ollama",), na_budzenie=na_budzenie)
                    kategoria = await klasyfikuj(
                        self.session,
                        self.cfg.ollama_url,
                        self.cfg.ollama_model,
                        tekst,
                        teraz,
                    )
                    z_modelu = True

                if kategoria not in KATEGORIE_WYKONYWANE:
                    return self._oznacz_pozniej(zgl_id, kategoria, tytul, KOMUNIKAT_POZNIEJ)

                if kategoria == "dokument":
                    return await self._wykonaj_dokument(
                        zgl_id, tytul, tekst, pliki, teraz, na_budzenie=na_budzenie
                    )

                if kategoria == "plik":
                    return await self._wykonaj_plik(
                        zgl_id, tytul, tekst, pliki, teraz, na_budzenie=na_budzenie
                    )

                if kategoria == "film":
                    return await self._wykonaj_film(
                        zgl_id, tytul, tekst, na_budzenie=na_budzenie
                    )

                if kategoria == "pytanie":
                    return await self._wykonaj_pytanie(
                        zgl_id, tytul, tekst, na_budzenie=na_budzenie
                    )

                if kategoria == "notatka" and not self.cele.ma_nextcloud():
                    return self._oznacz_pozniej(
                        zgl_id,
                        "notatka",
                        tytul,
                        "Brak konfiguracji Nextclouda (NC_URL / NC_USER).",
                    )

                # Kalendarz z modelu zawsze wymaga najpierw potwierdzenia użytkownika.
                if z_modelu and kategoria == "kalendarz":
                    self.kolejka.zaktualizuj(
                        zgl_id,
                        status="pytanie",
                        kategoria="kalendarz",
                        tytul=tytul,
                        termin=termin,
                        blad=None,
                    )
                    ter = f" ({termin})" if termin else ""
                    return WynikPrzetwarzania(
                        zgloszenie_id=zgl_id,
                        status="pytanie",
                        kategoria="kalendarz",
                        tytul=tytul,
                        termin=termin,
                        komunikat=f"Czy dodać do kalendarza: **{tytul}**{ter}?",
                    )

                # Notatka nie używa terminu.
                termin_cel = None if kategoria == "notatka" else termin
                cofnij_dane = await self._wykonaj_cel(
                    kategoria, tytul, termin_cel, tekst, teraz, na_budzenie=na_budzenie
                )
                self.kolejka.zaktualizuj(
                    zgl_id,
                    status="zrobione",
                    kategoria=kategoria,
                    tytul=tytul,
                    termin=termin_cel,
                    cofnij=cofnij_dane,
                    blad=None,
                )
                return WynikPrzetwarzania(
                    zgloszenie_id=zgl_id,
                    status="zrobione",
                    kategoria=kategoria,
                    tytul=tytul,
                    termin=termin_cel,
                    komunikat=_opis_wykonania(kategoria, tytul, termin_cel, cofnij_dane),
                    cofnij=cofnij_dane,
                )

            except BladTrwaly as exc:
                self.kolejka.zaktualizuj(zgl_id, status="blad", blad=str(exc)[:1000])
                log.warning("Trwały błąd przetwarzania zgłoszenia #%d: %s", zgl_id, exc)
                return WynikPrzetwarzania(
                    zgloszenie_id=zgl_id,
                    status="blad",
                    kategoria=row.get("kategoria"),
                    tytul=row.get("tytul") or tekst[:300],
                    termin=row.get("termin"),
                    komunikat=str(exc),
                    blad=str(exc),
                )

            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
                proby, nowy_status = self.kolejka.zapisz_blad_przejsciowy(
                    zgl_id, str(exc), max_prob=self.cfg.max_prob
                )
                log.warning(
                    "Błąd przetwarzania zgłoszenia #%d (próba %d/%d, status=%s): %s",
                    zgl_id,
                    proby,
                    self.cfg.max_prob,
                    nowy_status,
                    exc,
                )
                komunikat = (
                    f"Nie udało się przetworzyć po {proby} próbach: {exc}"
                    if nowy_status == "blad"
                    else f"Błąd przejściowy (próba {proby}/{self.cfg.max_prob}), ponowię automatycznie."
                )
                return WynikPrzetwarzania(
                    zgloszenie_id=zgl_id,
                    status=nowy_status,
                    kategoria=row.get("kategoria"),
                    tytul=row.get("tytul") or tekst[:300],
                    termin=row.get("termin"),
                    komunikat=komunikat,
                    blad=str(exc),
                )

    async def zatwierdz(
        self,
        zgl_id: int,
        kategoria: str,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> WynikPrzetwarzania:
        """Wykonuje zgłoszenie będące w stanie 'pytanie' według wyboru użytkownika."""
        async with self._blokada(zgl_id):
            row = self.kolejka.pobierz(zgl_id)
            if row is None:
                return WynikPrzetwarzania(zgl_id, "blad", None, "", None, "Nie znaleziono zgłoszenia.")
            if row["status"] != "pytanie":
                return WynikPrzetwarzania(
                    zgl_id,
                    row["status"],
                    row["kategoria"],
                    row["tytul"] or "",
                    row["termin"],
                    f"To zgłoszenie ma już status: {row['status']}.",
                )
            if kategoria not in KATEGORIE_WYBORY:
                raise ValueError(f"Nieprawidłowa kategoria zatwierdzenia: {kategoria}")

            teraz = _parsuj_czas_utworzenia(row.get("utworzone"), self._teraz_fn)
            tytul = row["tytul"] or row["tekst"][:300]
            termin = None if kategoria == "notatka" else row["termin"]
            cofnij_dane = await self._wykonaj_cel(
                kategoria, tytul, termin, row["tekst"], teraz, na_budzenie=na_budzenie
            )
            self.kolejka.zaktualizuj(
                zgl_id,
                status="zrobione",
                kategoria=kategoria,
                tytul=tytul,
                termin=termin,
                cofnij=cofnij_dane,
                blad=None,
            )
            return WynikPrzetwarzania(
                zgloszenie_id=zgl_id,
                status="zrobione",
                kategoria=kategoria,
                tytul=tytul,
                termin=termin,
                komunikat=_opis_wykonania(kategoria, tytul, termin, cofnij_dane),
                cofnij=cofnij_dane,
            )

    async def zatwierdz_film(
        self,
        zgl_id: int,
        tmdb_id: int,
        na_budzenie: Callable[[], Awaitable[None]] | None = None,
    ) -> WynikPrzetwarzania:
        """Dodaje wybrany przez użytkownika film (tmdb_id) do Radarra."""
        async with self._blokada(zgl_id):
            row = self.kolejka.pobierz(zgl_id)
            if row is None:
                return WynikPrzetwarzania(zgl_id, "blad", None, "", None, "Nie znaleziono zgłoszenia.")
            if row["status"] != "pytanie":
                return WynikPrzetwarzania(
                    zgl_id,
                    row["status"],
                    row["kategoria"],
                    row["tytul"] or "",
                    row["termin"],
                    f"To zgłoszenie ma już status: {row['status']}.",
                )
            if not self.cele.ma_radarr():
                return self._oznacz_pozniej(
                    zgl_id,
                    "film",
                    row["tytul"] or "",
                    "Brak konfiguracji Radarra (RADARR_URL / RADARR_KEY).",
                )

            await self.zapewnij_serwer(uslugi=("radarr",), na_budzenie=na_budzenie)
            wynik = await self.cele.dodaj_film(tmdb_id)
            nazwa = (
                f"{wynik['tytul']} ({wynik['rok']})"
                if wynik.get("rok")
                else (wynik.get("tytul") or f"tmdb:{tmdb_id}")
            )

            if wynik.get("juz_w_bibliotece"):
                self.kolejka.zaktualizuj(
                    zgl_id,
                    status="zrobione",
                    kategoria="film",
                    tytul=nazwa,
                    termin=None,
                    cofnij=None,
                    blad=None,
                )
                return WynikPrzetwarzania(
                    zgloszenie_id=zgl_id,
                    status="zrobione",
                    kategoria="film",
                    tytul=nazwa,
                    termin=None,
                    komunikat=f"Ten film już jest w Radarrze: {nazwa}",
                    cofnij=None,
                )

            cofnij_dane = {
                "cel": "film",
                "id": wynik["id"],
                "tmdb_id": int(tmdb_id),
                "tytul": wynik["tytul"],
                "rok": wynik.get("rok"),
            }
            self.kolejka.zaktualizuj(
                zgl_id,
                status="zrobione",
                kategoria="film",
                tytul=nazwa,
                termin=None,
                cofnij=cofnij_dane,
                blad=None,
            )
            return WynikPrzetwarzania(
                zgloszenie_id=zgl_id,
                status="zrobione",
                kategoria="film",
                tytul=nazwa,
                termin=None,
                komunikat=f"Dodano film do Radarra: {nazwa}",
                cofnij=cofnij_dane,
            )

    async def odrzuc(self, zgl_id: int) -> str:
        """Odrzuca zgłoszenie oczekujące na potwierdzenie."""
        async with self._blokada(zgl_id):
            row = self.kolejka.pobierz(zgl_id)
            if row is None:
                return "Nie znaleziono zgłoszenia."
            if row["status"] != "pytanie":
                return f"Zgłoszenie ma już status: {row['status']}."
            self.kolejka.zaktualizuj(zgl_id, status="cofniete")
            return "Odrzucono zgłoszenie."

    async def cofnij(self, zgl_id: int) -> tuple[bool, str]:
        """Cofa wykonane zgłoszenie. Zwraca (czy_cofnieto, komunikat)."""
        async with self._blokada(zgl_id):
            row = self.kolejka.pobierz(zgl_id)
            if row is None:
                return False, "Nie znaleziono zgłoszenia."
            if row["status"] == "cofniete":
                return False, "To zgłoszenie zostało już cofnięte."
            if row["status"] != "zrobione" or not row["cofnij"]:
                return False, "Tego zgłoszenia nie można cofnąć."

            try:
                cofnij_dane = row["cofnij"]
                cel = cofnij_dane.get("cel")
                if cel in ("notatka", "plik"):
                    await self.zapewnij_serwer(uslugi=("nextcloud",))
                elif cel == "dokument":
                    uslugi: list[str] = []
                    if cofnij_dane.get("dokumenty"):
                        uslugi.append("paperless")
                    if cofnij_dane.get("nc_urls"):
                        uslugi.append("nextcloud")
                    if uslugi:
                        await self.zapewnij_serwer(uslugi=uslugi)
                elif cel == "film":
                    await self.zapewnij_serwer(uslugi=("radarr",))

                komunikat = await self.cele.cofnij(cofnij_dane)
            except BladCofania as exc:
                return False, str(exc)

            self.kolejka.zaktualizuj(zgl_id, status="cofniete")
            return True, komunikat

    async def ponow_zalegle(self) -> list[WynikPrzetwarzania]:
        """Przetwarza wszystkie niedokończone zgłoszenia ze statusem 'nowe'."""
        wyniki: list[WynikPrzetwarzania] = []
        for row in self.kolejka.do_przetworzenia(max_prob=self.cfg.max_prob):
            res = await self.przetworz(row["id"])
            if res is not None:
                wyniki.append(res)
        return wyniki
