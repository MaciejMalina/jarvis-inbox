"""Serwer HTTP (aiohttp) usługi Pamięci domowej z harmonogramem indeksowania i wykrywaniem wybudzenia."""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from .indeks import (
    DOMYSLNY_MODEL_EMBED,
    BazaPamieci,
    EmbedFn,
    WynikIndeksowania,
    ZrodloPlikow,
    indeksuj,
    oblicz_embeddingi,
)
from .nextcloud import KlientNextcloud
from .odpowiedz import DOMYSLNY_MODEL_CHAT, link_fragmentu, odpowiedz_na_pytanie
from .paperless import FOLDER_PAPERLESS, KlientPaperless
from .szukaj import WynikSzukania, szukaj

log = logging.getLogger(__name__)

MAX_DLUGOSC_PYTANIA = 1000
MAX_FRAGMENTOW_SZUKAJ = 15
DOMYSLNIE_FRAGMENTOW_SZUKAJ = 8
DOMYSLNY_PORT = 8095
DOMYSLNY_INTERWAL_MIN = 360

OdpowiedzFn = Callable[[str, Sequence[WynikSzukania]], Awaitable[dict[str, Any]]]


@dataclass
class KonfigPamieci:
    token: str
    port: int = DOMYSLNY_PORT
    db_path: str = "data/pamiec.db"
    nc_url: str = ""
    nc_user: str = ""
    nc_pass: str = ""
    foldery: tuple[str, ...] = ()
    ollama_url: str = ""
    model_embed: str = DOMYSLNY_MODEL_EMBED
    model_chat: str = DOMYSLNY_MODEL_CHAT
    link_baza: str = ""
    co_ile_min: int = DOMYSLNY_INTERWAL_MIN
    indeksuj_na_starcie: bool = True
    paperless_url: str = ""
    paperless_token: str = ""
    paperless_link_baza: str = ""
    pomijaj: tuple[str, ...] = ()

    @property
    def paperless_wlaczony(self) -> bool:
        return bool(self.paperless_url and self.paperless_token)

    @property
    def sa_zrodla(self) -> bool:
        return bool(self.foldery) or self.paperless_wlaczony

    @classmethod
    def z_env(cls, env: dict[str, str] | None = None) -> KonfigPamieci:
        src = os.environ if env is None else env
        token = src.get("PAMIEC_TOKEN", "").strip()
        port_raw = src.get("PAMIEC_PORT", str(DOMYSLNY_PORT)).strip()
        try:
            port = int(port_raw) if port_raw else DOMYSLNY_PORT
        except ValueError as exc:
            raise ValueError(f"Nieprawidłowy PAMIEC_PORT: {port_raw!r}") from exc

        co_ile_raw = src.get("PAMIEC_CO_ILE_MIN", str(DOMYSLNY_INTERWAL_MIN)).strip()
        try:
            co_ile_min = max(1, int(co_ile_raw)) if co_ile_raw else DOMYSLNY_INTERWAL_MIN
        except ValueError as exc:
            raise ValueError(f"Nieprawidłowy PAMIEC_CO_ILE_MIN: {co_ile_raw!r}") from exc

        foldery_raw = src.get("PAMIEC_FOLDERY", "")
        foldery = tuple(f.strip() for f in foldery_raw.split(",") if f.strip())

        return cls(
            token=token,
            port=port,
            db_path=src.get("PAMIEC_DB", "").strip() or "data/pamiec.db",
            nc_url=src.get("NC_URL", "").strip(),
            nc_user=src.get("NC_USER", "").strip(),
            nc_pass=src.get("NC_PASS", ""),
            foldery=foldery,
            ollama_url=src.get("OLLAMA_URL", "").strip(),
            model_embed=src.get("PAMIEC_EMBED", "").strip() or DOMYSLNY_MODEL_EMBED,
            model_chat=src.get("PAMIEC_MODEL", "").strip() or DOMYSLNY_MODEL_CHAT,
            link_baza=src.get("PAMIEC_LINK_BAZA", "").strip(),
            co_ile_min=co_ile_min,
            paperless_url=src.get("PAPERLESS_URL", "").strip(),
            paperless_token=src.get("PAPERLESS_TOKEN", "").strip(),
            paperless_link_baza=src.get("PAPERLESS_LINK_BAZA", "").strip(),
            pomijaj=tuple(s.strip() for s in src.get("PAMIEC_POMIJAJ", "").split(",") if s.strip()),
        )


