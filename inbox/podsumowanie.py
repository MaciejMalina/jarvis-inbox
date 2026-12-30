"""Poranne podsumowanie skrzynki: budowanie tekstu (bez LLM) i znacznik wysłanego dnia."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from .cele import STREFA

GODZINA_DOMYSLNA = time(7, 30)
# Po restarcie nadrabiamy tylko przez kilka godzin - "poranne" nie przychodzi wieczorem.
OKNO_WYSYLKI = timedelta(hours=4)
_MAX_POZYCJI = 5
_STATUSY_CZEKAJACE = {
    "blad": "błąd",
    "pytanie": "czeka na decyzję",
    "nowe": "w kolejce",
    "pozniej": "na później",
}


def parsuj_godzine(tekst: str) -> time | None:
    """'GG:MM' -> time albo None, gdy zapis jest nieprawidłowy."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", (tekst or "").strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    return time(int(m[1]), int(m[2]))


def pora_wysylki(teraz: datetime, godzina: time) -> bool:
    start = datetime.combine(teraz.date(), godzina, tzinfo=teraz.tzinfo)
    return start <= teraz < start + OKNO_WYSYLKI


def czy_wyslane(sciezka: Path, dzien: date) -> bool:
    try:
        return sciezka.read_text(encoding="utf-8").strip() == dzien.isoformat()
    except FileNotFoundError:
        return False


def zapisz_wyslane(sciezka: Path, dzien: date) -> None:
    sciezka.write_text(dzien.isoformat(), encoding="utf-8")


def _opis(row: dict[str, Any]) -> str:
    tekst = row.get("tytul") or row.get("tekst") or ""
    if not tekst.strip():
        tekst = ", ".join(
            str(p["nazwa"]) for p in row.get("pliki") or [] if isinstance(p, dict) and p.get("nazwa")
        )
    tekst = re.sub(r"\s+", " ", tekst).strip() or "zgłoszenie"
    return tekst if len(tekst) <= 80 else tekst[:79].rstrip() + "…"


def _sekcja(naglowek: str, linie: list[str]) -> str:
    wynik = [f"**{naglowek} ({len(linie)}):**", *linie[:_MAX_POZYCJI]]
    if len(linie) > _MAX_POZYCJI:
        wynik.append(f"… i jeszcze {len(linie) - _MAX_POZYCJI}")
    return "\n".join(wynik)


def _czas(wartosc: str) -> datetime | None:
    try:
        czas = datetime.fromisoformat(wartosc)
    except (TypeError, ValueError):
        return None
    return czas if czas.tzinfo else czas.replace(tzinfo=STREFA)


def zbuduj_podsumowanie(zgloszenia: list[dict[str, Any]], teraz: datetime) -> str | None:
    """Tekst porannej wiadomości albo None, gdy nie ma o czym pisać."""
    nowe: list[str] = []
    czekajace: list[str] = []
    terminy: list[tuple[str, str]] = []
    dzis = teraz.date()

    # Od najnowszych, żeby przy skracaniu list nie ginęły świeże pozycje.
    for row in sorted(zgloszenia, key=lambda r: r["id"], reverse=True):
        status = row.get("status")
        if status == "cofniete":
            continue
        opis = _opis(row)
        utworzone = _czas(row.get("utworzone"))
        if utworzone is not None and teraz - utworzone <= timedelta(hours=24):
            nowe.append(f"• {opis}")
        if status in _STATUSY_CZEKAJACE:
            czekajace.append(f"• #{row['id']} {opis} — {_STATUSY_CZEKAJACE[status]}")
        termin = row.get("termin") or ""
        try:
            dzien = date.fromisoformat(termin[:10])
        except ValueError:
            continue
        if dzis <= dzien <= dzis + timedelta(days=7):
            godzina = f" {termin[11:16]}" if len(termin) >= 16 else ""
            terminy.append((termin, f"• {dzien:%d.%m}{godzina} — {opis}"))

    sekcje = []
    if terminy:
        sekcje.append(_sekcja("Terminy na 7 dni", [linia for _, linia in sorted(terminy)]))
    if nowe:
        sekcje.append(_sekcja("Nowe z ostatnich 24 h", nowe))
    if czekajace:
        sekcje.append(_sekcja("Błędy i oczekujące", czekajace))
    if not sekcje:
        return None
    return "\n\n".join(["☀️ Poranne podsumowanie", *sekcje])[:2000]
