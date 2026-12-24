"""Przesyłki z telefonu na laptop i PC: trasy /komputery w serwerze Skrzynki."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aiohttp import web

from .cele import STREFA

CELE = ("laptop", "pc")
LIMIT_BAJTOW = 100 * 1024 * 1024  # 100 MB na jedną przesyłkę
LIMIT_MAGAZYNU = 500 * 1024 * 1024  # 500 MB łącznie na wszystkie przesyłki
LIMIT_TEKSTU = 20_000
MAX_PLIKOW = 10
ROZMIAR_BUFORA = 64 * 1024
WYGASA_NIEODEBRANE = timedelta(days=7)
WYGASA_ODEBRANE = timedelta(days=1)  # tyle wystarcza, by powtórka nie zdublowała przesyłki

_META = "meta.json"
_NAGL_JSON = {"Cache-Control": "no-store"}


class _Odrzucone(Exception):
    """Przerywa przyjmowanie przesyłki z gotową odpowiedzią błędu."""

    def __init__(self, resp: web.Response) -> None:
        super().__init__()
        self.resp = resp


def _blad(komunikat: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "blad": komunikat}, status=status, headers=_NAGL_JSON)


def _tekst_za_dlugi() -> _Odrzucone:
    return _Odrzucone(_blad(f"Tekst przekracza limit {LIMIT_TEKSTU} znaków."))


def _uuid_lub_none(raw: str) -> str | None:
    try:
        return str(uuid.UUID((raw or "").strip()))
    except ValueError:
        return None


def _data(wartosc: Any) -> datetime | None:
    if not isinstance(wartosc, str):
        return None
    try:
        return datetime.fromisoformat(wartosc)
    except ValueError:
        return None


def _zapisz_json(sciezka: Path, dane: dict[str, Any]) -> None:
    tmp = sciezka.with_name(sciezka.name + ".tmp")
    tmp.write_text(json.dumps(dane, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, sciezka)


def _wczytaj_meta(katalog: Path) -> dict[str, Any] | None:
    try:
        dane = json.loads((katalog / _META).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return dane if isinstance(dane, dict) else None


async def _kawalki(part: Any) -> AsyncIterator[bytes]:
    while True:
        chunk = await part.read_chunk(ROZMIAR_BUFORA)
        if not chunk:
            return
        yield chunk


def _nazwy_bezpieczne(oryg: str) -> tuple[str, str]:
    # Import leniwy: serwer.py importuje ten moduł, więc na poziomie modułu powstałby cykl.
    from .serwer import bezpieczna_nazwa_dysku, bezpieczna_nazwa_wyswietlana

    return bezpieczna_nazwa_wyswietlana(oryg), bezpieczna_nazwa_dysku(oryg)


class Komputery:
    """Magazyn przesyłek dla celów laptop i pc, rejestrowany w aplikacji aiohttp SerwerHTTP."""

    def __init__(
        self,
        cfg: Any,
        autoryzacja_ok: Callable[[web.Request], bool],
        *,
        teraz_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.cfg = cfg
        self._autoryzacja_ok = autoryzacja_ok
        self._teraz_fn = teraz_fn or (lambda: datetime.now(STREFA))
        self._ostatnio: dict[str, datetime] = {}
        self._blokady: dict[str, asyncio.Lock] = {}

    @property
    def _korzen(self) -> Path:
        return Path(self.cfg.pliki_dir).parent / "komputery"

    def _katalog(self, cel: str) -> Path:
        return self._korzen / cel

    def zarejestruj(self, app: web.Application) -> None:
        app.router.add_get("/komputery", self._stan)
        app.router.add_post("/komputery/{cel}", self._wyslij)
        app.router.add_get("/komputery/{cel}/oczekujace", self._oczekujace)
        app.router.add_get(r"/komputery/{cel}/{id}/plik/{nr:\d+}", self._plik)
        app.router.add_delete("/komputery/{cel}/{id}", self._potwierdz)

    def _sprawdz(self, request: web.Request, zapis: bool) -> web.Response | None:
        if not self._autoryzacja_ok(request):
            return _blad("Brak uprawnień.", 403)
        if zapis and request.headers.get("X-Skrzynka", "").strip() != "1":
            return _blad("Brak wymaganego nagłówka X-Skrzynka.", 403)
        return None

    def _cel(self, request: web.Request) -> str | None:
        cel = request.match_info.get("cel", "")
        return cel if cel in CELE else None

    def _zajete_bajty(self) -> int:
        suma = 0
        for katalog, _podkatalogi, pliki in os.walk(self._korzen):
            for nazwa in pliki:
                try:
                    suma += os.path.getsize(os.path.join(katalog, nazwa))
                except OSError:
                    pass
        return suma

    def _znajdz(self, cel: str, uid: str) -> tuple[Path, dict[str, Any]] | None:
        katalog = self._katalog(cel) / uid
        meta = _wczytaj_meta(katalog) if katalog.is_dir() else None
        return (katalog, meta) if meta is not None else None

    def _przesylki(self, cel: str) -> list[dict[str, Any]]:
        katalog_cel = self._katalog(cel)
        if not katalog_cel.is_dir():
            return []
        wynik: list[dict[str, Any]] = []
        for katalog in katalog_cel.iterdir():
            if not katalog.is_dir() or katalog.name.startswith("."):
                continue
            meta = _wczytaj_meta(katalog)
            if meta is None or meta.get("odebrano"):
                continue
            wynik.append(meta)
        wynik.sort(key=lambda m: str(m.get("czas", "")))
        return wynik

    def _sprzataj(self) -> None:
        teraz = self._teraz_fn()
        for cel in CELE:
            katalog_cel = self._katalog(cel)
            if not katalog_cel.is_dir():
                continue
            for katalog in katalog_cel.iterdir():
                if not katalog.is_dir():
                    continue
                if katalog.name.startswith("."):
                    # Pozostałość po przerwanym wysyłaniu (np. restart w trakcie).
                    if teraz.timestamp() - katalog.stat().st_mtime > WYGASA_ODEBRANE.total_seconds():
                        shutil.rmtree(katalog, ignore_errors=True)
                    continue
                meta = _wczytaj_meta(katalog)
                if meta is None:
                    continue
                odebrano = _data(meta.get("odebrano"))
                if odebrano is not None:
                    wygasla = teraz - odebrano > WYGASA_ODEBRANE
                else:
                    czas = _data(meta.get("czas"))
                    wygasla = czas is not None and teraz - czas > WYGASA_NIEODEBRANE
                if wygasla:
                    shutil.rmtree(katalog, ignore_errors=True)

    async def _stan(self, request: web.Request) -> web.Response:
        blad = self._sprawdz(request, zapis=False)
        if blad is not None:
            return blad
        self._sprzataj()
        teraz = self._teraz_fn()
        cele: dict[str, dict[str, Any]] = {}
        for cel in CELE:
            ostatnio = self._ostatnio.get(cel)
            cele[cel] = {
                "widziany_s_temu": int((teraz - ostatnio).total_seconds()) if ostatnio is not None else None,
                "oczekuje": len(self._przesylki(cel)),
            }
        return web.json_response({"ok": True, "cele": cele}, headers=_NAGL_JSON)

    async def _oczekujace(self, request: web.Request) -> web.Response:
        blad = self._sprawdz(request, zapis=False)
        if blad is not None:
            return blad
        cel = self._cel(request)
        if cel is None:
            return _blad("Nieznany cel (dozwolone: laptop, pc).", 404)
        self._sprzataj()
        self._ostatnio[cel] = self._teraz_fn()
        przesylki = [
            {
                "id": m.get("id"),
                "czas": m.get("czas"),
                "tekst": m.get("tekst", ""),
                "pliki": [{"nr": p["nr"], "nazwa": p["nazwa"], "rozmiar": p["rozmiar"]} for p in m.get("pliki", [])],
            }
            for m in self._przesylki(cel)
        ]
        return web.json_response({"ok": True, "przesylki": przesylki}, headers=_NAGL_JSON)

    async def _plik(self, request: web.Request) -> web.StreamResponse:
        blad = self._sprawdz(request, zapis=False)
        if blad is not None:
            return blad
        cel = self._cel(request)
        if cel is None:
            return _blad("Nieznany cel (dozwolone: laptop, pc).", 404)
        uid = _uuid_lub_none(request.match_info.get("id", ""))
        if uid is None:
            return _blad("Nieprawidłowy identyfikator przesyłki.")
        znaleziono = self._znajdz(cel, uid)
        if znaleziono is None or znaleziono[1].get("odebrano"):
            return _blad("Przesyłka nie istnieje.", 404)
        katalog, meta = znaleziono
        nr = int(request.match_info["nr"])
        wpis = next((p for p in meta.get("pliki", []) if p.get("nr") == nr), None)
        sciezka = katalog / wpis["dysk"] if wpis is not None else None
        if sciezka is None or not sciezka.is_file():
            return _blad("Plik nie istnieje.", 404)
        resp = web.FileResponse(
            sciezka,
            headers={
                "Content-Disposition": f'attachment; filename="{wpis["dysk"]}"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
        resp.content_type = "application/octet-stream"
        return resp

    async def _potwierdz(self, request: web.Request) -> web.Response:
        blad = self._sprawdz(request, zapis=True)
        if blad is not None:
            return blad
        cel = self._cel(request)
        if cel is None:
            return _blad("Nieznany cel (dozwolone: laptop, pc).", 404)
        uid = _uuid_lub_none(request.match_info.get("id", ""))
        if uid is None:
            return _blad("Nieprawidłowy identyfikator przesyłki.")
        znaleziono = self._znajdz(cel, uid)
        if znaleziono is None:
            return _blad("Przesyłka nie istnieje.", 404)
        katalog, meta = znaleziono
        if not meta.get("odebrano"):
            meta["odebrano"] = self._teraz_fn().isoformat(timespec="seconds")
            _zapisz_json(katalog / _META, meta)
            for plik in katalog.iterdir():
                if plik.name != _META and plik.is_file():
                    plik.unlink()
        return web.json_response({"ok": True}, headers=_NAGL_JSON)

    async def _wyslij(self, request: web.Request) -> web.Response:
        blad = self._sprawdz(request, zapis=True)
        if blad is not None:
            return blad
        cel = self._cel(request)
        if cel is None:
            return _blad("Nieznany cel (dozwolone: laptop, pc).", 404)
        uid = _uuid_lub_none(request.headers.get("X-Zgloszenie-Id", ""))
        if uid is None:
            return _blad("Nieprawidłowy lub brakujący nagłówek X-Zgloszenie-Id (UUID).")
        lock = self._blokady.setdefault(uid, asyncio.Lock())
        try:
            async with lock:
                return await self._przyjmij(request, cel, uid)
        finally:
            if not lock.locked() and self._blokady.get(uid) is lock:
                self._blokady.pop(uid, None)

    async def _przyjmij(self, request: web.Request, cel: str, uid: str) -> web.Response:
        self._sprzataj()
        katalog_cel = self._katalog(cel)
        gotowa = katalog_cel / uid
        if gotowa.exists():
            return web.json_response({"ok": True, "powtorka": True}, headers=_NAGL_JSON)
        try:
            reader = await request.multipart()
        except (ValueError, AssertionError, KeyError):
            return _blad("Oczekiwano żądania multipart/form-data.")

        # Przesyłka pojawia się w magazynie dopiero po pełnym odebraniu (zmiana nazwy katalogu).
        tmp = katalog_cel / f".{uid}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            meta = await self._odbierz_czesci(reader, tmp, uid, cel)
            _zapisz_json(tmp / _META, meta)
            os.replace(tmp, gotowa)
        except _Odrzucone as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            return exc.resp
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        return web.json_response({"ok": True, "id": uid}, headers=_NAGL_JSON)

    async def _odbierz_czesci(self, reader: Any, tmp: Path, uid: str, cel: str) -> dict[str, Any]:
        wolne = LIMIT_MAGAZYNU - self._zajete_bajty()
        suma = 0

        def dolicz(rozmiar: int) -> None:
            nonlocal suma
            suma += rozmiar
            if suma > LIMIT_BAJTOW:
                raise _Odrzucone(_blad("Przekroczono limit rozmiaru (100 MB).", 413))
            if suma > wolne:
                raise _Odrzucone(
                    _blad("Brak miejsca w magazynie komputerów (limit 500 MB). Odbierz oczekujące przesyłki.", 507)
                )

        tekst_czesci: list[str] = []
        pliki: list[dict[str, Any]] = []
        while True:
            part = await reader.next()
            if part is None:
                break
            nazwa_pola = part.name or ""
            if nazwa_pola == "tekst":
                bufor = bytearray()
                async for kawalek in _kawalki(part):
                    dolicz(len(kawalek))
                    bufor.extend(kawalek)
                    if len(bufor) > LIMIT_TEKSTU * 4 + 4096:
                        raise _tekst_za_dlugi()
                try:
                    tekst_czesci.append(bufor.decode("utf-8"))
                except UnicodeDecodeError:
                    raise _Odrzucone(_blad("Nieprawidłowe kodowanie UTF-8 w polu tekst.")) from None
            elif nazwa_pola == "plik":
                if len(pliki) >= MAX_PLIKOW:
                    raise _Odrzucone(_blad(f"Przekroczono limit liczby plików ({MAX_PLIKOW})."))
                nr = len(pliki)
                nazwa, dysk = _nazwy_bezpieczne(part.filename or f"plik_{nr}")
                dysk = f"{nr}_{dysk}"
                rozmiar = 0
                with (tmp / dysk).open("wb") as fh:
                    async for kawalek in _kawalki(part):
                        dolicz(len(kawalek))
                        rozmiar += len(kawalek)
                        fh.write(kawalek)
                pliki.append({"nr": nr, "nazwa": nazwa, "rozmiar": rozmiar, "dysk": dysk})
            else:
                # Nieznane pola pomijamy, ale liczymy ich bajty do limitów.
                async for kawalek in _kawalki(part):
                    dolicz(len(kawalek))

        tekst = "\n".join(t for t in tekst_czesci if t).strip()
        if len(tekst) > LIMIT_TEKSTU:
            raise _tekst_za_dlugi()
        if not tekst and not pliki:
            raise _Odrzucone(_blad("Puste zgłoszenie (brak tekstu i plików)."))
        return {
            "id": uid,
            "cel": cel,
            "czas": self._teraz_fn().isoformat(timespec="seconds"),
            "tekst": tekst,
            "pliki": pliki,
            "odebrano": None,
        }
