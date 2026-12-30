"""Lokalny serwer HTTP (aiohttp.web) przyjmujący zgłoszenia z aplikacji Android przez Tailscale."""

from __future__ import annotations

import asyncio
import hmac
import inspect
import json
import logging
import re
import shutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from .dom import Dom, aplikacja_panelu
from .ekrany import Ekrany
from .komputery import Komputery
from .kolejka import Kolejka
from .okazje import Okazje

log = logging.getLogger(__name__)

LIMIT_BAJTOW_DOMYSLNY = 100 * 1024 * 1024  # 100 MB
LIMIT_TEKSTU_DOMYSLNY = 20_000
MAX_PLIKOW_DOMYSLNY = 10
ROZMIAR_BUFORA = 64 * 1024  # 64 KB — zapis strumieniowy przy małym RAM-ie RPi

AUDIO_ROZSZ = frozenset({".ogg", ".mp3", ".wav", ".m4a", ".webm", ".opus", ".flac", ".aac"})
_BEZPIECZNA_NAZWA_RE = re.compile(r"[^A-Za-z0-9._-]+")
_ZNAKI_KONTROLNE_RE = re.compile(r"[\x00-\x1f\x7f]+")

PANEL_TIMEOUT_S = 8.0
PANEL_AKCJA_TIMEOUT_S = 15.0
DOZWOLONE_POLA_DASH = ("serwer", "malinka", "pogoda", "kuma", "todo")
AKCJE_SERWERA = frozenset({"wake", "sleep", "reboot"})
_START_HTML_PATH = Path(__file__).with_name("start.html")


@dataclass
class KonfigSerwera:
    ts_login: str = ""
    pc_url: str = ""  # proxy budzące PC do grania; do nauki na mocniejszej karcie
    pc_klucz: str = ""
    pc_model: str = "qwen4"
    port: int = 8088
    pliki_dir: Path = Path("data/pliki")
    apk_path: Path = Path("data/skrzynka.apk")
    kafelki_path: Path = Path("data/kafelki.json")
    panel_url: str = ""
    panel_token: str = ""
    nc_url: str = ""
    nc_user: str = ""
    nc_pass: str = ""
    notatki_foldery: str = ""  # foldery po przecinku; pusta wartość = domyślne z ekrany.py
    pamiec_url: str = ""
    pamiec_token: str = ""
    ollama_url: str = ""
    ollama_model: str = "qwen3.5:4b"
    limit_bajtow: int = LIMIT_BAJTOW_DOMYSLNY
    limit_tekstu: int = LIMIT_TEKSTU_DOMYSLNY
    max_plikow: int = MAX_PLIKOW_DOMYSLNY
    dom_host: str = ""  # adres malinki w sieci domowej; pusty = dostęp tylko przez Tailscale
    dom_port: int = 8450
    dom_port_panelu: int = 8451


def _url_dozwolony(url: str) -> bool:
    """Akceptuje wyłącznie poprawne adresy http:// lub https:// z niepustym hostem."""
    if not url or _ZNAKI_KONTROLNE_RE.search(url):
        return False
    parsed = urlsplit(url)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def wczytaj_kafelki(sciezka: Path) -> list[dict[str, str]]:
    """Wczytuje i filtruje listę kafelków usług z pliku JSON; brak lub błąd pliku = pusta lista."""
    try:
        surowy = Path(sciezka).read_text(encoding="utf-8")
        dane = json.loads(surowy)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []

    if not isinstance(dane, list):
        return []

    wynik: list[dict[str, str]] = []
    for elem in dane:
        if not isinstance(elem, dict):
            continue
        nazwa_raw = elem.get("nazwa")
        url_raw = elem.get("url")
        ikona_raw = elem.get("ikona", "")
        if not isinstance(nazwa_raw, str) or not isinstance(url_raw, str):
            continue
        nazwa = _ZNAKI_KONTROLNE_RE.sub("", nazwa_raw).strip()
        url = url_raw.strip()
        if not nazwa or not _url_dozwolony(url):
            continue
        ikona = _ZNAKI_KONTROLNE_RE.sub("", ikona_raw).strip() if isinstance(ikona_raw, str) else ""
        wynik.append(
            {
                "nazwa": nazwa[:80],
                "url": url,
                "ikona": ikona[:16],
            }
        )
    return wynik


