"""Zbieracz notatek uruchamiany na laptopie (wyłącznie biblioteka standardowa).

Kopiuje wybrane pliki .md/.txt do folderu synchronizowanego z Nextcloudem po uprzednim
zamaskowaniu sekretów i zastosowaniu wspólnych reguł pomijania.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

# Umożliwia uruchomienie zarówno jako `python -m pamiec.zbierz`, jak i `python pamiec/zbierz.py`.
if __package__ in (None, ""):
    _ROOT = str(Path(__file__).resolve().parent.parent)
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

from pamiec.tekst import (
    DOZWOLONE_ROZSZ,
    czy_pominac_sciezke,
    czy_pominac_segment,
    zamaskuj,
)


@dataclass
class ZrodloKonfig:
    nazwa: str
    katalog: Path
    wzorce: tuple[str, ...]


@dataclass
class RaportZbierania:
    skopiowane: list[str] = field(default_factory=list)
    zaktualizowane: list[str] = field(default_factory=list)
    bez_zmian: int = 0
    usuniete: list[str] = field(default_factory=list)
    pominiete_zrodla: list[str] = field(default_factory=list)
    bledy: list[str] = field(default_factory=list)


def waliduj_nazwe_zrodla(nazwa: str) -> str:
    """Sprawdza bezpieczeństwo nazwy źródła (odrzuca separatory ścieżek i `..`)."""
    if not isinstance(nazwa, str):
        raise ValueError("Nazwa źródła musi być napisem.")
    czysta = nazwa.strip()
    if not czysta:
        raise ValueError("Nazwa źródła nie może być pusta.")
    if (
        "/" in czysta
        or "\\" in czysta
        or ".." in czysta
        or "\x00" in czysta
        or ":" in czysta
        or czysta in (".", "..")
        or Path(czysta).is_absolute()
    ):
        raise ValueError(f"Nieprawidłowa nazwa źródła (niedozwolone znaki lub '..'): {nazwa!r}")
    return czysta


def wczytaj_konfig(sciezka: str | Path) -> tuple[Path, list[ZrodloKonfig]]:
    """Wczytuje i waliduje plik konfiguracyjny JSON dla zbieracza."""
    p = Path(sciezka)
    dane = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(dane, dict):
        raise ValueError("Plik konfiguracyjny musi być obiektem JSON.")

    cel_raw = dane.get("cel")
    if not isinstance(cel_raw, str) or not cel_raw.strip():
        raise ValueError("Brak pola 'cel' w konfiguracji.")
    cel = Path(cel_raw).expanduser()

    zrodla_raw = dane.get("zrodla")
    if not isinstance(zrodla_raw, list):
        raise ValueError("Pole 'zrodla' musi być listą.")

    zrodla: list[ZrodloKonfig] = []
    widziane_nazwy: set[str] = set()
    for elem in zrodla_raw:
        if not isinstance(elem, dict):
            raise ValueError("Każdy wpis w 'zrodla' musi być obiektem JSON.")
        nazwa = waliduj_nazwe_zrodla(elem.get("nazwa", ""))
        klucz_nazwy = nazwa.casefold()
        if klucz_nazwy in widziane_nazwy:
            raise ValueError(f"Powtórzona nazwa źródła w konfiguracji: {nazwa!r}")
        widziane_nazwy.add(klucz_nazwy)

        katalog_raw = elem.get("katalog")
        if not isinstance(katalog_raw, str) or not katalog_raw.strip():
            raise ValueError(f"Brak pola 'katalog' dla źródła {nazwa!r}.")
        katalog = Path(katalog_raw).expanduser()

        wzorce_raw = elem.get("wzorce", ["**/*.md", "**/*.txt"])
        if not isinstance(wzorce_raw, list) or not all(isinstance(w, str) and w.strip() for w in wzorce_raw):
            raise ValueError(f"Nieprawidłowe pole 'wzorce' dla źródła {nazwa!r}.")

        zrodla.append(ZrodloKonfig(nazwa=nazwa, katalog=katalog, wzorce=tuple(wzorce_raw)))

    return cel, zrodla


def _wzorzec_na_regex(wzorzec: str) -> re.Pattern[str]:
    """Kompiluje wzorzec glob (w tym `**/`) do wyrażenia regularnego dla ścieżek POSIX."""
    w = wzorzec.replace("\\", "/").strip()
    while w.startswith("./"):
        w = w[2:]
    w = w.lstrip("/")

    czesci: list[str] = ["^"]
    i = 0
    n = len(w)
    while i < n:
        if w[i : i + 3] == "**/":
            czesci.append("(?:.+/)?")
            i += 3
        elif w[i : i + 2] == "**":
            czesci.append(".*")
            i += 2
        elif w[i] == "*":
            czesci.append("[^/]*")
            i += 1
        elif w[i] == "?":
            czesci.append("[^/]")
            i += 1
        elif w[i] == "[":
            j = w.find("]", i + 1)
            if j == -1:
                czesci.append(re.escape("["))
                i += 1
            else:
                klasa = w[i + 1 : j]
                if klasa.startswith("!"):
                    klasa = "^" + klasa[1:]
                czesci.append(f"[{klasa}]")
                i = j + 1
        else:
            czesci.append(re.escape(w[i]))
            i += 1
    czesci.append("$")
    return re.compile("".join(czesci), re.IGNORECASE)


def pasuje_do_wzorcow(rel_posix: str, wzorce: Sequence[str]) -> bool:
    """Sprawdza, czy ścieżka względna POSIX pasuje do co najmniej jednego wzorca glob."""
    return any(_wzorzec_na_regex(w).match(rel_posix) for w in wzorce)


def _czytaj_tekst(sciezka: Path) -> str:
    dane = sciezka.read_bytes()
    try:
        return dane.decode("utf-8-sig")
    except UnicodeDecodeError:
        return dane.decode("utf-8", errors="replace")


def _usun_puste_podkatalogi(katalog_bazowy: Path) -> None:
    """Usuwa puste podkatalogi wyłącznie wewnątrz `katalog_bazowy` (nigdy sam katalog bazowy)."""
    if not katalog_bazowy.is_dir():
        return
    baza_resolved = katalog_bazowy.resolve()
    for root, dirs, files in os.walk(katalog_bazowy, topdown=False, followlinks=False):
        biezacy = Path(root)
        if biezacy.resolve() == baza_resolved:
            continue
        if not dirs and not files:
            try:
                if biezacy.resolve().is_relative_to(baza_resolved):
                    biezacy.rmdir()
            except OSError:
                pass


def zbierz(
    cel: Path,
    zrodla: Sequence[ZrodloKonfig],
    *,
    sucho: bool = False,
    wypisz: Any = print,
) -> RaportZbierania:
    """Wykonuje synchronizację źródeł do katalogu docelowego."""
    raport = RaportZbierania()
    cel_resolved = cel.resolve()

    for zr in zrodla:
        # Ponowna walidacja na wypadek wywołania bezpośrednio z kodu Pythona.
        nazwa = waliduj_nazwe_zrodla(zr.nazwa)
        cel_zrodla = cel / nazwa
        if cel_zrodla.resolve().parent != cel_resolved:
            raise ValueError(f"Katalog docelowy wychodzi poza 'cel': {cel_zrodla}")

        if not zr.katalog.is_dir():
            komunikat = f"Ostrzeżenie: katalog źródłowy nie istnieje, pomijam '{nazwa}': {zr.katalog}"
            raport.pominiete_zrodla.append(nazwa)
            if wypisz is not None:
                wypisz(komunikat)
            continue

        skompilowane = [_wzorzec_na_regex(w) for w in zr.wzorce]
        oczekiwane_rel: set[str] = set()
        cel_zrodla_resolved = cel_zrodla.resolve()

        for root, dirnames, filenames in os.walk(zr.katalog, topdown=True, followlinks=False):
            # Odcinamy pomijane katalogi w miejscu, aby w ogóle do nich nie wchodzić.
            dirnames[:] = [
                d
                for d in sorted(dirnames)
                if not czy_pominac_segment(d, tryb_zbieracza=True)
            ]

            for fname in sorted(filenames):
                src_path = Path(root) / fname
                if src_path.is_symlink():
                    continue
                rel_path = src_path.relative_to(zr.katalog)
                rel_posix = PurePosixPath(*rel_path.parts).as_posix()

                if not any(rx.match(rel_posix) for rx in skompilowane):
                    continue

                try:
                    rozmiar = src_path.stat().st_size
                except OSError as exc:
                    raport.bledy.append(f"{rel_posix}: {exc}")
                    continue

                if czy_pominac_sciezke(rel_posix, rozmiar=rozmiar, tryb_zbieracza=True):
                    continue

                oczekiwane_rel.add(rel_posix)
                dst_path = cel_zrodla / rel_path
                if not dst_path.resolve().is_relative_to(cel_zrodla_resolved):
                    raport.bledy.append(f"Odrzucono ścieżkę poza celem: {rel_posix}")
                    continue

                try:
                    tresc = _czytaj_tekst(src_path)
                except OSError as exc:
                    raport.bledy.append(f"{rel_posix}: {exc}")
                    continue

                nowe_bajty = zamaskuj(tresc).encode("utf-8")
                istnieje = dst_path.is_file()
                if istnieje:
                    try:
                        if dst_path.read_bytes() == nowe_bajty:
                            raport.bez_zmian += 1
                            continue
                    except OSError:
                        pass

                etykieta = f"{nazwa}/{rel_posix}"
                if istnieje:
                    raport.zaktualizowane.append(etykieta)
                    akcja = "ZAKTUALIZUJ"
                else:
                    raport.skopiowane.append(etykieta)
                    akcja = "KOPIUJ"

                if sucho:
                    if wypisz is not None:
                        wypisz(f"[SUCHO] {akcja}: {etykieta}")
                else:
                    dst_path.parent.mkdir(parents=True, exist_ok=True)
                    dst_path.write_bytes(nowe_bajty)
                    if wypisz is not None:
                        wypisz(f"{akcja}: {etykieta}")

        # Usuwanie nieaktualnych plików wyłącznie wewnątrz cel/<nazwa> i wyłącznie .md/.txt.
        if cel_zrodla.is_dir():
            for root, _dirs, filenames in os.walk(cel_zrodla, topdown=True, followlinks=False):
                for fname in sorted(filenames):
                    dst_path = Path(root) / fname
                    if dst_path.is_symlink():
                        continue
                    if dst_path.suffix.casefold() not in DOZWOLONE_ROZSZ:
                        continue
                    if not dst_path.resolve().is_relative_to(cel_zrodla_resolved):
                        continue
                    rel_path = dst_path.relative_to(cel_zrodla)
                    rel_posix = PurePosixPath(*rel_path.parts).as_posix()
                    if rel_posix not in oczekiwane_rel:
                        etykieta = f"{nazwa}/{rel_posix}"
                        raport.usuniete.append(etykieta)
                        if sucho:
                            if wypisz is not None:
                                wypisz(f"[SUCHO] USUŃ: {etykieta}")
                        else:
                            dst_path.unlink(missing_ok=True)
                            if wypisz is not None:
                                wypisz(f"USUŃ: {etykieta}")
            if not sucho:
                _usun_puste_podkatalogi(cel_zrodla)

    return raport


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Zbiera i maskuje notatki (.md/.txt) do katalogu Pamięci domowej."
    )
    parser.add_argument("konfig", help="Ścieżka do pliku konfiguracyjnego JSON.")
    parser.add_argument(
        "--sucho",
        action="store_true",
        help="Tryb próbny: wypisuje planowane zmiany bez zapisu i usuwania plików.",
    )
    args = parser.parse_args(argv)

    try:
        cel, zrodla = wczytaj_konfig(args.konfig)
        raport = zbierz(cel, zrodla, sucho=args.sucho)
    except Exception as exc:
        print(f"Błąd: {exc}", file=sys.stderr)
        return 1

    print(
        f"Podsumowanie: nowe={len(raport.skopiowane)}, zaktualizowane={len(raport.zaktualizowane)}, "
        f"bez_zmian={raport.bez_zmian}, usunięte={len(raport.usuniete)}, "
        f"pominięte_źródła={len(raport.pominiete_zrodla)}, błędy={len(raport.bledy)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
