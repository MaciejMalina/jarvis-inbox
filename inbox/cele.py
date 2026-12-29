"""Integracje z celami Skrzynki: Todo, Kalendarz, Nextcloud WebDAV, Paperless i Radarr."""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote_plus
from zoneinfo import ZoneInfo

import aiohttp

from .reguly import PAPERLESS_MIME, PAPERLESS_ROZSZ, czy_plik_do_paperless

STREFA = ZoneInfo("Europe/Warsaw")

_ZAKUPY_RE = re.compile(
    r"\b(?:kup(?:i[ćc])?|dokup|zakup(?:y|[óo]w|ach|ami)?|do\s+kupienia)\b",
    re.IGNORECASE,
)
_NIEBEZPIECZNE_ZNAKI_RE = re.compile(r'[/\\:*?"<>|\r\n\t]+')
_ROZSZ_CZYSZCZENIE_RE = re.compile(r"[^A-Za-z0-9.]+")

_PAPERLESS_DUPLIKAT_NR_RE = re.compile(r"(?:\(|document )#(\d+)")

_SERIAL_RE = re.compile(
    r"(?:\bserial(?:u|em|e|i|ach|ami|om|owi|[óo]w)?\b|https?://(?:www\.|m\.)?filmweb\.pl/serial/)",
    re.IGNORECASE,
)
_IMDB_LINK_RE = re.compile(
    r"https?://(?:www\.|m\.)?imdb\.com/(?:[a-z]{2}/)?title/(tt\d+)",
    re.IGNORECASE,
)
_FILMWEB_FILM_RE = re.compile(
    r"https?://(?:www\.|m\.)?filmweb\.pl/film/([^/?#\s]+)",
    re.IGNORECASE,
)
_FILMWEB_SLUG_ROK_RE = re.compile(r"^(.+)-((?:19|20)\d{2})-\d+$")
_FILMWEB_SLUG_ID_RE = re.compile(r"^(.+)-\d+$")
_FILM_PREFIKS_RE = re.compile(
    r"^\s*(?:(?:pobierz|[śs]ci[ąa]gnij)\s+(?:mi\s+)?(?:film\s*:?\s*)?|"
    r"film\s*:\s*|"
    r"(?:chc[ęe]\s+obejrze[ćc]|obejrze[ćc]|obejrzyj|do\s+obejrzenia\s*:?)\s+)",
    re.IGNORECASE,
)
_FILM_SUFIKS_RE = re.compile(r"\s+do\s+obejrzenia\s*$", re.IGNORECASE)
_FILM_ROK_KONIEC_RE = re.compile(r"^(.*\S)\s+\(?((?:19|20)\d{2})\)?$")


class BladCofania(Exception):
    """Błąd oznaczający, że elementu nie udało się automatycznie cofnąć (np. trzeba usunąć ręcznie)."""


class BladTrwaly(Exception):
    """Błąd trwały (np. odrzucenie pliku przez Paperless) — nie ponawiamy automatycznie."""


@dataclass
class KonfigCelow:
    todo_url: str = ""
    panel_url: str = ""
    nc_url: str = ""
    nc_user: str = ""
    nc_pass: str = ""
    paperless_url: str = ""
    paperless_token: str = ""
    paperless_timeout: float = 180.0
    paperless_interwal: float = 2.0
    radarr_url: str = ""
    radarr_key: str = ""
    radarr_profil: str = ""
    pamiec_url: str = ""
    pamiec_token: str = ""


def _cfg_get(cfg: Any, klucz: str, domyslna: Any = "") -> Any:
    if isinstance(cfg, dict):
        val = cfg.get(klucz, domyslna)
    else:
        val = getattr(cfg, klucz, domyslna)
    return domyslna if val is None else val


def bezpieczny_tytul(tytul: str, limit: int = 80, zapasowy: str = "notatka") -> str:
    """Tworzy bezpieczną nazwę pliku dla Nextclouda."""
    czysty = _NIEBEZPIECZNE_ZNAKI_RE.sub(" ", tytul or "")
    czysty = re.sub(r"\s+", " ", czysty).strip(" .")
    czysty = czysty[:limit].strip(" .")
    return czysty or zapasowy