def bezpieczna_nazwa_wyswietlana(nazwa: str) -> str:
    """Wyciąga samą nazwę pliku bez ścieżki, nawigacji katalogów i znaków kontrolnych."""
    # Nazwa spoza UTF-8 przychodzi z surogatami, których nie da się zapisać do pliku ani JSON-a.
    nazwa = (nazwa or "").encode("utf-8", "replace").decode("utf-8")
    czysty = _ZNAKI_KONTROLNE_RE.sub("", nazwa)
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
        session: aiohttp.ClientSession | None = None,
        powiadom_okazje: Callable[[str], Awaitable[Any]] | None = None,
        powiadom_nauke: Callable[[str, bool], Awaitable[Any]] | None = None,
    ) -> None:
        self.kolejka = kolejka
        self.cfg = cfg
        self.on_zgloszenie = on_zgloszenie
        self._zewnetrzna_sesja = session
        self._wlasna_sesja: aiohttp.ClientSession | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._blokady_uuid: dict[str, asyncio.Lock] = {}
        self._zadania: set[asyncio.Task[Any]] = set()
        self.dom: Dom | None = None
        self._runner_panelu: web.AppRunner | None = None
        self.ekrany = Ekrany(
            cfg=cfg,
            autoryzacja_ok=self._autoryzacja_ok,
            pobierz_sesje=self._pobierz_sesje,
        )
        self.ekrany.powiadom = powiadom_nauke
        self.komputery = Komputery(cfg=cfg, autoryzacja_ok=self._autoryzacja_ok)
        self.okazje = Okazje(
            cfg,
            self._autoryzacja_ok,
            self._pobierz_sesje,
            powiadom=powiadom_okazje,
        )

    def _pobierz_sesje(self) -> aiohttp.ClientSession:
        if self._zewnetrzna_sesja is not None and not self._zewnetrzna_sesja.closed:
            return self._zewnetrzna_sesja
        if self._wlasna_sesja is None or self._wlasna_sesja.closed:
            self._wlasna_sesja = aiohttp.ClientSession()
        return self._wlasna_sesja

    async def _zamknij_wlasna_sesje(self) -> None:
        if self._wlasna_sesja is not None and not self._wlasna_sesja.closed:
            await self._wlasna_sesja.close()
        self._wlasna_sesja = None

    def _autoryzacja_ok(self, request: web.Request) -> bool:
        # request.secure = połączenie TLS prosto do nas, czyli port domowy (tailscale serve mówi po HTTP).
        if request.secure:
            return self.dom is not None and self.dom.klucz_ok(request)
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

    async def _dom_konfiguracja(self, request: web.Request) -> web.Response:
        """Dane do połączenia domowego - wydawane wyłącznie przez Tailscale."""
        if request.secure or not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        if self.dom is None:
            return web.json_response({"ok": False, "blad": "Dostęp domowy wyłączony."}, status=404)
        host = self.cfg.dom_host
        return web.json_response(
            {
                "ok": True,
                "url": f"https://{host}:{self.cfg.dom_port}",
                "port_panelu": self.cfg.dom_port_panelu,
                "odcisk": self.dom.odcisk,
                "klucz": self.dom.klucz,
            },
            headers={"Cache-Control": "no-store"},
        )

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

    async def _start(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)
        try:
            html = _START_HTML_PATH.read_text(encoding="utf-8")
        except OSError:
            return web.json_response({"ok": False, "blad": "Brak pliku strony startowej."}, status=500)
        return web.Response(
            text=html,
            content_type="text/html",
            charset="utf-8",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    async def _start_stan(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)

        kafelki = wczytaj_kafelki(Path(self.cfg.kafelki_path))
        panel_url = self.cfg.panel_url.strip().rstrip("/")
        panel_ok = False
        dane: dict[str, Any] = {}

        if panel_url:
            sesja = self._pobierz_sesje()
            timeout = aiohttp.ClientTimeout(total=PANEL_TIMEOUT_S)
            try:
                async with sesja.get(f"{panel_url}/api/dash", timeout=timeout) as resp:
                    if resp.status == 200:
                        surowe = await resp.json(content_type=None)
                        if isinstance(surowe, dict):
                            dane = {k: surowe.get(k) for k in DOZWOLONE_POLA_DASH}
                            panel_ok = True
            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, ValueError, OSError) as exc:
                log.warning("Nie udało się pobrać /api/dash z panelu: %s", exc)

        return web.json_response(
            {
                "ok": True,
                "panel_ok": panel_ok,
                "dane": dane,
                "kafelki": kafelki,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def _start_serwer_akcja(self, request: web.Request) -> web.Response:
        if not self._autoryzacja_ok(request):
            return web.json_response({"ok": False, "blad": "Brak uprawnień."}, status=403)

        if request.headers.get("X-Skrzynka", "").strip() != "1":
            return web.json_response(
                {"ok": False, "blad": "Brak wymaganego nagłówka X-Skrzynka."},
                status=403,
            )

        akcja = request.match_info.get("akcja", "").strip()
        if akcja not in AKCJE_SERWERA:
            return web.json_response({"ok": False, "blad": "Nieznana akcja."}, status=404)

        panel_url = self.cfg.panel_url.strip().rstrip("/")
        if not panel_url:
            return web.json_response(
                {"ok": False, "blad": "Brak konfiguracji adresu panelu."},
                status=502,
            )

        headers: dict[str, str] = {"Content-Type": "application/json"}
        token = self.cfg.panel_token.strip()
        if token:
            headers["X-Panel-Token"] = token

        sesja = self._pobierz_sesje()
        timeout = aiohttp.ClientTimeout(total=PANEL_AKCJA_TIMEOUT_S)
        try:
            async with sesja.post(
                f"{panel_url}/api/serwer/{akcja}",
                data=b"{}",
                headers=headers,
                timeout=timeout,
            ) as resp:
                odp_json: dict[str, Any] | None = None
                try:
                    parsowane = await resp.json(content_type=None)
                    if isinstance(parsowane, dict):
                        odp_json = parsowane
                except ValueError:
                    odp_json = None

                if 200 <= resp.status < 300:
                    msg = str(odp_json.get("msg") or "") if odp_json else ""
                    return web.json_response({"ok": True, "msg": msg})

                blad_panelu = ""
                if odp_json:
                    blad_panelu = str(odp_json.get("error") or odp_json.get("blad") or "").strip()
                komunikat = blad_panelu or f"Panel odpowiedział błędem HTTP {resp.status}."
                return web.json_response({"ok": False, "blad": komunikat}, status=502)
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
            log.warning("Błąd wywołania akcji serwera %s w panelu: %s", akcja, exc)
            return web.json_response({"ok": False, "blad": "Panel nie odpowiada."}, status=502)

    def zbuduj_aplikacje(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/zdrowie", self._zdrowie)
        app.router.add_get("/apk", self._apk)
        app.router.add_get("/dom", self._dom_konfiguracja)
        app.router.add_post("/zgloszenie", self._zgloszenie)
        app.router.add_get("/start", self._start)
        app.router.add_get("/start/stan", self._start_stan)
        app.router.add_post("/start/serwer/{akcja}", self._start_serwer_akcja)
        self.ekrany.zarejestruj(app)
        self.komputery.zarejestruj(app)
        self.okazje.zarejestruj(app)

        async def _posprzataj(_app: web.Application) -> None:
            await self.okazje.zatrzymaj()
            await self._zamknij_wlasna_sesje()

        app.on_cleanup.append(_posprzataj)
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
        self.okazje.uruchom()
        self.ekrany.nauka.wznow()
        log.info("Serwer HTTP Skrzynki nasłuchuje na http://localhost:%d", self.cfg.port)
        try:
            await self._uruchom_dom()
        except Exception as exc:  # brak openssl albo zajęty port nie może położyć dostępu przez Tailscale
            self.dom = None
            log.error("Nie udało się uruchomić dostępu domowego: %s", exc)
        return True

    async def _uruchom_dom(self) -> None:
        host = self.cfg.dom_host.strip()
        if not host or self._runner is None:
            return
        dom = Dom(Path(self.cfg.pliki_dir).parent / "dom")
        await asyncio.to_thread(dom.przygotuj, host)
        self.dom = dom
        await web.TCPSite(self._runner, host=host, port=self.cfg.dom_port, ssl_context=dom.ssl).start()
        panel = self.cfg.panel_url.strip()
        if panel:
            self._runner_panelu = web.AppRunner(aplikacja_panelu(dom, panel), access_log=None)
            await self._runner_panelu.setup()
            await web.TCPSite(self._runner_panelu, host=host, port=self.cfg.dom_port_panelu, ssl_context=dom.ssl).start()
        log.info("Dostęp domowy: https://%s:%d (panel :%d)", host, self.cfg.dom_port, self.cfg.dom_port_panelu)

    async def zatrzymaj(self) -> None:
        for task in list(self._zadania):
            task.cancel()
        await self.ekrany.nauka.zatrzymaj()
        await self.okazje.zatrzymaj()
        if self._runner_panelu is not None:
            await self._runner_panelu.cleanup()
            self._runner_panelu = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
        await self._zamknij_wlasna_sesje()
