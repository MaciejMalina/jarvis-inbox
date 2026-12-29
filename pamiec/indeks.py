"""Baza SQLite (pliki, fragmenty z embeddingami float32, FTS5) oraz przyrostowe indeksowanie."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
from array import array
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import aiohttp

from .ekstrakcja import BrakTekstu, UszkodzonyPlik
from .nextcloud import FolderNieIstnieje, PlikNC
from .tekst import potnij, zamaskuj
from .wektory import CacheWektorow

log = logging.getLogger(__name__)

DOMYSLNY_MODEL_EMBED = "bge-m3"
ROZMIAR_PACZKI_EMBED = 16

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pliki (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sciezka TEXT NOT NULL UNIQUE,
    fileid TEXT NOT NULL,
    etag TEXT NOT NULL,
    zindeksowano TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fragmenty (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plik_id INTEGER NOT NULL REFERENCES pliki(id) ON DELETE CASCADE,
    kolejnosc INTEGER NOT NULL,
    tekst TEXT NOT NULL,
    embedding BLOB NOT NULL,
    model_embed TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fragmenty_plik_id ON fragmenty(plik_id);
CREATE INDEX IF NOT EXISTS idx_fragmenty_plik_model ON fragmenty(plik_id, model_embed);

CREATE VIRTUAL TABLE IF NOT EXISTS fragmenty_fts USING fts5(
    sciezka,
    tekst,
    tokenize="unicode61 remove_diacritics 2"
);

CREATE TABLE IF NOT EXISTS meta (
    klucz TEXT PRIMARY KEY,
    wartosc TEXT NOT NULL
);
"""


class ZrodloPlikow(Protocol):
    async def listuj_folder(self, folder: str) -> list[PlikNC]: ...
    async def pobierz_plik(self, sciezka: str) -> str: ...


EmbedFn = Callable[[Sequence[str]], Awaitable[list[list[float]]]]


@dataclass
class WynikIndeksowania:
    przeskanowane: int = 0
    dodane: int = 0
    zaktualizowane: int = 0
    przeembedowane: int = 0
    usuniete: int = 0
    pominiete: int = 0
    bledy: int = 0
    pelne_listowanie: bool = True


def pakuj_wektor(wektor: Sequence[float]) -> bytes:
    """Pakuje wektor floatów do binarnego bloba float32 (little-endian) przy użyciu `array`."""
    arr = array("f", wektor)
    if sys.byteorder != "little":
        arr.byteswap()
    return arr.tobytes()


def rozpakuj_wektor(blob: bytes) -> array:
    """Rozpakowuje binarny blob float32 (little-endian) do `array('f')`."""
    arr = array("f")
    arr.frombytes(blob)
    if sys.byteorder != "little":
        arr.byteswap()
    return arr


async def oblicz_embeddingi(
    session: aiohttp.ClientSession,
    ollama_url: str,
    model: str,
    teksty: Sequence[str],
    rozmiar_paczki: int = ROZMIAR_PACZKI_EMBED,
    timeout_s: float = 120.0,
) -> list[list[float]]:
    """Wywołuje Ollama POST /api/embed w paczkach po 16 tekstów."""
    if not teksty:
        return []
    endpoint = f"{ollama_url.rstrip('/')}/api/embed"
    timeout = aiohttp.ClientTimeout(total=timeout_s)
    wyniki: list[list[float]] = []

    for i in range(0, len(teksty), rozmiar_paczki):
        paczka = list(teksty[i : i + rozmiar_paczki])
        payload = {"model": model, "input": paczka}
        async with session.post(endpoint, json=payload, timeout=timeout) as resp:
            resp.raise_for_status()
            dane = await resp.json()
        wektory = dane.get("embeddings") if isinstance(dane, dict) else None
        if not isinstance(wektory, list) or len(wektory) != len(paczka):
            raise RuntimeError(
                f"Nieprawidłowa odpowiedź /api/embed (oczekiwano {len(paczka)} wektorów)."
            )
        for w in wektory:
            if not isinstance(w, list) or not w:
                raise RuntimeError("Otrzymano pusty wektor z /api/embed.")
            wyniki.append([float(x) for x in w])

    return wyniki