def czy_serial(tekst: str) -> bool:
    """Rozpoznaje zgłoszenia dotyczące seriali (zostają jako 'pozniej', bez Radarra)."""
    return bool(_SERIAL_RE.search(tekst or ""))


def wyciagnij_haslo_filmu(tekst: str) -> tuple[str | None, int | None]:
    """Wyciąga zapytanie dla Radarra i opcjonalny rok z linku IMDb/Filmweb lub tekstu."""
    raw = (tekst or "").strip()
    if not raw:
        return None, None

    # Link ma pierwszeństwo przed tekstem (np. udostępnienie z apki IMDb/Filmweb).
    m_imdb = _IMDB_LINK_RE.search(raw)
    if m_imdb:
        return f"imdb:{m_imdb.group(1)}", None

    m_fw = _FILMWEB_FILM_RE.search(raw)
    if m_fw:
        slug = m_fw.group(1).rstrip("/")
        m_rok = _FILMWEB_SLUG_ROK_RE.match(slug)
        if m_rok:
            tytul = unquote_plus(m_rok.group(1)).strip()
            return (tytul or None), int(m_rok.group(2))
        m_id = _FILMWEB_SLUG_ID_RE.match(slug)
        if m_id:
            tytul = unquote_plus(m_id.group(1)).strip()
            return (tytul or None), None
        tytul = unquote_plus(slug).strip()
        return (tytul or None), None

    czysty = re.sub(r"\s+", " ", raw).strip()
    czysty = _FILM_PREFIKS_RE.sub("", czysty)
    czysty = _FILM_SUFIKS_RE.sub("", czysty)
    czysty = czysty.strip(" \t\r\n\"'„”«»:-–—")
    if not czysty:
        return None, None

    rok: int | None = None
    m_r = _FILM_ROK_KONIEC_RE.match(czysty)
    if m_r:
        czysty = m_r.group(1).strip()
        rok = int(m_r.group(2))

    return (czysty or None), rok


def _czy_zakupy(tekst: str, tytul: str) -> bool:
    return bool(_ZAKUPY_RE.search(tekst) or _ZAKUPY_RE.search(tytul))


def _zawiera_date(obiekt: Any, data: str) -> bool:
    """Sprawdza rekurencyjnie, czy w wartościach obiektu JSON występuje szukana data."""
    if isinstance(obiekt, str):
        return data in obiekt
    if isinstance(obiekt, dict):
        return any(_zawiera_date(v, data) for v in obiekt.values())
    if isinstance(obiekt, list):
        return any(_zawiera_date(x, data) for x in obiekt)
    return False


