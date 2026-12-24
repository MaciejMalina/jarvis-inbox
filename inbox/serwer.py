"""Lokalny serwer HTTP (aiohttp.web) przyjmujący zgłoszenia z aplikacji Android przez Tailscale."""

from __future__ import annotations

import asyncio
import hmac
import inspect
import logging
import re
import shutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohttp import web

from .kolejka import Kolejka

log = logging.getLogger(__name__)

LIMIT_BAJTOW_DOMYSLNY = 100 * 1024 * 1024  # 100 MB
LIMIT_TEKSTU_DOMYSLNY = 20_000
MAX_PLIKOW_DOMYSLNY = 10
ROZMIAR_BUFORA = 64 * 1024  # 64 KB — zapis strumieniowy przy małym RAM-ie RPi

AUDIO_ROZSZ = frozenset({".ogg", ".mp3", ".wav", ".m4a", ".webm", ".opus", ".flac", ".aac"})
_BEZPIECZNA_NAZWA_RE = re.compile(r"[^A-Za-z0-9._-]+")
_ZNAKI_KONTROLNE_RE = re.compile(r"[\x00-\x1f\x7f]+")


@dataclass
class KonfigSerwera:
    ts_login: str = ""
    port: int = 8088
    pliki_dir: Path = Path("data/pliki")
    apk_path: Path = Path("data/skrzynka.apk")
    limit_bajtow: int = LIMIT_BAJTOW_DOMYSLNY
    limit_tekstu: int = LIMIT_TEKSTU_DOMYSLNY
    max_plikow: int = MAX_PLIKOW_DOMYSLNY


def bezpieczna_nazwa_wyswietlana(nazwa: str) -> str:
    """Wyciąga samą nazwę pliku bez ścieżki, nawigacji katalogów i znaków kontrolnych."""
    czysty = _ZNAKI_KONTROLNE_RE.sub("", nazwa or "")
    czysty = czysty.replace("\\", "/").split("/")[-1]
    while ".." in czysty:
        czysty = czysty.replace("..", "")
    czysty = czysty.strip(" .")
    return czysty[:200] or "plik"


def bezpieczna_nazwa_dysku(nazwa: str) -> str:
    """Tworzy bezpieczną nazwę pliku do zapisu lokalnego (bez ../ i znaków specjalnych)."""
    baza = bezpieczna_nazwa_wyswietlana(nazwa)
    sciezka = Path(baza)
    rozsz = _BEZPIECZNA_NAZWA_RE.sub("", sciezka.suffix)[:16]
    rdzen = _BEZPIECZNA_NAZWA_RE.sub("_", sciezka.stem).strip("._")
    while ".." in rdzen:
        rdzen = rdzen.replace("..", "_")
    rdzen = rdzen[: max(1, 100 - len(rozsz))] or "plik"
    wynik = f"{rdzen}{rozsz}"
    if wynik in ("", ".", ".."):
        return "plik"
    return wynik


def czy_plik_audio(nazwa: str, mime: str) -> bool:
    m = (mime or "").split(";", 1)[0].strip().lower()
    if m.startswith("audio/"):
        return True
    return Path(nazwa or "").suffix.lower() in AUDIO_ROZSZ


