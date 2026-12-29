"""Maskowanie sekretów, reguły pomijania plików oraz dzielenie Markdowna na fragmenty.

Moduł korzysta wyłącznie z biblioteki standardowej, dzięki czemu może być współdzielony
między usługą serwerową (`pamiec/nextcloud.py`, `pamiec/indeks.py`) a zbieraczem (`pamiec/zbierz.py`).
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

ZAMIANA_SEKRETU = "[UKRYTO]"

DOZWOLONE_ROZSZ: frozenset[str] = frozenset({".md", ".txt"})  # zbieracz
DOZWOLONE_ROZSZ_SERWISU: frozenset[str] = DOZWOLONE_ROZSZ | {".pdf", ".docx"}  # Nextcloud
MAX_ROZMIAR_PLIKU = 500 * 1024  # 500 KiB (.md/.txt)
MAX_ROZMIAR_DOKUMENTU = 25 * 1024 * 1024  # .pdf/.docx

POMIJANE_SEGMENTY: frozenset[str] = frozenset({
    "sekrety",
    "secrets",
    "node_modules",
    "venv",
    "vendor",
    "bin",
    "obj",
    "dist",
    "build",
    "__pycache__",
    "site-packages",
    "photos",
    "kopia bazy metal-mix",
})

POMIJANE_SEGMENTY_ZBIERACZA: frozenset[str] = frozenset({
    ".git",
    ".pytest_cache",
    ".venv",
})

POMIJANE_FRAZY_NAZWY: tuple[str, ...] = (
    "haslo",
    "hasło",
    "password",
    "secret",
    "sekret",
    "token",
    ".env",
)

# --- Wzorce maskowania sekretów ---

_KLUCZ_PRYWATNY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
    r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
    re.IGNORECASE,
)

_DISCORD_WEBHOOK_RE = re.compile(
    r"https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[A-Za-z0-9_.-]+",
    re.IGNORECASE,
)

_URL_DANE_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@"
)

_TOKENY_ZNANE_RE = re.compile(
    r"(?:"
    r"\bgithub_pat_[A-Za-z0-9_]{10,}\b"
    r"|\bgh[pousr]_[A-Za-z0-9_]{10,}\b"
    r"|\bsk-(?:proj-|ant-api\d+-|live-|test-)?[A-Za-z0-9_-]{12,}\b"
    r"|\bAIza[0-9A-Za-z_-]{16,}\b"
    r"|\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b"
    r"|\bAGE-SECRET-KEY-[A-Za-z0-9]{10,}\b"
    r")",
)

_BEARER_RE = re.compile(
    r"\b(Bearer[ \t]+)(?!\[UKRYTO\])[A-Za-z0-9._~+/=-]{8,}",
    re.IGNORECASE,
)

_KLUCZ_SEKRETU = (
    r"[A-Za-z0-9_.-]*"
    r"(?:password|passwd|has[łl]o|api[_-]?key|secret|sekret|token|[_-]pass(?![A-Za-z0-9]))"
    r"[A-Za-z0-9_.-]*"
)

# Klucz z opcjonalnymi cudzysłowami / gwiazdkami / backtickami Markdowna.
_KLUCZ_DEKOR = rf"(?:[\"'`\x2a_]{{0,2}}{_KLUCZ_SEKRETU}[\"'`\x2a_]{{0,2}})"

# 1) Wartość w cudzysłowach lub backtickach po `:` albo `=`
_KV_CUDZYSLOW_RE = re.compile(
    rf"({_KLUCZ_DEKOR}[ \t]*[:=][ \t]*[\x2a_]{{0,2}}[ \t]*)(['\"`])([^'\"`\r\n]+)\2",
    re.IGNORECASE,
)

# 2) Wartość bez cudzysłowów po `=`
_KV_ROWNA_RE = re.compile(
    rf"({_KLUCZ_DEKOR}[ \t]*=[ \t]*)(?!['\"`]|\[UKRYTO)([^\s,;}}\]\r\n'\"`]+)",
    re.IGNORECASE,
)

# 3) Wartość bez cudzysłowów po `:` na początku linii (YAML / notatki Markdown, również ze spacjami)
_KV_LINIA_DWUKROPEK_RE = re.compile(
    rf"^([ \t]*(?:[-*+][ \t]+)?{_KLUCZ_DEKOR}[ \t]*:[ \t]*[\x2a_]{{0,2}}[ \t]*)(?!['\"`])([^\r\n]+)$",
    re.IGNORECASE | re.MULTILINE,
)

# 4) Wartość bez cudzysłowów po `:` w środku linii
_KV_SRODEK_DWUKROPEK_RE = re.compile(
    rf"({_KLUCZ_DEKOR}[ \t]*:[ \t]*[\x2a_]{{0,2}}[ \t]*)(?!['\"`]|\[UKRYTO)([^\s,;}}\]\r\n'\"`]+)",
    re.IGNORECASE,
)

# Zapis opisowy („Hasło do wifi: ...”, „PIN karty = ...”) i wiersze tabel („| hasło | ... |”).
_OPIS_SEKRETU_RE = re.compile(
    r"(\b(?:has[łl]\w{0,3}|passw(?:or)?d|pin|puk)\b[ \t]+[^:=|\r\n]{0,40}[:=|][ \t]*)(?!\[UKRYTO\])([^\r\n|]*[^\r\n| \t])",
    re.IGNORECASE,
)

# --- Nagłówki Markdown ---

_NAGLOWEK_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_OGR_KODU_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def czy_pominac_segment(
    segment: str,
    *,
    tryb_zbieracza: bool = False,
    dodatkowe: frozenset[str] = frozenset(),
) -> bool:
    """Sprawdza, czy dany segment ścieżki (katalog lub plik) powinien zostać pominięty."""
    czysty = segment.strip()
    if not czysty:
        return False
    if czysty.startswith("."):
        return True
    niski = czysty.casefold()
    if niski in POMIJANE_SEGMENTY or niski in dodatkowe:
        return True
    if tryb_zbieracza:
        if niski in POMIJANE_SEGMENTY_ZBIERACZA:
            return True
        if niski.endswith(".agy"):
            return True
    return False


def czy_wrazliwa_nazwa(nazwa: str) -> bool:
    """Czy nazwa pliku lub tytuł dokumentu zawiera frazę sugerującą sekrety."""
    niski = nazwa.casefold()
    return any(fraza in niski for fraza in POMIJANE_FRAZY_NAZWY)


def limit_rozmiaru(sciezka: str) -> int:
    rozsz = PurePosixPath(sciezka.casefold()).suffix
    return MAX_ROZMIAR_DOKUMENTU if rozsz in (".pdf", ".docx") else MAX_ROZMIAR_PLIKU


def czy_pominac_nazwe_pliku(nazwa: str, rozszerzenia: frozenset[str] = DOZWOLONE_ROZSZ) -> bool:
    """Sprawdza, czy nazwa pliku powinna zostać pominięta ze względu na rozszerzenie lub wrażliwą nazwę."""
    czysty = nazwa.strip()
    if not czysty or czysty.startswith("."):
        return True
    niski = czysty.casefold()
    if czy_wrazliwa_nazwa(niski):
        return True
    rozsz = PurePosixPath(niski).suffix
    return rozsz not in rozszerzenia


def czy_pominac_sciezke(
    sciezka: str,
    rozmiar: int | None = None,
    *,
    tryb_zbieracza: bool = False,
    rozszerzenia: frozenset[str] = DOZWOLONE_ROZSZ,
    dodatkowe: frozenset[str] = frozenset(),
) -> bool:
    """Wspólna funkcja reguł pomijania plików (dla serwisu Nextcloud i zbieracza na laptopie)."""
    znormalizowana = (sciezka or "").replace("\\", "/").strip("/")
    if not znormalizowana:
        return True
    segmenty = [s for s in znormalizowana.split("/") if s]
    if not segmenty:
        return True

    # Wszystkie katalogi na ścieżce muszą przejść filtr segmentów.
    for katalog in segmenty[:-1]:
        if czy_pominac_segment(katalog, tryb_zbieracza=tryb_zbieracza, dodatkowe=dodatkowe):
            return True

    nazwa = segmenty[-1]
    if czy_pominac_segment(nazwa, tryb_zbieracza=tryb_zbieracza, dodatkowe=dodatkowe):
        return True
    if czy_pominac_nazwe_pliku(nazwa, rozszerzenia):
        return True

    if rozmiar is not None and rozmiar > limit_rozmiaru(nazwa):
        return True

    return False


def zamaskuj(tekst: str) -> str:
    """Usuwa z tekstu wrażliwe dane przed zapisaniem w bazie lub wysłaniem do modelu."""
    if not tekst:
        return ""

    wynik = _KLUCZ_PRYWATNY_RE.sub(ZAMIANA_SEKRETU, tekst)
    wynik = _DISCORD_WEBHOOK_RE.sub(ZAMIANA_SEKRETU, wynik)
    wynik = _URL_DANE_RE.sub(rf"\1{ZAMIANA_SEKRETU}@", wynik)
    wynik = _TOKENY_ZNANE_RE.sub(ZAMIANA_SEKRETU, wynik)
    wynik = _BEARER_RE.sub(rf"\1{ZAMIANA_SEKRETU}", wynik)
    wynik = _OPIS_SEKRETU_RE.sub(rf"\1{ZAMIANA_SEKRETU}", wynik)

    wynik = _KV_CUDZYSLOW_RE.sub(rf"\1\2{ZAMIANA_SEKRETU}\2", wynik)
    wynik = _KV_ROWNA_RE.sub(rf"\1{ZAMIANA_SEKRETU}", wynik)

    def _podmien_linie(m: re.Match[str]) -> str:
        wartosc = m.group(2).strip()
        if not wartosc or wartosc == ZAMIANA_SEKRETU:
            return m.group(0)
        return f"{m.group(1)}{ZAMIANA_SEKRETU}"

    wynik = _KV_LINIA_DWUKROPEK_RE.sub(_podmien_linie, wynik)
    wynik = _KV_SRODEK_DWUKROPEK_RE.sub(rf"\1{ZAMIANA_SEKRETU}", wynik)
    return wynik


def _podziel_na_sekcje(tekst: str) -> list[tuple[str, str]]:
    """Dzieli tekst Markdown na sekcje (sciezka_naglowkow, tresc_sekcji), ignorując `#` w blokach kodu."""
    linie = tekst.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    stos: list[tuple[int, str]] = []
    biezace_linie: list[str] = []
    biezaca_sciezka = ""
    sekcje: list[tuple[str, str]] = []
    w_kodzie = False
    znacznik_kodu = ""

    def zapisz_sekcje() -> None:
        tresc = "\n".join(biezace_linie).strip()
        if tresc:
            sekcje.append((biezaca_sciezka, tresc))
        biezace_linie.clear()

    for linia in linie:
        m_kod = _OGR_KODU_RE.match(linia)
        if m_kod:
            ogrodzenie = m_kod.group(1)
            if not w_kodzie:
                w_kodzie = True
                znacznik_kodu = ogrodzenie[0] * len(ogrodzenie)
            elif ogrodzenie[0] == znacznik_kodu[0] and len(ogrodzenie) >= len(znacznik_kodu):
                w_kodzie = False
                znacznik_kodu = ""
            biezace_linie.append(linia)
            continue

        if not w_kodzie:
            m_nag = _NAGLOWEK_RE.match(linia)
            if m_nag:
                zapisz_sekcje()
                poziom = len(m_nag.group(1))
                tytul = m_nag.group(2).strip()
                while stos and stos[-1][0] >= poziom:
                    stos.pop()
                stos.append((poziom, tytul))
                biezaca_sciezka = " > ".join(h for _, h in stos)
                continue

        biezace_linie.append(linia)

    zapisz_sekcje()

    # Dokument złożony wyłącznie z nagłówków bez treści poniżej.
    if not sekcje and biezaca_sciezka:
        sekcje.append(("", biezaca_sciezka))

    return sekcje


def _podziel_na_akapity(tresc: str) -> list[str]:
    """Dzieli treść sekcji na akapity (puste linie), zachowując bloki kodu w całości."""
    linie = tresc.split("\n")
    akapity: list[str] = []
    bufor: list[str] = []
    w_kodzie = False
    znacznik_kodu = ""

    for linia in linie:
        m_kod = _OGR_KODU_RE.match(linia)
        if m_kod:
            ogrodzenie = m_kod.group(1)
            if not w_kodzie:
                w_kodzie = True
                znacznik_kodu = ogrodzenie[0] * len(ogrodzenie)
            elif ogrodzenie[0] == znacznik_kodu[0] and len(ogrodzenie) >= len(znacznik_kodu):
                w_kodzie = False
                znacznik_kodu = ""
            bufor.append(linia)
            continue

        if not w_kodzie and not linia.strip():
            if bufor:
                ak = "\n".join(bufor).strip()
                if ak:
                    akapity.append(ak)
                bufor.clear()
            continue

        bufor.append(linia)

    if bufor:
        ak = "\n".join(bufor).strip()
        if ak:
            akapity.append(ak)

    return akapity


def _wytnij_zakladke(tekst: str, zakladka: int) -> str:
    """Pobiera końcówkę tekstu o długości ~zakladka, starając się nie ciąć wyrazu w pół."""
    if zakladka <= 0 or not tekst:
        return ""
    if len(tekst) <= zakladka:
        return tekst
    ogon = tekst[-zakladka:]
    # Przesuń do pierwszej granicy białego znaku, żeby nie zaczynać od urwanego wyrazu.
    m = re.search(r"\s+", ogon)
    if m and m.end() < len(ogon) - 10:
        return ogon[m.end() :].strip()
    return ogon.strip()


def _podziel_dlugi_blok(blok: str, budzet: int, zakladka: int) -> list[str]:
    """Dzieli pojedynczy akapit dłuższy niż budżet na kawałki z zakładką."""
    czysty = blok.strip()
    if len(czysty) <= budzet:
        return [czysty] if czysty else []

    efekt_zakladka = min(zakladka, max(0, budzet // 3))
    wynik: list[str] = []
    start = 0
    dl = len(czysty)

    while start < dl:
        koniec = min(dl, start + budzet)
        if koniec < dl:
            okno = czysty[start:koniec]
            # Preferuj koniec linii, potem koniec zdania, potem spację.
            ciecie = -1
            prog = max(1, budzet // 2)
            pos_nl = okno.rfind("\n")
            if pos_nl >= prog:
                ciecie = start + pos_nl
            else:
                for sep in (". ", "! ", "? ", "; "):
                    pos_s = okno.rfind(sep)
                    if pos_s >= prog:
                        ciecie = start + pos_s + 1
                        break
                if ciecie < 0:
                    pos_sp = okno.rfind(" ")
                    if pos_sp >= prog:
                        ciecie = start + pos_sp
            if ciecie > start:
                koniec = ciecie

        kawalek = czysty[start:koniec].strip()
        if kawalek:
            wynik.append(kawalek)
        if koniec >= dl:
            break

        nowy_start = max(start + 1, koniec - efekt_zakladka)
        # Wyrównaj nowy_start do granicy słowa, jeśli nie cofniemy się za daleko.
        if nowy_start < dl and not czysty[nowy_start - 1].isspace():
            sp = czysty.find(" ", nowy_start, koniec)
            if sp != -1 and sp + 1 < koniec:
                nowy_start = sp + 1
        start = nowy_start

    return wynik


def potnij(tekst: str, rozmiar: int = 1200, zakladka: int = 150) -> list[str]:
    """Dzieli dokument Markdown na fragmenty (~1200 znaków, ~150 zakładki) z prefiksem ścieżki nagłówków."""
    if not tekst or not tekst.strip():
        return []

    sekcje = _podziel_na_sekcje(tekst)
    fragmenty: list[str] = []

    for sciezka_nagl, tresc_sekcji in sekcje:
        prefiks = f"{sciezka_nagl}\n\n" if sciezka_nagl else ""
        budzet = max(min(rozmiar, 200), rozmiar - len(prefiks))
        efekt_zakladka = min(zakladka, max(0, budzet // 3))

        akapity = _podziel_na_akapity(tresc_sekcji)
        if not akapity:
            continue

        aktualny = ""
        for akapit in akapity:
            if len(akapit) > budzet:
                if aktualny:
                    fragmenty.append(f"{prefiks}{aktualny}")
                    ogon = _wytnij_zakladke(aktualny, efekt_zakladka)
                    polaczony = f"{ogon}\n\n{akapit}" if ogon else akapit
                    aktualny = ""
                else:
                    polaczony = akapit
                kawalki = _podziel_dlugi_blok(polaczony, budzet, efekt_zakladka)
                if kawalki:
                    for k in kawalki[:-1]:
                        fragmenty.append(f"{prefiks}{k}")
                    aktualny = kawalki[-1]
                continue

            if not aktualny:
                aktualny = akapit
            elif len(aktualny) + 2 + len(akapit) <= budzet:
                aktualny = f"{aktualny}\n\n{akapit}"
            else:
                fragmenty.append(f"{prefiks}{aktualny}")
                ogon = _wytnij_zakladke(aktualny, efekt_zakladka)
                if ogon and len(ogon) + 2 + len(akapit) <= budzet:
                    aktualny = f"{ogon}\n\n{akapit}"
                else:
                    aktualny = akapit

        if aktualny:
            fragmenty.append(f"{prefiks}{aktualny}")

    return fragmenty