def _znajdz_wydarzenia_kalendarza(
    dane: Any,
    tytul: str,
    data: str,
    sciezka_kluczy: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Szuka rekurencyjnie w JSON słowników z kluczami 'id' i 'tytul' pasujących do tytułu i daty."""
    cel_tytul = tytul.strip().casefold()
    trafienia: list[dict[str, Any]] = []

    if isinstance(dane, dict):
        if "id" in dane and "tytul" in dane and isinstance(dane["tytul"], str):
            if dane["tytul"].strip().casefold() == cel_tytul:
                data_pasuje = (
                    not data
                    or _zawiera_date(dane, data)
                    or any(data in k for k in sciezka_kluczy)
                )
                if data_pasuje:
                    trafienia.append({"id": dane["id"], "tytul": dane["tytul"]})
        for k, v in dane.items():
            if isinstance(v, (dict, list)):
                trafienia.extend(
                    _znajdz_wydarzenia_kalendarza(v, tytul, data, sciezka_kluczy + (str(k),))
                )
    elif isinstance(dane, list):
        for elem in dane:
            if isinstance(elem, (dict, list)):
                trafienia.extend(_znajdz_wydarzenia_kalendarza(elem, tytul, data, sciezka_kluczy))

    return trafienia


class Cele:
    """Obsługuje zapisywanie i cofanie zgłoszeń w Todo, Kalendarzu, Nextcloudzie, Paperlessie i Radarrze."""

    def __init__(self, session: aiohttp.ClientSession, cfg: KonfigCelow | dict[str, Any]) -> None:
        self.session = session
        self.todo_url = str(_cfg_get(cfg, "todo_url", "")).rstrip("/")
        self.panel_url = str(_cfg_get(cfg, "panel_url", "")).rstrip("/")
        self.nc_url = str(_cfg_get(cfg, "nc_url", "")).rstrip("/")
        self.nc_user = str(_cfg_get(cfg, "nc_user", ""))
        self.nc_pass = str(_cfg_get(cfg, "nc_pass", ""))
        self.paperless_url = str(_cfg_get(cfg, "paperless_url", "")).rstrip("/")
        self.paperless_token = str(_cfg_get(cfg, "paperless_token", ""))
        self.paperless_timeout = float(_cfg_get(cfg, "paperless_timeout", 180.0))
        self.paperless_interwal = float(_cfg_get(cfg, "paperless_interwal", 2.0))
        self.radarr_url = str(_cfg_get(cfg, "radarr_url", "")).rstrip("/")
        self.radarr_key = str(_cfg_get(cfg, "radarr_key", ""))
        self.radarr_profil = str(_cfg_get(cfg, "radarr_profil", "")).strip()
        self.pamiec_url = str(_cfg_get(cfg, "pamiec_url", "")).rstrip("/")
        self.pamiec_token = str(_cfg_get(cfg, "pamiec_token", "")).strip()

    def ma_nextcloud(self) -> bool:
        return bool(self.nc_url and self.nc_user)

    def ma_paperless(self) -> bool:
        return bool(self.paperless_url and self.paperless_token)

    def ma_radarr(self) -> bool:
        return bool(self.radarr_url and self.radarr_key)

    def ma_pamiec(self) -> bool:
        return bool(self.pamiec_url and self.pamiec_token)

    def _paperless_headers(self) -> dict[str, str]:
        # v9: stary format /api/tasks/ także na Paperless 3
        return {"Authorization": f"Token {self.paperless_token}", "Accept": "application/json; version=9"}

    def _radarr_headers(self) -> dict[str, str]:
        return {"X-Api-Key": self.radarr_key}

    def _nc_katalog_url(self) -> str:
        return f"{self.nc_url}/remote.php/dav/files/{quote(self.nc_user, safe='')}/Skrzynka"

    async def _zapewnij_katalog_nc(self, timeout: aiohttp.ClientTimeout) -> tuple[str, aiohttp.BasicAuth]:
        if not self.ma_nextcloud():
            raise RuntimeError("Brak konfiguracji Nextclouda (NC_URL / NC_USER).")
        auth = aiohttp.BasicAuth(self.nc_user, self.nc_pass)
        katalog_url = self._nc_katalog_url()
        async with self.session.request("MKCOL", katalog_url, auth=auth, timeout=timeout) as resp:
            if resp.status not in (200, 201, 204, 405):
                resp.raise_for_status()
        return katalog_url, auth

    async def dodaj_zadanie(
        self,
        tytul: str,
        termin: str | None = None,
        tekst: str = "",
    ) -> dict[str, Any]:
        lista = "zakupy" if _czy_zakupy(tekst, tytul) else ""
        payload = {"title": tytul, "due": termin, "lista": lista}
        timeout = aiohttp.ClientTimeout(total=15)
        async with self.session.post(
            f"{self.todo_url}/api/todos", json=payload, timeout=timeout
        ) as resp:
            resp.raise_for_status()
            dane = await resp.json()
        return {"cel": "todo", "id": dane["id"], "lista": lista}

    async def dodaj_kalendarz(
        self,
        tytul: str,
        termin: str | None,
        tekst: str = "",
    ) -> dict[str, Any]:
        # Zdarzenie bez daty w kategorii kalendarz traktujemy jak zadanie.
        if not termin:
            return await self.dodaj_zadanie(tytul, termin=None, tekst=tekst)

        if "T" in termin:
            data, godzina = termin.split("T", 1)
            godzina = godzina[:5]
        else:
            data, godzina = termin[:10], ""

        payload = {"tytul": tytul, "data": data, "godzina": godzina}
        timeout = aiohttp.ClientTimeout(total=15)
        async with self.session.post(
            f"{self.panel_url}/api/kalendarz", json=payload, timeout=timeout
        ) as resp:
            resp.raise_for_status()
            dane = await resp.json()
        if not dane.get("ok"):
            raise RuntimeError(dane.get("msg") or "Panel odrzucił dodanie wydarzenia.")
        return {
            "cel": "kalendarz",
            "tytul": tytul,
            "data": data,
            "godzina": godzina,
            "dodane": bool(dane.get("dodane", True)),
            "msg": str(dane.get("msg") or ""),
        }

    async def dodaj_notatke(
        self,
        tytul: str,
        tresc: str,
        teraz: datetime | None = None,
    ) -> dict[str, Any]:
        chwila = teraz or datetime.now(STREFA)
        timeout = aiohttp.ClientTimeout(total=30)
        katalog_url, auth = await self._zapewnij_katalog_nc(timeout)

        baza = f"{chwila:%Y-%m-%d %H%M%S} {bezpieczny_tytul(tytul)}"
        zawartosc = f"# {tytul}\n\n{tresc}\n" if tresc.strip() != tytul.strip() else f"{tresc}\n"

        # If-None-Match: notatka o tym samym tytule z tej samej sekundy nie nadpisuje poprzedniej
        for numer in range(1, 100):
            nazwa = f"{baza}.md" if numer == 1 else f"{baza} ({numer}).md"
            plik_url = f"{katalog_url}/{quote(nazwa, safe='')}"
            async with self.session.put(
                plik_url,
                data=zawartosc.encode("utf-8"),
                headers={"Content-Type": "text/markdown; charset=utf-8", "If-None-Match": "*"},
                auth=auth,
                timeout=timeout,
            ) as resp:
                if resp.status == 412:
                    continue
                if resp.status not in (200, 201, 204):
                    resp.raise_for_status()
            break
        else:
            raise RuntimeError("Nextcloud: brak wolnej nazwy dla notatki")

        return {"cel": "notatka", "url": plik_url, "nazwa": nazwa}

    async def wyslij_plik_nc(
        self,
        sciezka: Path,
        nazwa: str,
        mime: str = "application/octet-stream",
        teraz: datetime | None = None,
        uzyte_nazwy: set[str] | None = None,
    ) -> dict[str, str]:
        """Wysyła pojedynczy plik strumieniowo z dysku do folderu Skrzynka w Nextcloudzie."""
        chwila = teraz or datetime.now(STREFA)
        timeout = aiohttp.ClientTimeout(total=300)
        katalog_url, auth = await self._zapewnij_katalog_nc(timeout)

        p = Path(nazwa or "plik")
        rdzen = bezpieczny_tytul(p.stem, limit=80, zapasowy="plik")
        rozsz = _ROZSZ_CZYSZCZENIE_RE.sub("", p.suffix)[:16]
        if rozsz and not rozsz.startswith("."):
            rozsz = ""
        baza = f"{chwila:%Y-%m-%d %H%M%S} {rdzen}"
        uzyte = uzyte_nazwy if uzyte_nazwy is not None else set()
        content_type = (mime or "application/octet-stream").split(";", 1)[0].strip() or "application/octet-stream"

        for numer in range(1, 100):
            kandydat = f"{baza}{rozsz}" if numer == 1 else f"{baza} ({numer}){rozsz}"
            if kandydat in uzyte:
                continue
            plik_url = f"{katalog_url}/{quote(kandydat, safe='')}"
            with sciezka.open("rb") as fh:
                async with self.session.put(
                    plik_url,
                    data=fh,
                    headers={
                        "Content-Type": content_type,
                        "If-None-Match": "*",
                    },
                    auth=auth,
                    timeout=timeout,
                ) as resp:
                    if resp.status == 412:
                        uzyte.add(kandydat)
                        continue
                    if resp.status not in (200, 201, 204):
                        resp.raise_for_status()
            uzyte.add(kandydat)
            return {"url": plik_url, "nazwa": kandydat}

        raise RuntimeError(f"Nie udało się dobrać unikalnej nazwy pliku w Nextcloudzie dla {nazwa}.")

    async def wyslij_tekst_obok_nc(
        self,
        tekst: str,
        nazwy_plikow: list[str] | None = None,
        teraz: datetime | None = None,
        uzyte_nazwy: set[str] | None = None,
    ) -> dict[str, str]:
        """Zapisuje tekst towarzyszący plikom jako plik .md w folderze Skrzynka."""
        chwila = teraz or datetime.now(STREFA)
        timeout = aiohttp.ClientTimeout(total=30)
        katalog_url, auth = await self._zapewnij_katalog_nc(timeout)

        rdzen = bezpieczny_tytul(tekst, limit=80, zapasowy="opis")
        baza = f"{chwila:%Y-%m-%d %H%M%S} {rdzen}"
        uzyte = uzyte_nazwy if uzyte_nazwy is not None else set()

        linie = [tekst.strip()]
        if nazwy_plikow:
            linie.append("")
            linie.append("Załączniki: " + ", ".join(nazwy_plikow))
        zawartosc = ("\n".join(linie) + "\n").encode("utf-8")

        for numer in range(1, 100):
            kandydat = f"{baza}.md" if numer == 1 else f"{baza} ({numer}).md"
            if kandydat in uzyte:
                continue
            plik_url = f"{katalog_url}/{quote(kandydat, safe='')}"
            async with self.session.put(
                plik_url,
                data=zawartosc,
                headers={
                    "Content-Type": "text/markdown; charset=utf-8",
                    "If-None-Match": "*",
                },
                auth=auth,
                timeout=timeout,
            ) as resp:
                if resp.status == 412:
                    uzyte.add(kandydat)
                    continue
                if resp.status not in (200, 201, 204):
                    resp.raise_for_status()
            uzyte.add(kandydat)
            return {"url": plik_url, "nazwa": kandydat}

        raise RuntimeError("Nie udało się dobrać unikalnej nazwy pliku .md w Nextcloudzie.")

    async def wyslij_do_paperless(
        self,
        sciezka: Path,
        nazwa: str,
        mime: str = "application/octet-stream",
        tytul: str | None = None,
    ) -> str:
        """Wysyła dokument do Paperlessa i zwraca id zadania (task_id)."""
        if not self.ma_paperless():
            raise RuntimeError("Brak konfiguracji Paperlessa (PAPERLESS_URL / PAPERLESS_TOKEN).")

        endpoint = f"{self.paperless_url}/api/documents/post_document/"
        timeout = aiohttp.ClientTimeout(total=120)
        content_type = (mime or "application/octet-stream").split(";", 1)[0].strip() or "application/octet-stream"

        with sciezka.open("rb") as fh:
            form = aiohttp.FormData()
            form.add_field("document", fh, filename=nazwa, content_type=content_type)
            if tytul:
                form.add_field("title", tytul)
            async with self.session.post(
                endpoint,
                data=form,
                headers=self._paperless_headers(),
                timeout=timeout,
            ) as resp:
                resp.raise_for_status()
                odp = await resp.json()

        if odp is not None and not isinstance(odp, str):
            raise RuntimeError(f"Paperless zwrócił nieoczekiwaną odpowiedź po wysłaniu dokumentu: {str(odp)[:200]}")
        task_id = (odp or "").strip().strip('"')
        if not task_id:
            raise RuntimeError("Paperless nie zwrócił identyfikatora zadania.")
        return task_id

    async def czekaj_na_paperless(
        self,
        task_id: str,
        timeout_s: float | None = None,
        interwal_s: float | None = None,
    ) -> dict[str, Any]:
        """Odpytuje status zadania Paperlessa do zakończenia albo upływu limitu czasu."""
        if not self.ma_paperless():
            raise RuntimeError("Brak konfiguracji Paperlessa (PAPERLESS_URL / PAPERLESS_TOKEN).")

        limit = self.paperless_timeout if timeout_s is None else float(timeout_s)
        interwal = self.paperless_interwal if interwal_s is None else float(interwal_s)
        endpoint = f"{self.paperless_url}/api/tasks/?task_id={quote(task_id, safe='')}"
        req_timeout = aiohttp.ClientTimeout(total=15)
        loop = asyncio.get_running_loop()
        koniec = loop.time() + limit

        while True:
            async with self.session.get(
                endpoint,
                headers=self._paperless_headers(),
                timeout=req_timeout,
            ) as resp:
                resp.raise_for_status()
                dane = await resp.json()

            # Pusta lista = zadanie jeszcze nie jest widoczne; inny kształt odpowiedzi to błąd.
            elem: Any = dane
            if isinstance(dane, list):
                elem = dane[0] if dane else None
                zly_format = bool(dane) and not isinstance(elem, dict)
            else:
                zly_format = not isinstance(dane, dict)
            if zly_format:
                raise RuntimeError(f"Paperless zwrócił nieoczekiwaną odpowiedź o zadaniu: {str(dane)[:200]}")

            if elem is not None:
                status = str(elem.get("status") or "").upper()
                result = str(elem.get("result") or "")
                rel = elem.get("related_document")

                if status == "SUCCESS":
                    doc_id = str(rel).strip() if rel not in (None, "") else ""
                    return {
                        "status": "success",
                        "duplikat": False,
                        "doc_id": doc_id,
                        "result": result,
                    }

                if status == "FAILURE":
                    if "duplicate" in result.lower():
                        m_nr = _PAPERLESS_DUPLIKAT_NR_RE.search(result)
                        doc_id = m_nr.group(1) if m_nr else (str(rel).strip() if rel not in (None, "") else "")
                        return {
                            "status": "duplicate",
                            "duplikat": True,
                            "doc_id": doc_id,
                            "result": result,
                        }
                    raise BladTrwaly(f"Paperless odrzucił dokument: {result or 'błąd przetwarzania'}")

            zostalo = koniec - loop.time()
            if zostalo <= 0:
                raise TimeoutError(f"Zadanie Paperlessa ({task_id}) nadal trwa.")
            await asyncio.sleep(min(interwal, zostalo))

    async def szukaj_filmu(
        self,
        haslo: str,
        rok: int | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Wyszukuje film w Radarrze i zwraca do `limit` kandydatów (pasujący rok najpierw)."""
        if not self.ma_radarr():
            raise RuntimeError("Brak konfiguracji Radarra (RADARR_URL / RADARR_KEY).")
        endpoint = f"{self.radarr_url}/api/v3/movie/lookup?term={quote(haslo, safe='')}"
        timeout = aiohttp.ClientTimeout(total=20)
        async with self.session.get(
            endpoint,
            headers=self._radarr_headers(),
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            dane = await resp.json()
        if not isinstance(dane, list):
            return []
        kandydaci = [m for m in dane if isinstance(m, dict) and m.get("tmdbId")]
        if rok is not None:
            kandydaci.sort(key=lambda m: 0 if m.get("year") == rok else 1)
        return kandydaci[:limit]

    async def _radarr_root_folder(self) -> str:
        endpoint = f"{self.radarr_url}/api/v3/rootfolder"
        timeout = aiohttp.ClientTimeout(total=15)
        async with self.session.get(
            endpoint, headers=self._radarr_headers(), timeout=timeout
        ) as resp:
            resp.raise_for_status()
            dane = await resp.json()
        if isinstance(dane, list):
            for elem in dane:
                if isinstance(elem, dict) and elem.get("path"):
                    return str(elem["path"])
        raise RuntimeError("Brak skonfigurowanego katalogu głównego (rootfolder) w Radarrze.")

    async def _radarr_quality_profile_id(self) -> int:
        if self.radarr_profil:
            try:
                return int(self.radarr_profil)
            except ValueError as exc:
                raise RuntimeError(f"Nieprawidłowa wartość RADARR_PROFIL: {self.radarr_profil!r}") from exc

        timeout = aiohttp.ClientTimeout(total=15)
        async with self.session.get(
            f"{self.radarr_url}/api/v3/movie",
            headers=self._radarr_headers(),
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            filmy = await resp.json()

        if isinstance(filmy, list):
            licznik: Counter[int] = Counter()
            for m in filmy:
                if isinstance(m, dict):
                    pid = m.get("qualityProfileId")
                    if isinstance(pid, int) and pid > 0:
                        licznik[pid] += 1
            if licznik:
                return licznik.most_common(1)[0][0]

        async with self.session.get(
            f"{self.radarr_url}/api/v3/qualityprofile",
            headers=self._radarr_headers(),
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            profile = await resp.json()

        if isinstance(profile, list):
            for p in profile:
                if isinstance(p, dict) and p.get("id") is not None:
                    return int(p["id"])
        raise RuntimeError("Brak profili jakości (qualityprofile) w Radarrze.")

    async def dodaj_film(self, tmdb_id: int) -> dict[str, Any]:
        """Pobiera pełny obiekt filmu z lookup po tmdbId i dodaje go do Radarra (jeśli jeszcze go nie ma)."""
        if not self.ma_radarr():
            raise RuntimeError("Brak konfiguracji Radarra (RADARR_URL / RADARR_KEY).")

        timeout = aiohttp.ClientTimeout(total=20)
        lookup_url = f"{self.radarr_url}/api/v3/movie/lookup?term={quote(f'tmdb:{tmdb_id}', safe='')}"
        async with self.session.get(
            lookup_url,
            headers=self._radarr_headers(),
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            wyniki = await resp.json()

        film: dict[str, Any] | None = None
        if isinstance(wyniki, list):
            for elem in wyniki:
                if isinstance(elem, dict) and int(elem.get("tmdbId") or 0) == int(tmdb_id):
                    film = elem
                    break
            if film is None and wyniki and isinstance(wyniki[0], dict):
                film = wyniki[0]
        elif isinstance(wyniki, dict):
            film = wyniki

        if film is None:
            raise RuntimeError(f"Nie znaleziono filmu tmdb:{tmdb_id} w Radarrze.")

        istniejacy_id = int(film.get("id") or 0)
        if istniejacy_id > 0:
            return {
                "cel": "film",
                "juz_w_bibliotece": True,
                "id": istniejacy_id,
                "tmdb_id": int(tmdb_id),
                "tytul": str(film.get("title") or ""),
                "rok": film.get("year"),
            }

        root_folder = await self._radarr_root_folder()
        profil_id = await self._radarr_quality_profile_id()

        payload = dict(film)
        payload["qualityProfileId"] = profil_id
        payload["rootFolderPath"] = root_folder
        payload["monitored"] = True
        payload["addOptions"] = {"searchForMovie": True}

        async with self.session.post(
            f"{self.radarr_url}/api/v3/movie",
            json=payload,
            headers=self._radarr_headers(),
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            dodany = await resp.json()

        return {
            "cel": "film",
            "juz_w_bibliotece": False,
            "id": int(dodany["id"]),
            "tmdb_id": int(tmdb_id),
            "tytul": str(dodany.get("title") or film.get("title") or ""),
            "rok": dodany.get("year") or film.get("year"),
        }

    async def zapytaj_pamiec(self, pytanie: str) -> dict[str, Any]:
        """Wysyła pytanie do usługi Pamięci domowej (`POST /pytaj`, timeout 300 s)."""
        if not self.ma_pamiec():
            raise RuntimeError("Brak konfiguracji Pamięci (PAMIEC_URL / PAMIEC_TOKEN).")
        endpoint = f"{self.pamiec_url}/pytaj"
        timeout = aiohttp.ClientTimeout(total=300)
        headers = {"Authorization": f"Bearer {self.pamiec_token}"}
        payload = {"pytanie": pytanie[:1000]}
        async with self.session.post(
            endpoint,
            json=payload,
            headers=headers,
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            dane = await resp.json()
        if not isinstance(dane, dict):
            raise RuntimeError("Usługa Pamięci zwróciła nieprawidłową odpowiedź.")
        odpowiedz = str(dane.get("odpowiedz") or "").strip()
        if not odpowiedz:
            raise RuntimeError("Usługa Pamięci zwróciła pustą odpowiedź.")
        zrodla = dane.get("zrodla")
        if not isinstance(zrodla, list):
            zrodla = []
        return {"odpowiedz": odpowiedz, "zrodla": zrodla}

    async def cofnij(self, dane: dict[str, Any]) -> str:
        """Cofa wcześniej zapisany element na podstawie słownika zwróconego przy dodaniu."""
        cel = dane.get("cel")
        timeout = aiohttp.ClientTimeout(total=20)

        if cel == "todo":
            todo_id = dane["id"]
            async with self.session.delete(
                f"{self.todo_url}/api/todos/{todo_id}", timeout=timeout
            ) as resp:
                if resp.status != 404:
                    resp.raise_for_status()
            return "Cofnięto zadanie."

        if cel == "kalendarz":
            tytul = str(dane.get("tytul", ""))
            data = str(dane.get("data", ""))
            async with self.session.get(
                f"{self.panel_url}/api/kalendarz/lista", timeout=timeout
            ) as resp:
                resp.raise_for_status()
                lista_json = await resp.json()
            trafienia = _znajdz_wydarzenia_kalendarza(lista_json, tytul, data)
            if len(trafienia) != 1:
                raise BladCofania(
                    f"Nie znaleziono dokładnie jednego wydarzenia „{tytul}” ({data}) — usuń je ręcznie."
                )
            wybrane = trafienia[0]
            async with self.session.post(
                f"{self.panel_url}/api/kalendarz/usun",
                json={"id": wybrane["id"], "tytul": wybrane["tytul"]},
                timeout=timeout,
            ) as resp:
                resp.raise_for_status()
            return "Cofnięto wydarzenie w kalendarzu."

        if cel == "notatka":
            url = dane["url"]
            auth = aiohttp.BasicAuth(self.nc_user, self.nc_pass)
            async with self.session.delete(url, auth=auth, timeout=timeout) as resp:
                if resp.status != 404:
                    resp.raise_for_status()
            return "Usunięto notatkę."

        if cel == "plik":
            urls = [str(u) for u in (dane.get("urls") or []) if u]
            if not urls:
                raise BladCofania("Brak zapisanych plików do usunięcia.")
            auth = aiohttp.BasicAuth(self.nc_user, self.nc_pass)
            for url in urls:
                async with self.session.delete(url, auth=auth, timeout=timeout) as resp:
                    if resp.status != 404:
                        resp.raise_for_status()
            return "Usunięto plik z Nextclouda." if len(urls) == 1 else "Usunięto pliki z Nextclouda."

        if cel == "dokument":
            doc_ids = [str(d) for d in (dane.get("dokumenty") or []) if d]
            nc_urls = [str(u) for u in (dane.get("nc_urls") or []) if u]
            if not doc_ids and not nc_urls:
                raise BladCofania("Brak dodanych dokumentów do cofnięcia.")
            for doc_id in doc_ids:
                async with self.session.delete(
                    f"{self.paperless_url}/api/documents/{quote(doc_id, safe='')}/",
                    headers=self._paperless_headers(),
                    timeout=timeout,
                ) as resp:
                    if resp.status != 404:
                        resp.raise_for_status()
            if nc_urls:
                auth = aiohttp.BasicAuth(self.nc_user, self.nc_pass)
                for url in nc_urls:
                    async with self.session.delete(url, auth=auth, timeout=timeout) as resp:
                        if resp.status != 404:
                            resp.raise_for_status()
            if doc_ids and nc_urls:
                return "Usunięto dokumenty z Paperlessa i pliki z Nextclouda."
            return (
                "Usunięto dokument z Paperlessa."
                if len(doc_ids) == 1
                else "Usunięto dokumenty z Paperlessa."
            )

        if cel == "film":
            movie_id = dane.get("id")
            if not movie_id:
                raise BladCofania("Brak identyfikatora filmu do usunięcia.")
            headers = self._radarr_headers()
            async with self.session.get(
                f"{self.radarr_url}/api/v3/queue/details?movieId={movie_id}",
                headers=headers,
                timeout=timeout,
            ) as resp:
                resp.raise_for_status()
                kolejka_radarr = await resp.json()
            if isinstance(kolejka_radarr, list):
                for poz in kolejka_radarr:
                    if isinstance(poz, dict) and poz.get("id") is not None:
                        qid = poz["id"]
                        async with self.session.delete(
                            f"{self.radarr_url}/api/v3/queue/{qid}?removeFromClient=true",
                            headers=headers,
                            timeout=timeout,
                        ) as resp:
                            if resp.status != 404:
                                resp.raise_for_status()
            async with self.session.delete(
                f"{self.radarr_url}/api/v3/movie/{movie_id}?deleteFiles=true",
                headers=headers,
                timeout=timeout,
            ) as resp:
                if resp.status != 404:
                    resp.raise_for_status()
            return "Usunięto film z Radarra."

        raise BladCofania(f"Nieobsługiwany typ cofnięcia: {cel!r}.")