class SerwerHTTP:
    """Serwer aiohttp nasłuchujący wyłącznie na localhost za tailscale serve."""

    def __init__(
        self,
        kolejka: Kolejka,
        cfg: KonfigSerwera,
        on_zgloszenie: Callable[[int], Any] | Callable[[int], Awaitable[Any]] | None = None,
    ) -> None:
        self.kolejka = kolejka
        self.cfg = cfg
        self.on_zgloszenie = on_zgloszenie
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._blokady_uuid: dict[str, asyncio.Lock] = {}
        self._zadania: set[asyncio.Task[Any]] = set()

    def _autoryzacja_ok(self, request: web.Request) -> bool:
        oczekiwany = self.cfg.ts_login.strip()
        if not oczekiwany:
            return False
        podany = request.headers.get("Tailscale-User-Login", "").strip()
        if not podany:
            return False
        return hmac.compare_digest(podany.casefold(), oczekiwany.casefold())

    def _pobierz_blokade(self, uid: str) -> asyncio.Lock:
        lock = self._blokady_uuid.get(uid)
        if lock is None:
            lock = asyncio.Lock()
            self._blokady_uuid[uid] = lock
        return lock

    def _wywolaj_callback(self, zgl_id: int) -> None:
        if self.on_zgloszenie is None:
            return
        wynik = self.on_zgloszenie(zgl_id)
        if inspect.isawaitable(wynik):
            task = asyncio.create_task(wynik)
            self._zadania.add(task)
            task.add_done_callback(self._zadania.discard)

    async def _zdrowie(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        return web.json_response({"ok": True})

    async def _apk(self, request: web.Request) -> web.StreamResponse:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        apk = Path(self.cfg.apk_path)
        if not apk.is_file():
            return web.json_response({"ok": False, "blad": "Brak pliku APK."}, status=404)
        resp = web.FileResponse(
            apk,
            headers={
                "Content-Disposition": 'attachment; filename="skrzynka.apk"',
            },
        )
        resp.content_type = "application/vnd.android.package-archive"
        return resp

    async def _zgloszenie(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)

        if request.headers.get("X-Skrzynka", "").strip() != "1":
            return web.json_response(
                {"ok": False, "blad": "Brak wymaganego nagłówka X-Skrzynka."},
                status=403,
            )

        raw_id = request.headers.get("X-Zgloszenie-Id", "").strip()
        try:
            uid = str(uuid.UUID(raw_id))
        except (ValueError, AttributeError):
            return web.json_response(
                {"ok": False, "blad": "Nieprawidłowy lub brakujący nagłówek X-Zgloszenie-Id (UUID)."},
                status=400,
            )

        msg_id = f"app:{uid}"
        lock = self._pobierz_blokade(uid)
        try:
            async with lock:
                if self.kolejka.pobierz_po_msg(msg_id) is not None:
                    return web.json_response({"ok": True, "powtorka": True})

                return await self._przyjmij_multipart(request, uid, msg_id)
        finally:
            if not lock.locked() and self._blokady_uuid.get(uid) is lock:
                self._blokady_uuid.pop(uid, None)

    async def _przyjmij_multipart(
        self,
        request: web.Request,
        uid: str,
        msg_id: str,
    ) -> web.Response:
        try:
            reader = await request.multipart()
        except (ValueError, AssertionError, KeyError):
            return web.json_response(
                {"ok": False, "blad": "Oczekiwano żądania multipart/form-data."},
                status=400,
            )

        katalog_uuid = Path(self.cfg.pliki_dir) / uid
        if katalog_uuid.exists():
            # Pozostałość po wcześniejszym przerwanym uploadzie bez wpisu w kolejce.
            shutil.rmtree(katalog_uuid, ignore_errors=True)

        tekst_czesci: list[str] = []
        pliki: list[dict[str, Any]] = []
        suma_bajtow = 0
        limit_bajtow = self.cfg.limit_bajtow
        limit_tekstu = self.cfg.limit_tekstu
        max_plikow = self.cfg.max_plikow

        def posprzataj() -> None:
            if katalog_uuid.exists():
                shutil.rmtree(katalog_uuid, ignore_errors=True)

        try:
            while True:
                part = await reader.next()
                if part is None:
                    break

                nazwa_pola = part.name or ""
                if nazwa_pola == "tekst":
                    buf = bytearray()
                    limit_bajtow_tekstu = limit_tekstu * 4 + 4096
                    while True:
                        chunk = await part.read_chunk(ROZMIAR_BUFORA)
                        if not chunk:
                            break
                        suma_bajtow += len(chunk)
                        if suma_bajtow > limit_bajtow:
                            posprzataj()
                            return web.json_response(
                                {"ok": False, "blad": "Przekroczono limit rozmiaru zgłoszenia."},
                                status=413,
                            )
                        buf.extend(chunk)
                        if len(buf) > limit_bajtow_tekstu:
                            posprzataj()
                            return web.json_response(
                                {"ok": False, "blad": f"Tekst przekracza limit {limit_tekstu} znaków."},
                                status=400,
                            )
                    try:
                        fragment = buf.decode("utf-8")
                    except UnicodeDecodeError:
                        posprzataj()
                        return web.json_response(
                            {"ok": False, "blad": "Nieprawidłowe kodowanie UTF-8 w polu tekst."},
                            status=400,
                        )
                    tekst_czesci.append(fragment)
                    if sum(len(t) for t in tekst_czesci) > limit_tekstu:
                        posprzataj()
                        return web.json_response(
                            {"ok": False, "blad": f"Tekst przekracza limit {limit_tekstu} znaków."},
                            status=400,
                        )

                elif nazwa_pola == "plik":
                    if len(pliki) >= max_plikow:
                        posprzataj()
                        return web.json_response(
                            {"ok": False, "blad": f"Przekroczono limit liczby plików ({max_plikow})."},
                            status=400,
                        )
                    idx = len(pliki)
                    oryg_nazwa = part.filename or f"plik_{idx}"
                    nazwa_wysw = bezpieczna_nazwa_wyswietlana(oryg_nazwa)
                    nazwa_dysk = f"{idx}_{bezpieczna_nazwa_dysku(oryg_nazwa)}"
                    mime = (
                        (part.headers.get("Content-Type") or "application/octet-stream")
                        .split(";", 1)[0]
                        .strip()
                        or "application/octet-stream"
                    )

                    katalog_uuid.mkdir(parents=True, exist_ok=True)
                    sciezka = katalog_uuid / nazwa_dysk
                    if sciezka.resolve().parent != katalog_uuid.resolve():
                        posprzataj()
                        return web.json_response(
                            {"ok": False, "blad": "Nieprawidłowa nazwa pliku."},
                            status=400,
                        )

                    with sciezka.open("wb") as fh:
                        while True:
                            chunk = await part.read_chunk(ROZMIAR_BUFORA)
                            if not chunk:
                                break
                            suma_bajtow += len(chunk)
                            if suma_bajtow > limit_bajtow:
                                fh.close()
                                posprzataj()
                                return web.json_response(
                                    {"ok": False, "blad": "Przekroczono limit rozmiaru (100 MB)."},
                                    status=413,
                                )
                            fh.write(chunk)

                    wpis: dict[str, Any] = {
                        "nazwa": nazwa_wysw,
                        "mime": mime,
                        "sciezka": str(sciezka),
                    }
                    if czy_plik_audio(nazwa_wysw, mime):
                        wpis["audio"] = True
                    pliki.append(wpis)

                else:
                    # Pomijamy nieznane pola, ale pilnujemy limitu bajtów.
                    while True:
                        chunk = await part.read_chunk(ROZMIAR_BUFORA)
                        if not chunk:
                            break
                        suma_bajtow += len(chunk)
                        if suma_bajtow > limit_bajtow:
                            posprzataj()
                            return web.json_response(
                                {"ok": False, "blad": "Przekroczono limit rozmiaru zgłoszenia."},
                                status=413,
                            )

            tekst = "\n".join(t for t in tekst_czesci if t).strip()
            if len(tekst) > limit_tekstu:
                posprzataj()
                return web.json_response(
                    {"ok": False, "blad": f"Tekst przekracza limit {limit_tekstu} znaków."},
                    status=400,
                )
            if not tekst and not pliki:
                posprzataj()
                return web.json_response(
                    {"ok": False, "blad": "Puste zgłoszenie (brak tekstu i plików)."},
                    status=400,
                )

            zgl_id = self.kolejka.dodaj(
                tekst=tekst,
                zrodlo="app",
                discord_msg_id=msg_id,
                pliki=pliki,
            )
            if zgl_id is None:
                posprzataj()
                return web.json_response({"ok": True, "powtorka": True})

        except BaseException:
            posprzataj()
            raise

        self._wywolaj_callback(zgl_id)
        return web.json_response({"ok": True, "id": zgl_id})

    def zbuduj_aplikacje(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/zdrowie", self._zdrowie)
        app.router.add_get("/apk", self._apk)
        app.router.add_post("/zgloszenie", self._zgloszenie)
        return app

    async def uruchom(self) -> bool:
        """Startuje serwer na localhost:<port>. Zwraca False, jeśli brak SKRZYNKA_TS_LOGIN."""
        if not self.cfg.ts_login.strip():
            log.info("Brak SKRZYNKA_TS_LOGIN — serwer HTTP Skrzynki nie zostaje uruchomiony.")
            return False

        app = self.zbuduj_aplikacje()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host="localhost", port=self.cfg.port)
        await self._site.start()
        log.info("Serwer HTTP Skrzynki nasłuchuje na http://localhost:%d", self.cfg.port)
        return True

    async def zatrzymaj(self) -> None:
        for task in list(self._zadania):
            task.cancel()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
