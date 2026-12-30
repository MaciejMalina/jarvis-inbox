"""Trwała kolejka zgłoszeń oparta o SQLite."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

STREFA = ZoneInfo("Europe/Warsaw")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS zgloszenia (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    utworzone TEXT NOT NULL,
    tekst TEXT NOT NULL,
    zrodlo TEXT NOT NULL,
    discord_msg_id TEXT UNIQUE,
    pliki TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'nowe',
    kategoria TEXT,
    tytul TEXT,
    termin TEXT,
    cofnij TEXT,
    blad TEXT,
    proby INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_zgloszenia_status ON zgloszenia(status);
"""

_DOZWOLONE_POLA = frozenset({
    "tekst",
    "zrodlo",
    "pliki",
    "status",
    "kategoria",
    "tytul",
    "termin",
    "cofnij",
    "blad",
    "proby",
})


class Kolejka:
    """Zapisuje zgłoszenia przed przetworzeniem i gwarantuje idempotencję po discord_msg_id."""

    def __init__(self, sciezka: str | Path) -> None:
        self.sciezka = str(sciezka)
        if self.sciezka != ":memory:":
            Path(self.sciezka).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.sciezka, timeout=30)
        self._conn.row_factory = sqlite3.Row
        if self.sciezka != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def zamknij(self) -> None:
        self._conn.close()

    @staticmethod
    def _dekoduj(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["pliki"] = json.loads(d["pliki"]) if d["pliki"] else []
        d["cofnij"] = json.loads(d["cofnij"]) if d["cofnij"] else None
        return d

    def dodaj(
        self,
        tekst: str,
        zrodlo: str = "tekst",
        discord_msg_id: str | int | None = None,
        pliki: list[Any] | None = None,
        utworzone: datetime | str | None = None,
    ) -> int | None:
        """Zapisuje nowe zgłoszenie. Zwraca id albo None, jeśli discord_msg_id już istnieje."""
        if utworzone is None:
            czas = datetime.now(STREFA).isoformat(timespec="seconds")
        elif isinstance(utworzone, datetime):
            czas = utworzone.isoformat(timespec="seconds")
        else:
            czas = str(utworzone)
        msg_id = str(discord_msg_id) if discord_msg_id is not None else None
        pliki_json = json.dumps(pliki or [], ensure_ascii=False)
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO zgloszenia
                (utworzone, tekst, zrodlo, discord_msg_id, pliki, status, proby)
            VALUES (?, ?, ?, ?, ?, 'nowe', 0)
            """,
            (czas, tekst, zrodlo, msg_id, pliki_json),
        )
        self._conn.commit()
        if cur.rowcount == 0:
            return None
        return int(cur.lastrowid)

    def pobierz(self, zgl_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM zgloszenia WHERE id = ?", (zgl_id,)
        ).fetchone()
        return self._dekoduj(row)

    def pobierz_po_msg(self, discord_msg_id: str | int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM zgloszenia WHERE discord_msg_id = ?", (str(discord_msg_id),)
        ).fetchone()
        return self._dekoduj(row)

    def do_przetworzenia(self, max_prob: int = 10) -> list[dict[str, Any]]:
        """Zwraca niedokończone zgłoszenia ze statusem 'nowe' do (ponownego) przetworzenia."""
        rows = self._conn.execute(
            "SELECT * FROM zgloszenia WHERE status = 'nowe' AND proby < ? ORDER BY id ASC",
            (max_prob,),
        ).fetchall()
        return [d for r in rows if (d := self._dekoduj(r)) is not None]

    def aktywne(self) -> list[dict[str, Any]]:
        """Wszystkie niecofnięte zgłoszenia (do porannego podsumowania)."""
        rows = self._conn.execute(
            "SELECT * FROM zgloszenia WHERE status != 'cofniete' ORDER BY id ASC"
        ).fetchall()
        return [d for r in rows if (d := self._dekoduj(r)) is not None]

    def zaktualizuj(self, zgl_id: int, **pola: Any) -> None:
        if not pola:
            return
        nieznane = set(pola) - _DOZWOLONE_POLA
        if nieznane:
            raise ValueError(f"Nieprawidłowe pola aktualizacji: {nieznane}")
        klucze: list[str] = []
        wartosci: list[Any] = []
        for k, v in pola.items():
            if k in ("pliki", "cofnij") and v is not None and not isinstance(v, str):
                v = json.dumps(v, ensure_ascii=False)
            klucze.append(f"{k} = ?")
            wartosci.append(v)
        wartosci.append(zgl_id)
        self._conn.execute(
            f"UPDATE zgloszenia SET {', '.join(klucze)} WHERE id = ?",
            wartosci,
        )
        self._conn.commit()

    def zapisz_blad_przejsciowy(self, zgl_id: int, blad: str, max_prob: int = 10) -> tuple[int, str]:
        """Zwiększa licznik prób; po osiągnięciu max_prob oznacza status jako 'blad'."""
        row = self._conn.execute(
            "SELECT proby FROM zgloszenia WHERE id = ?", (zgl_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Brak zgłoszenia o id={zgl_id}")
        nowe_proby = int(row["proby"]) + 1
        nowy_status = "blad" if nowe_proby >= max_prob else "nowe"
        self._conn.execute(
            "UPDATE zgloszenia SET proby = ?, blad = ?, status = ? WHERE id = ?",
            (nowe_proby, blad[:1000], nowy_status, zgl_id),
        )
        self._conn.commit()
        return nowe_proby, nowy_status
