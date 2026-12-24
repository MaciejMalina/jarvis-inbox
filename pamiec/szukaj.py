"""Wyszukiwanie hybrydowe: podobieństwo kosinusowe + FTS5 BM25 scalone metodą RRF."""

from __future__ import annotations

import asyncio
import logging
import math
import operator
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace

from .indeks import BazaPamieci, EmbedFn, rozpakuj_wektor

log = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
RRF_K = 60


@dataclass(frozen=True)
class WynikSzukania:
    fragment_id: int
    plik_id: int
    sciezka: str
    fileid: str
    tekst: str
    wynik_rrf: float
    podobienstwo: float


def zbuduj_zapytanie_fts(pytanie: str) -> str:
    """Buduje bezpieczne zapytanie FTS5 z obsługą polskiej fleksji.

    Słowa o >=5 literach wyszukiwane są jako prefiksy po obcięciu ostatnich 2 liter.
    Każdy token jest bezpiecznie cytowany, dzięki czemu dowolne wejście użytkownika nie zepsuje składni FTS5.
    """
    surowe = _TOKEN_RE.findall(pytanie or "")
    if not surowe:
        return ""

    # Pomijamy jednoliterowe spójniki/przyimki, o ile są dłuższe tokeny.
    dluzsze = [t for t in surowe if len(t) >= 2]
    tokeny = dluzsze if dluzsze else surowe

    czesci: list[str] = []
    widziane: set[str] = set()
    for tok in tokeny:
        czysty = tok.replace('"', "").strip()
        if not czysty:
            continue
        klucz = czysty.casefold()
        if klucz in widziane:
            continue
        widziane.add(klucz)

        liczba_liter = sum(1 for zn in czysty if zn.isalpha())
        if liczba_liter >= 5 and czysty.isalpha():
            rdzen = czysty[:-2]
            czesci.append(f'"{rdzen}"*')
        else:
            czesci.append(f'"{czysty}"')

    return " OR ".join(czesci)


def podobienstwo_kosinusowe(a: Sequence[float], b: Sequence[float]) -> float:
    """Oblicza podobieństwo kosinusowe dwóch wektorów w czystym Pythonie."""
    if not a or len(a) != len(b):
        return 0.0
    iloczyn = sum(map(operator.mul, a, b))
    norma_a = math.sqrt(sum(map(operator.mul, a, a)))
    norma_b = math.sqrt(sum(map(operator.mul, b, b)))
    if norma_a == 0.0 or norma_b == 0.0:
        return 0.0
    return iloczyn / (norma_a * norma_b)


def _ranking_kosinusowy(
    wektor_pytania: Sequence[float],
    wiersze: Sequence[dict[str, object]],
) -> dict[int, float]:
    dl_q = len(wektor_pytania)
    norma_q = math.sqrt(sum(map(operator.mul, wektor_pytania, wektor_pytania)))
    if dl_q == 0 or norma_q == 0.0:
        return {}

    wyniki: dict[int, float] = {}
    for w in wiersze:
        blob = w["embedding"]
        if not isinstance(blob, (bytes, bytearray)):
            continue
        vec = rozpakuj_wektor(blob)
        if len(vec) != dl_q:
            continue
        norma_v = math.sqrt(sum(map(operator.mul, vec, vec)))
        if norma_v == 0.0:
            wyniki[int(w["id"])] = 0.0  # type: ignore[arg-type]
        else:
            iloczyn = sum(map(operator.mul, wektor_pytania, vec))
            wyniki[int(w["id"])] = iloczyn / (norma_q * norma_v)  # type: ignore[arg-type]
    return wyniki


async def szukaj(
    baza: BazaPamieci,
    pytanie: str,
    embed_fn: EmbedFn,
    *,
    limit: int = 10,
    max_na_plik: int = 4,
    z_sasiadem: int = 3,
    limit_kandydatow: int = 50,
    rrf_k: int = RRF_K,
) -> list[WynikSzukania]:
    """Zwraca do `limit` (domyślnie 10) najlepszych fragmentów, maksymalnie `max_na_plik` (4) z jednego pliku.

    Do `z_sasiadem` pierwszych dokleja następny fragment tego samego pliku (np. tabela pod nagłówkiem), o ile
    sam nie trafił do wyników.
    """
    czyste = (pytanie or "").strip()
    if not czyste:
        return []

    wiersze = baza.pobierz_wszystkie_fragmenty()
    if not wiersze:
        return []

    wiersze_po_id = {int(w["id"]): w for w in wiersze}

    # 1. Wyszukiwanie semantyczne (embedding pytania + podobieństwo kosinusowe).
    wektory = await embed_fn([czyste])
    wektor_pytania = wektory[0] if wektory else []
    podobienstwa = await asyncio.to_thread(_ranking_kosinusowy, wektor_pytania, wiersze)

    ranking_sem = sorted(
        podobienstwa.items(),
        key=lambda para: (-para[1], para[0]),
    )[:limit_kandydatow]

    # 2. Wyszukiwanie pełnotekstowe FTS5 (BM25).
    zapytanie_fts = zbuduj_zapytanie_fts(czyste)
    ranking_fts: list[tuple[int, float]] = []
    if zapytanie_fts:
        try:
            ranking_fts = baza.szukaj_fts(zapytanie_fts, limit=limit_kandydatow)
        except sqlite3.OperationalError as exc:
            log.warning("Błąd zapytania FTS5 (%s): %s", zapytanie_fts, exc)
            ranking_fts = []

    # 3. Scalenie metodą Reciprocal Rank Fusion (RRF).
    punkty_rrf: dict[int, float] = {}
    for pozycja, (frag_id, _) in enumerate(ranking_sem, start=1):
        punkty_rrf[frag_id] = punkty_rrf.get(frag_id, 0.0) + 1.0 / (rrf_k + pozycja)
    for pozycja, (frag_id, _) in enumerate(ranking_fts, start=1):
        if frag_id in wiersze_po_id:
            punkty_rrf[frag_id] = punkty_rrf.get(frag_id, 0.0) + 1.0 / (rrf_k + pozycja)

    posortowane = sorted(
        punkty_rrf.items(),
        key=lambda para: (-para[1], -podobienstwa.get(para[0], 0.0), para[0]),
    )

    wybrane: list[WynikSzukania] = []
    licznik_pliku: dict[str, int] = {}
    for frag_id, wynik_rrf in posortowane:
        w = wiersze_po_id[frag_id]
        sciezka = str(w["sciezka"])
        if licznik_pliku.get(sciezka, 0) >= max_na_plik:
            continue
        licznik_pliku[sciezka] = licznik_pliku.get(sciezka, 0) + 1
        wybrane.append(
            WynikSzukania(
                fragment_id=frag_id,
                plik_id=int(w["plik_id"]),
                sciezka=sciezka,
                fileid=str(w["fileid"]),
                tekst=str(w["tekst"]),
                wynik_rrf=wynik_rrf,
                podobienstwo=podobienstwa.get(frag_id, 0.0),
            )
        )
        if len(wybrane) >= limit:
            break

    # Fragmenty jednego pliku mają kolejne id (są zapisywane razem, w kolejności z tekstu).
    wziete = {f.fragment_id for f in wybrane}
    for i, f in enumerate(wybrane[:z_sasiadem]):
        nastepny = wiersze_po_id.get(f.fragment_id + 1)
        if nastepny and int(nastepny["plik_id"]) == f.plik_id and f.fragment_id + 1 not in wziete:
            wziete.add(f.fragment_id + 1)
            wybrane[i] = replace(f, tekst=f"{f.tekst}\n\n{nastepny['tekst']}")

    return wybrane