class BazaPamieci:
    """Warstwa dostępu do bazy SQLite dla Pamięci domowej."""

    def __init__(self, sciezka: str | Path) -> None:
        self.sciezka = str(sciezka)
        if self.sciezka != ":memory:":
            Path(self.sciezka).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.sciezka, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        if self.sciezka != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()
        # Licznik zmian i id przeliczonych w miejscu — do unieważniania cache wektorów.
        self.wersja = 0
        self.zmienione_wektory: set[int] = set()
        self.wektory = CacheWektorow(self)

    @property
    def polaczenie(self) -> sqlite3.Connection:
        return self._conn

    def zamknij(self) -> None:
        self._conn.close()

    def ustaw_meta(self, klucz: str, wartosc: str) -> None:
        self._conn.execute(
            "INSERT INTO meta (klucz, wartosc) VALUES (?, ?) "
            "ON CONFLICT(klucz) DO UPDATE SET wartosc = excluded.wartosc",
            (klucz, wartosc),
        )
        self._conn.commit()

    def pobierz_meta(self, klucz: str) -> str | None:
        row = self._conn.execute(
            "SELECT wartosc FROM meta WHERE klucz = ?", (klucz,)
        ).fetchone()
        return str(row["wartosc"]) if row is not None else None

    def statystyki(self) -> dict[str, Any]:
        pliki = int(self._conn.execute("SELECT COUNT(*) FROM pliki").fetchone()[0])
        fragmenty = int(self._conn.execute("SELECT COUNT(*) FROM fragmenty").fetchone()[0])
        ostatnie = self.pobierz_meta("ostatnie_indeksowanie")
        return {
            "pliki": pliki,
            "fragmenty": fragmenty,
            "ostatnie_indeksowanie": ostatnie,
        }

    def pobierz_pliki(self) -> dict[str, dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, sciezka, fileid, etag, zindeksowano FROM pliki"
        ).fetchall()
        return {str(r["sciezka"]): dict(r) for r in rows}

    def pobierz_modele_pliku(self, plik_id: int) -> set[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT model_embed FROM fragmenty WHERE plik_id = ?",
            (plik_id,),
        ).fetchall()
        return {str(r["model_embed"]) for r in rows}

    def pobierz_fragmenty_pliku(self, plik_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, kolejnosc, tekst, model_embed FROM fragmenty WHERE plik_id = ? ORDER BY kolejnosc ASC",
            (plik_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def zaktualizuj_fileid(self, plik_id: int, fileid: str) -> None:
        self._conn.execute("UPDATE pliki SET fileid = ? WHERE id = ?", (fileid, plik_id))
        self._conn.commit()

    def zaktualizuj_embeddingi_pliku(
        self,
        embeddingi: Sequence[tuple[int, bytes]],
        model_embed: str,
    ) -> None:
        with self._conn:
            for frag_id, blob in embeddingi:
                self._conn.execute(
                    "UPDATE fragmenty SET embedding = ?, model_embed = ? WHERE id = ?",
                    (blob, model_embed, frag_id),
                )
        self.zmienione_wektory.update(frag_id for frag_id, _ in embeddingi)
        self.wersja += 1

    def zapisz_plik(
        self,
        sciezka: str,
        fileid: str,
        etag: str,
        fragmenty: Sequence[tuple[str, bytes]],
        model_embed: str,
        czas_iso: str | None = None,
    ) -> int:
        """Atomowo zapisuje/podmienia plik wraz z jego fragmentami i indeksem FTS5."""
        teraz = czas_iso or datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._conn:
            istniejacy = self._conn.execute(
                "SELECT id FROM pliki WHERE sciezka = ?", (sciezka,)
            ).fetchone()
            if istniejacy is not None:
                plik_id = int(istniejacy["id"])
                self._conn.execute(
                    "UPDATE pliki SET fileid = ?, etag = ?, zindeksowano = ? WHERE id = ?",
                    (fileid, etag, teraz, plik_id),
                )
                self._conn.execute(
                    "DELETE FROM fragmenty_fts WHERE rowid IN (SELECT id FROM fragmenty WHERE plik_id = ?)",
                    (plik_id,),
                )
                self._conn.execute("DELETE FROM fragmenty WHERE plik_id = ?", (plik_id,))
            else:
                cur = self._conn.execute(
                    "INSERT INTO pliki (sciezka, fileid, etag, zindeksowano) VALUES (?, ?, ?, ?)",
                    (sciezka, fileid, etag, teraz),
                )
                plik_id = int(cur.lastrowid)

            for idx, (tekst, blob) in enumerate(fragmenty):
                cur = self._conn.execute(
                    "INSERT INTO fragmenty (plik_id, kolejnosc, tekst, embedding, model_embed) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (plik_id, idx, tekst, blob, model_embed),
                )
                frag_id = int(cur.lastrowid)
                self._conn.execute(
                    "INSERT INTO fragmenty_fts (rowid, sciezka, tekst) VALUES (?, ?, ?)",
                    (frag_id, sciezka, tekst),
                )
        self.wersja += 1
        return plik_id

    def usun_plik(self, sciezka: str) -> bool:
        """Atomowo usuwa plik wraz z jego fragmentami i wpisami w FTS5."""
        with self._conn:
            row = self._conn.execute(
                "SELECT id FROM pliki WHERE sciezka = ?", (sciezka,)
            ).fetchone()
            if row is None:
                return False
            plik_id = int(row["id"])
            self._conn.execute(
                "DELETE FROM fragmenty_fts WHERE rowid IN (SELECT id FROM fragmenty WHERE plik_id = ?)",
                (plik_id,),
            )
            self._conn.execute("DELETE FROM fragmenty WHERE plik_id = ?", (plik_id,))
            self._conn.execute("DELETE FROM pliki WHERE id = ?", (plik_id,))
        self.wersja += 1
        return True

    def pobierz_wszystkie_fragmenty(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT f.id, f.plik_id, p.sciezka, p.fileid, f.tekst, f.embedding, f.model_embed
            FROM fragmenty f
            JOIN pliki p ON p.id = f.plik_id
            ORDER BY f.id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def pobierz_fragmenty_po_id(self, ids: Sequence[int]) -> dict[int, dict[str, Any]]:
        """Teksty i metadane wyłącznie wskazanych fragmentów (bez embeddingów)."""
        znaki = ",".join("?" * len(ids))
        rows = self._conn.execute(
            f"""
            SELECT f.id, f.plik_id, p.sciezka, p.fileid, f.tekst
            FROM fragmenty f
            JOIN pliki p ON p.id = f.plik_id
            WHERE f.id IN ({znaki})
            """,
            list(ids),
        ).fetchall()
        return {int(r["id"]): dict(r) for r in rows}

    def szukaj_fts(self, zapytanie_fts: str, limit: int = 50) -> list[tuple[int, float]]:
        if not zapytanie_fts.strip():
            return []
        rows = self._conn.execute(
            """
            SELECT rowid, bm25(fragmenty_fts) AS wynik
            FROM fragmenty_fts
            WHERE fragmenty_fts MATCH ?
            ORDER BY wynik ASC, rowid ASC
            LIMIT ?
            """,
            (zapytanie_fts, limit),
        ).fetchall()
        return [(int(r["rowid"]), float(r["wynik"])) for r in rows]


def _tekst_do_embeddingu(sciezka: str, fragment: str) -> str:
    return f"{sciezka}\n\n{fragment}"


async def indeksuj(
    baza: BazaPamieci,
    zrodlo: ZrodloPlikow,
    foldery: Sequence[str],
    embed_fn: EmbedFn,
    model_embed: str = DOMYSLNY_MODEL_EMBED,
    teraz_fn: Callable[[], datetime] | None = None,
    dodatkowe_zrodla: Sequence[tuple[ZrodloPlikow, str]] = (),
) -> WynikIndeksowania:
    """Przyrostowo indeksuje foldery z `zrodlo` (Nextcloud) oraz `dodatkowe_zrodla` (np. Paperless)."""
    wynik = WynikIndeksowania()
    znalezione: dict[str, tuple[PlikNC, ZrodloPlikow]] = {}
    zegar = teraz_fn or (lambda: datetime.now(timezone.utc))

    do_listowania = [(zrodlo, f.strip()) for f in foldery if f.strip()]
    for zrodlo_folderu, czysta in [*dodatkowe_zrodla, *do_listowania]:  # Paperless najpierw
        try:
            pliki = await zrodlo_folderu.listuj_folder(czysta)
        except FolderNieIstnieje:
            log.warning("Folder nie istnieje w Nextcloudzie (404), pomijam: %s", czysta)
            continue
        except Exception as exc:
            log.error("Błąd listowania folderu %s — nie będę usuwać plików: %s", czysta, exc)
            wynik.pelne_listowanie = False
            wynik.bledy += 1
            continue

        for p in pliki:
            znalezione[p.sciezka] = (p, zrodlo_folderu)

    wynik.przeskanowane = len(znalezione)
    istniejace = baza.pobierz_pliki()

    for sciezka, (plik, zrodlo_pliku) in znalezione.items():
        await asyncio.sleep(0)  # oddaj pętlę zapytaniom także przy długich seriach bez zmian
        stary = istniejace.get(sciezka)
        if stary is not None and stary["etag"] == plik.etag:
            plik_id = int(stary["id"])
            if stary["fileid"] != plik.fileid:
                baza.zaktualizuj_fileid(plik_id, plik.fileid)

            modele = baza.pobierz_modele_pliku(plik_id)
            if not modele or modele == {model_embed}:
                wynik.pominiete += 1
                continue

            # Zmienił się model embeddingów — przeliczamy wektory istniejących fragmentów.
            try:
                fragi = baza.pobierz_fragmenty_pliku(plik_id)
                wejscia = [_tekst_do_embeddingu(sciezka, str(f["tekst"])) for f in fragi]
                wektory = await embed_fn(wejscia)
                if len(wektory) != len(fragi):
                    raise RuntimeError("Niezgodna liczba wektorów z funkcji embeddingu.")
                paczka = [(int(f["id"]), pakuj_wektor(w)) for f, w in zip(fragi, wektory)]
                baza.zaktualizuj_embeddingi_pliku(paczka, model_embed)
                wynik.przeembedowane += 1
            except Exception as exc:
                log.warning("Nie udało się przeliczyć embeddingów dla %s: %s", sciezka, exc)
                wynik.bledy += 1
            continue

        # Nowy albo zmieniony plik.
        try:
            bez_tekstu = False
            uszkodzony = False
            try:
                surowa = await zrodlo_pliku.pobierz_plik(sciezka)
            except BrakTekstu:
                surowa, bez_tekstu = "", True
            except UszkodzonyPlik as exc:
                # Zapamiętujemy etag bez fragmentów, żeby nie pobierać tego pliku w kółko.
                log.warning("Pomijam uszkodzony plik %s: %s", sciezka, exc)
                surowa, uszkodzony = "", True
            kawalki = await asyncio.to_thread(lambda: potnij(zamaskuj(surowa)))
            if kawalki:
                wejscia = [_tekst_do_embeddingu(sciezka, k) for k in kawalki]
                wektory = await embed_fn(wejscia)
                if len(wektory) != len(kawalki):
                    raise RuntimeError("Niezgodna liczba wektorów z funkcji embeddingu.")
                do_zapisu = [(k, pakuj_wektor(w)) for k, w in zip(kawalki, wektory)]
            else:
                do_zapisu = []

            czas_iso = zegar().isoformat(timespec="seconds")
            baza.zapisz_plik(
                sciezka=sciezka,
                fileid=plik.fileid,
                etag=plik.etag,
                fragmenty=do_zapisu,
                model_embed=model_embed,
                czas_iso=czas_iso,
            )
            if uszkodzony:
                wynik.bledy += 1
            elif bez_tekstu:
                wynik.pominiete += 1
            elif stary is None:
                wynik.dodane += 1
            else:
                wynik.zaktualizowane += 1
        except Exception as exc:
            log.warning("Pomijam uszkodzony plik %s: %s", sciezka, exc)
            wynik.bledy += 1

    # Usuwamy brakujące pliki wyłącznie wtedy, gdy listowanie wszystkich (istniejących) folderów się powiodło.
    if wynik.pelne_listowanie:
        for sciezka in list(istniejace):
            await asyncio.sleep(0)
            if sciezka not in znalezione:
                if baza.usun_plik(sciezka):
                    wynik.usuniete += 1
        baza.ustaw_meta("ostatnie_indeksowanie", zegar().isoformat(timespec="seconds"))

    return wynik
