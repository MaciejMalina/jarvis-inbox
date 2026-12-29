"""Pamięć podręczna znormalizowanych wektorów: macierze numpy (fallback: czysty Python).

Odświeżana przyrostowo po zmianach w bazie — doczytywane są tylko nowe i przeliczone fragmenty.
"""

from __future__ import annotations

import asyncio
import math
import operator
import sqlite3
import sys
from array import array
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .indeks import BazaPamieci

try:
    import numpy as np
except ImportError:  # pragma: no cover - zależnie od środowiska
    np = None  # type: ignore[assignment]

_PACZKA = 500


def _czytaj_wektory(conn: sqlite3.Connection, ids: list[int], wszystkie: int) -> Iterator[tuple[int, bytes]]:
    if len(ids) * 2 > wszystkie:
        szukane = set(ids)
        for frag_id, blob in conn.execute("SELECT id, embedding FROM fragmenty"):
            if frag_id in szukane:
                yield frag_id, blob
        return
    for i in range(0, len(ids), _PACZKA):
        paczka = ids[i : i + _PACZKA]
        znaki = ",".join("?" * len(paczka))
        yield from conn.execute(f"SELECT id, embedding FROM fragmenty WHERE id IN ({znaki})", paczka)


def _znormalizowany(blob: bytes) -> array:
    wektor = array("f")
    wektor.frombytes(blob)
    if sys.byteorder != "little":
        wektor.byteswap()
    norma = math.sqrt(sum(map(operator.mul, wektor, wektor)))
    return array("f", (x / norma for x in wektor)) if norma else wektor


class CacheWektorow:
    def __init__(self, baza: BazaPamieci) -> None:
        self.baza = baza
        self._wersja = -1
        self._lock = asyncio.Lock()
        # Wymiar wektora -> (ids, macierz) z numpy albo {id: wektor} bez numpy.
        self._bloki: dict[int, Any] = {}

    def _odswiez(self, zmienione: set[int]) -> dict[int, Any]:
        """Buduje nowy stan cache (nie modyfikuje poprzedniego)."""
        w_watku = self.baza.sciezka != ":memory:"
        conn = sqlite3.connect(self.baza.sciezka, timeout=30) if w_watku else self.baza.polaczenie
        try:
            aktualne = {r[0] for r in conn.execute("SELECT id FROM fragmenty")}
            zostaja = aktualne - zmienione
            bloki: dict[int, Any] = {}
            znane: set[int] = set()

            if np is None:
                for wymiar, blok in self._bloki.items():
                    bloki[wymiar] = {i: v for i, v in blok.items() if i in zostaja}
                    znane.update(bloki[wymiar])
            else:
                chciane = np.fromiter(zostaja, dtype=np.int64, count=len(zostaja))
                for wymiar, (ids, macierz) in self._bloki.items():
                    maska = np.isin(ids, chciane)
                    bloki[wymiar] = (ids, macierz) if maska.all() else (ids[maska], macierz[maska])
                    znane.update(bloki[wymiar][0].tolist())

            nowe = sorted(aktualne - znane)
            surowe: dict[int, tuple[list[int], bytearray]] = {}
            for frag_id, blob in _czytaj_wektory(conn, nowe, len(aktualne)):
                wymiar = len(blob) // 4
                if not wymiar:
                    continue
                if np is None:
                    bloki.setdefault(wymiar, {})[frag_id] = _znormalizowany(blob)
                else:
                    lista, bufor = surowe.setdefault(wymiar, ([], bytearray()))
                    lista.append(frag_id)
                    bufor += blob

            for wymiar, (lista, bufor) in surowe.items():
                macierz = np.frombuffer(bufor, dtype="<f4").reshape(len(lista), wymiar)
                normy = np.linalg.norm(macierz, axis=1, keepdims=True)
                normy[normy == 0] = 1.0
                macierz /= normy
                ids = np.asarray(lista, dtype=np.int64)
                if wymiar in bloki:
                    ids = np.concatenate((bloki[wymiar][0], ids))
                    macierz = np.concatenate((bloki[wymiar][1], macierz))
                bloki[wymiar] = (ids, macierz)
            return bloki
        finally:
            if w_watku:
                conn.close()

    def _policz(
        self,
        pytanie: Sequence[float],
        ile: int,
        dodatkowe: Sequence[int],
    ) -> tuple[list[int], dict[int, float]]:
        blok = self._bloki.get(len(pytanie))
        norma = math.sqrt(sum(x * x for x in pytanie))
        if blok is None or not norma:
            return [], {}

        if np is None:
            q = [x / norma for x in pytanie]
            wszystkie = {i: sum(map(operator.mul, q, v)) for i, v in blok.items()}
            najlepsze = sorted(wszystkie, key=lambda i: (-wszystkie[i], i))[:ile]
            potrzebne = [*najlepsze, *(i for i in dodatkowe if i in wszystkie)]
            return najlepsze, {i: wszystkie[i] for i in potrzebne}

        ids, macierz = blok
        if not len(ids):
            return [], {}
        wyniki = macierz @ (np.asarray(pytanie, dtype=np.float32) / np.float32(norma))
        k = min(ile, len(ids))
        kandydaci = np.argpartition(-wyniki, k - 1)[:k]
        kandydaci = kandydaci[np.lexsort((ids[kandydaci], -wyniki[kandydaci]))]
        najlepsze = ids[kandydaci].tolist()
        indeksy = np.concatenate(
            (kandydaci, np.flatnonzero(np.isin(ids, np.asarray(dodatkowe, dtype=np.int64))))
        )
        return najlepsze, dict(zip(ids[indeksy].tolist(), wyniki[indeksy].tolist()))

    async def ranking(
        self,
        pytanie: Sequence[float],
        ile: int,
        dodatkowe: Sequence[int] = (),
    ) -> tuple[list[int], dict[int, float]]:
        """Zwraca id `ile` najbliższych fragmentów oraz podobieństwa dla nich i dla `dodatkowe`."""
        async with self._lock:
            wersja = self.baza.wersja
            if wersja != self._wersja:
                zmienione = set(self.baza.zmienione_wektory)
                if self.baza.sciezka == ":memory:":
                    bloki = self._odswiez(zmienione)
                else:
                    bloki = await asyncio.to_thread(self._odswiez, zmienione)
                self._bloki = bloki
                self._wersja = wersja
                self.baza.zmienione_wektory -= zmienione
            return await asyncio.to_thread(self._policz, pytanie, ile, dodatkowe)