def _parsuj_czas_utc(wartosc: str | None) -> datetime | None:
    if not wartosc:
        return None
    try:
        dt = datetime.fromisoformat(wartosc)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class SerwerPamieci:
    """Usługa HTTP Pamięci domowej."""

    def __init__(
        self,
        cfg: KonfigPamieci,
        *,
        baza: BazaPamieci | None = None,
        zrodlo: ZrodloPlikow | None = None,
        paperless: ZrodloPlikow | None = None,
        embed_fn: EmbedFn | None = None,
        odpowiedz_fn: OdpowiedzFn | None = None,
        zegar_fn: Callable[[], datetime] | None = None,
        interwal_zegara_s: float = 60.0,
        odstep_po_bledzie_s: float = 300.0,
    ) -> None:
        if not (cfg.token or "").strip():
            raise ValueError("Brak wymaganego tokenu PAMIEC_TOKEN — serwer nie może wystartować.")
        self.cfg = cfg
        self._baza_wlasna = baza is None
        self.baza = baza if baza is not None else BazaPamieci(Path(cfg.db_path))
        self._zrodlo_zewn = zrodlo
        self._paperless_zewn = paperless
        self._embed_zewn = embed_fn
        self._odpowiedz_zewn = odpowiedz_fn
        self._zegar_fn = zegar_fn or (lambda: datetime.now(timezone.utc))
        self._interwal_zegara_s = float(interwal_zegara_s)
        self._odstep_po_bledzie_s = float(odstep_po_bledzie_s)

        self.session: aiohttp.ClientSession | None = None
        self._indeks_lock = asyncio.Lock()
        self._indeks_task: asyncio.Task[WynikIndeksowania | None] | None = None
        self._harmonogram_task: asyncio.Task[None] | None = None
        self._ostatnia_proba: datetime | None = None

    def _autoryzacja_ok(self, request: web.Request) -> bool:
        naglowek = request.headers.get("Authorization", "")
        if not naglowek.startswith("Bearer "):
            return False
        podany = naglowek[len("Bearer ") :].strip()
        oczekiwany = self.cfg.token.strip()
        if not podany or not oczekiwany:
            return False
        return hmac.compare_digest(podany, oczekiwany)

    def _pobierz_zrodlo(self) -> ZrodloPlikow:
        if self._zrodlo_zewn is not None:
            return self._zrodlo_zewn
        if self.session is None:
            raise RuntimeError("Sesja HTTP nie została zainicjalizowana.")
        if not self.cfg.nc_url or not self.cfg.nc_user:
            raise RuntimeError("Brak konfiguracji Nextclouda (NC_URL / NC_USER).")
        return KlientNextcloud(
            self.session,
            self.cfg.nc_url,
            self.cfg.nc_user,
            self.cfg.nc_pass,
            pomijaj=frozenset(self.cfg.pomijaj),
        )

    def _zrodla_paperless(self) -> list[tuple[ZrodloPlikow, str]]:
        if not self.cfg.paperless_wlaczony:
            return []
        if self._paperless_zewn is not None:
            return [(self._paperless_zewn, FOLDER_PAPERLESS)]
        if self.session is None:
            raise RuntimeError("Sesja HTTP nie została zainicjalizowana.")
        klient = KlientPaperless(self.session, self.cfg.paperless_url, self.cfg.paperless_token)
        return [(klient, FOLDER_PAPERLESS)]

    def _paperless_link_baza(self) -> str:
        return self.cfg.paperless_link_baza or self.cfg.paperless_url

    async def _oblicz_embeddingi(self, teksty: Sequence[str]) -> list[list[float]]:
        if self._embed_zewn is not None:
            return await self._embed_zewn(teksty)
        if self.session is None:
            raise RuntimeError("Sesja HTTP nie została zainicjalizowana.")
        if not self.cfg.ollama_url:
            raise RuntimeError("Brak konfiguracji Ollamy (OLLAMA_URL).")
        return await oblicz_embeddingi(
            self.session,
            self.cfg.ollama_url,
            self.cfg.model_embed,
            teksty,
        )

    async def _generuj_odpowiedz(
        self,
        pytanie: str,
        fragmenty: Sequence[WynikSzukania],
    ) -> dict[str, Any]:
        if self._odpowiedz_zewn is not None:
            return await self._odpowiedz_zewn(pytanie, fragmenty)
        if self.session is None:
            raise RuntimeError("Sesja HTTP nie została zainicjalizowana.")
        if not self.cfg.ollama_url:
            raise RuntimeError("Brak konfiguracji Ollamy (OLLAMA_URL).")
        return await odpowiedz_na_pytanie(
            self.session,
            self.cfg.ollama_url,
            self.cfg.model_chat,
            pytanie,
            fragmenty,
            link_baza=self.cfg.link_baza,
            nc_url=self.cfg.nc_url,
            paperless_baza=self._paperless_link_baza(),
        )

    def czy_indeksuje(self) -> bool:
        return self._indeks_lock.locked() or (
            self._indeks_task is not None and not self._indeks_task.done()
        )

    async def indeksuj_raz(self) -> WynikIndeksowania | None:
        """Uruchamia pojedyncze indeksowanie pod blokadą (nigdy dwa naraz)."""
        if self._indeks_lock.locked():
            return None
        async with self._indeks_lock:
            self._ostatnia_proba = self._zegar_fn()
            if not self.cfg.sa_zrodla:
                log.info("Brak PAMIEC_FOLDERY i Paperless — pomijam indeksowanie.")
                return WynikIndeksowania()
            try:
                # Bez folderów Nextcloud nie musi być skonfigurowany.
                zrodlo = self._pobierz_zrodlo() if self.cfg.foldery else None
                wynik = await indeksuj(
                    self.baza,
                    zrodlo,
                    self.cfg.foldery,
                    self._oblicz_embeddingi,
                    model_embed=self.cfg.model_embed,
                    teraz_fn=self._zegar_fn,
                    dodatkowe_zrodla=self._zrodla_paperless(),
                )
                log.info(
                    "Indeksowanie zakończone: skan=%d, dod=%d, akt=%d, reembed=%d, usun=%d, pom=%d, bledy=%d",
                    wynik.przeskanowane,
                    wynik.dodane,
                    wynik.zaktualizowane,
                    wynik.przeembedowane,
                    wynik.usuniete,
                    wynik.pominiete,
                    wynik.bledy,
                )
                return wynik
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("Błąd indeksowania: %s", exc)
                return None

    def uruchom_indeksowanie_w_tle(self) -> bool:
        """Startuje indeksowanie w tle, jeśli aktualnie nie trwa. Zwraca True, gdy uruchomiono."""
        if self.czy_indeksuje():
            return False
        task = asyncio.create_task(self.indeksuj_raz())
        self._indeks_task = task
        return True

    def _czy_nalezy_indeksowac(self) -> bool:
        if self.czy_indeksuje() or not self.cfg.sa_zrodla:
            return False
        teraz = self._zegar_fn()
        interwal = timedelta(minutes=self.cfg.co_ile_min)
        ostatnie_str = self.baza.pobierz_meta("ostatnie_indeksowanie")
        ostatnie = _parsuj_czas_utc(ostatnie_str)

        if ostatnie is not None and (teraz - ostatnie) < interwal:
            return False

        # Po błędzie nie próbujemy ponownie co minutę, chyba że upłynął czas (lub nastąpiło wybudzenie).
        if self._ostatnia_proba is not None:
            odstep = timedelta(seconds=min(self.cfg.co_ile_min * 60, self._odstep_po_bledzie_s))
            if (teraz - self._ostatnia_proba) < odstep:
                return False

        return True

    async def _petla_harmonogramu(self) -> None:
        """Sprawdza zegar ścienny co minutę, wykrywając także wybudzenie uśpionego serwera."""
        while True:
            await asyncio.sleep(self._interwal_zegara_s)
            if self._czy_nalezy_indeksowac():
                log.info("Harmonogram/wybudzenie: uruchamiam indeksowanie w tle.")
                self.uruchom_indeksowanie_w_tle()

    async def _zdrowie(self, request: web.Request) -> web.Response:
        _ = request
        stat = self.baza.statystyki()
        return web.json_response({
            "ok": True,
            "pliki": stat["pliki"],
            "fragmenty": stat["fragmenty"],
            "ostatnie_indeksowanie": stat["ostatnie_indeksowanie"],
        })

    async def _indeksuj_handler(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=401)
        uruchomiono = self.uruchom_indeksowanie_w_tle()
        return web.json_response(
            {"ok": True, "uruchomiono": uruchomiono, "w_toku": not uruchomiono},
            status=202,
        )

    async def _wczytaj_pytanie(
        self, request: web.Request
    ) -> tuple[str, dict[str, Any]] | web.Response:
        """Autoryzacja i walidacja wspólna dla /pytaj i /szukaj."""
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=401)
        try:
            dane = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "blad": "Oczekiwano poprawnego JSON-a."},
                status=400,
            )
        if not isinstance(dane, dict) or not isinstance(dane.get("pytanie"), str):
            return web.json_response(
                {"ok": False, "blad": "Brak pola tekstowego 'pytanie'."},
                status=400,
            )
        pytanie = dane["pytanie"].strip()
        if not pytanie:
            return web.json_response(
                {"ok": False, "blad": "Pytanie nie może być puste."},
                status=400,
            )
        if len(pytanie) > MAX_DLUGOSC_PYTANIA:
            return web.json_response(
                {"ok": False, "blad": f"Pytanie przekracza limit {MAX_DLUGOSC_PYTANIA} znaków."},
                status=400,
            )
        return pytanie, dane

    async def _szukaj_handler(self, request: web.Request) -> web.Response:
        wejscie = await self._wczytaj_pytanie(request)
        if isinstance(wejscie, web.Response):
            return wejscie
        pytanie, dane = wejscie
        ile = dane.get("ile", DOMYSLNIE_FRAGMENTOW_SZUKAJ)
        if type(ile) is not int or not 1 <= ile <= MAX_FRAGMENTOW_SZUKAJ:
            return web.json_response(
                {"ok": False, "blad": f"Pole 'ile' musi być liczbą od 1 do {MAX_FRAGMENTOW_SZUKAJ}."},
                status=400,
            )
        try:
            fragmenty = await szukaj(self.baza, pytanie, self._oblicz_embeddingi, limit=ile)
        except Exception as exc:
            log.warning("Błąd obsługi zapytania /szukaj: %s", exc)
            return web.json_response({"ok": False, "blad": "Nie udało się wyszukać."}, status=502)
        return web.json_response({
            "fragmenty": [
                {
                    "sciezka": f.sciezka,
                    "tekst": f.tekst,
                    "link": link_fragmentu(
                        f, self.cfg.link_baza, self.cfg.nc_url, self._paperless_link_baza()
                    ),
                }
                for f in fragmenty
            ]
        })

    async def _pytaj_handler(self, request: web.Request) -> web.Response:
        wejscie = await self._wczytaj_pytanie(request)
        if isinstance(wejscie, web.Response):
            return wejscie
        pytanie, _ = wejscie

        try:
            fragmenty = await szukaj(self.baza, pytanie, self._oblicz_embeddingi)
            wynik = await self._generuj_odpowiedz(pytanie, fragmenty)
        except Exception as exc:
            log.warning("Błąd obsługi zapytania /pytaj: %s", exc)
            return web.json_response(
                {"ok": False, "blad": f"Nie udało się wygenerować odpowiedzi: {exc}"},
                status=502,
            )

        return web.json_response({
            "odpowiedz": wynik["odpowiedz"],
            "zrodla": wynik["zrodla"],
        })

    async def _on_startup(self, app: web.Application) -> None:
        _ = app
        self.session = aiohttp.ClientSession()
        if self.cfg.indeksuj_na_starcie and self.cfg.sa_zrodla:
            self.uruchom_indeksowanie_w_tle()
        self._harmonogram_task = asyncio.create_task(self._petla_harmonogramu())

    async def _on_cleanup(self, app: web.Application) -> None:
        _ = app
        for task in (self._harmonogram_task, self._indeks_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if self.session is not None and not self.session.closed:
            await self.session.close()
        if self._baza_wlasna:
            self.baza.zamknij()

    def zbuduj_aplikacje(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/zdrowie", self._zdrowie)
        app.router.add_post("/pytaj", self._pytaj_handler)
        app.router.add_post("/szukaj", self._szukaj_handler)
        app.router.add_post("/indeksuj", self._indeksuj_handler)
        app.on_startup.append(self._on_startup)
        app.on_cleanup.append(self._on_cleanup)
        return app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        cfg = KonfigPamieci.z_env()
        serwer = SerwerPamieci(cfg)
    except ValueError as exc:
        log.error("%s", exc)
        sys.exit(1)

    app = serwer.zbuduj_aplikacje()
    web.run_app(app, host=None, port=cfg.port)


if __name__ == "__main__":
    main()
