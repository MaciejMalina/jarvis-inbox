"""Deterministyczne reguły rozpoznawania kategorii i terminów po polsku."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Sequence


@dataclass
class Wynik:
    kategoria: str | None
    tytul: str
    termin: str | None
    pewne: bool


_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_TYLKO_LINK_RE = re.compile(r"^\s*https?://\S+\s*$", re.IGNORECASE)

_DNI_TYGODNIA: dict[str, int] = {
    "poniedziałek": 0,
    "poniedziałku": 0,
    "poniedzialek": 0,
    "poniedzialku": 0,
    "wtorek": 1,
    "wtorku": 1,
    "środa": 2,
    "środę": 2,
    "środe": 2,
    "środzie": 2,
    "środy": 2,
    "sroda": 2,
    "srode": 2,
    "srodzie": 2,
    "srody": 2,
    "czwartek": 3,
    "czwartku": 3,
    "piątek": 4,
    "piątku": 4,
    "piatek": 4,
    "piatku": 4,
    "sobota": 5,
    "sobotę": 5,
    "sobote": 5,
    "sobocie": 5,
    "soboty": 5,
    "niedziela": 6,
    "niedzielę": 6,
    "niedziele": 6,
    "niedzieli": 6,
}

_MIESIACE: dict[str, int] = {
    "stycznia": 1,
    "styczeń": 1,
    "styczen": 1,
    "lutego": 2,
    "luty": 2,
    "marca": 3,
    "marzec": 3,
    "kwietnia": 4,
    "kwiecień": 4,
    "kwiecien": 4,
    "maja": 5,
    "maj": 5,
    "czerwca": 6,
    "czerwiec": 6,
    "lipca": 7,
    "lipiec": 7,
    "sierpnia": 8,
    "sierpień": 8,
    "sierpien": 8,
    "września": 9,
    "wrzesień": 9,
    "wrzesnia": 9,
    "wrzesien": 9,
    "października": 10,
    "październik": 10,
    "pazdziernika": 10,
    "pazdziernik": 10,
    "listopada": 11,
    "listopad": 11,
    "grudnia": 12,
    "grudzień": 12,
    "grudzien": 12,
}

_WZGLEDNE_RE = re.compile(
    r"(?<!\w)(?:(?:na|do|od)\s+)?(dzisiaj|dziś|dzis|jutro|pojutrze)(?!\w)",
    re.IGNORECASE,
)
_KONIEC_ROKU_RE = re.compile(
    r"(?<!\w)(?:do\s+)?ko[ńn]ca\s+roku(?!\w)",
    re.IGNORECASE,
)
_DZIEN_TYG_WZOR = "|".join(sorted(_DNI_TYGODNIA, key=len, reverse=True))
_DZIEN_TYG_RE = re.compile(
    rf"(?<!\w)(?:(?:w|we|na|do|od)\s+)?"
    rf"(?:(przyszł(?:y|ą|a|ym|ego)|przyszly|przyszla|ten|tę|te|najbliższ(?:y|ą|a)|najblizsz(?:y|a))\s+)?"
    rf"({_DZIEN_TYG_WZOR})(?!\w)",
    re.IGNORECASE,
)
_MIESIAC_WZOR = "|".join(sorted(_MIESIACE, key=len, reverse=True))
_DATA_SLOWNIE_RE = re.compile(
    rf"(?<![\w.-])(?:(?:w|we|na|do|od)\s+)?([0-3]?\d)\s+({_MIESIAC_WZOR})(?!\w)"
    rf"(?:\s+(20\d{{2}})(?:\s*r\.?)?)?",
    re.IGNORECASE,
)
_DATA_ISO_RE = re.compile(
    r"(?<![\w.-])(?:(?:w|na|do|od)\s+)?(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?![\w.-])",
    re.IGNORECASE,
)
_DATA_KROPKI_RE = re.compile(
    r"(?<![\w./-])(?:(?:w|na|do|od)\s+)?([0-3]?\d)\.(0[1-9]|1[0-2])(?:\.(20\d{2}))?"
    r"(?![\w.,/-])",
    re.IGNORECASE,
)

# Słowa wskazujące, że liczba to miara/kwota/identyfikator, a nie data lub godzina.
_JEDNOSTKI_PO_RE = re.compile(
    r"^\s*(?:minut\w*|min\b|sekund\w*|sek\b|godzin\w*|dni\w*|dzie[ńn]\b|tyg\w*|"
    r"miesi[ąaęe]\w*|lat\w*|rok\w*|zł\w*|zl\w*|pln\b|eur\b|usd\b|%|procent\w*|"
    r"kg\b|dkg\b|g\b|mg\b|cm\b|mm\b|km\b|m\b|l\b|ml\b|gb\b|mb\b|kb\b|tb\b|"
    r"szt\w*|os[óo]b\w*|porcj\w*|raz\w*|punkt\w*|stopni\w*|st\.|pi[ęe]tr\w*|"
    r"szafk\w*|numer\w*|nr\b|urodzin\w*|bilet\w*|miejsc\w*|kilo\w*|litr\w*|metr\w*)",
    re.IGNORECASE,
)
_ETYKIETA_PRZED_RE = re.compile(
    r"(?:wersj[aęi]|wer\.|v\.|nr|numer|pkt|punkt|rozdzia[łl]|szafk[aęi]|rozmiar|cena|kwota|suma)\s*$",
    re.IGNORECASE,
)

_PORA_DNIA = r"(rano|wieczorem|po\s+południu|po\s+poludniu|w\s+nocy)"
_GODZ_DWUKROPEK_RE = re.compile(
    rf"(?<![\w:.-])(?:(?:o|od|na|do)\s+)?(?:godz(?:in[ieaę])?\.?\s*)?"
    rf"([01]?\d|2[0-3]):([0-5]\d)(?!\d|:\d)(?:\s*{_PORA_DNIA})?(?!\w)",
    re.IGNORECASE,
)
_GODZ_SLOWNIE_RE = re.compile(
    rf"(?<![\w.-])(?:(?:o|od|na|do)\s+)?godz(?:in[ieaę])?\.?\s*"
    rf"([01]?\d|2[0-3])(?![\w:,.-])(?:\s*{_PORA_DNIA})?(?!\w)",
    re.IGNORECASE,
)
_GODZ_PRZYIMEK_RE = re.compile(
    rf"(?<![\w.-])(o|od|na)\s+([01]?\d|2[0-3])(?:\s*{_PORA_DNIA})?(?![\w:,.-])",
    re.IGNORECASE,
)
_POLNOC_POLUDNIE_RE = re.compile(
    r"(?<!\w)(o\s+p[óo][łl]nocy|w\s+po[łl]udnie)(?!\w)",
    re.IGNORECASE,
)

# Reguły klasyfikacji kategorii.
_PYTANIE_START_RE = re.compile(
    r"^\s*(?:kiedy|co|ile|gdzie|jaki|jaka|jakie|jak[ąa]|jakiego|czy|kto|kt[óo]r[yae])\b",
    re.IGNORECASE,
)
_SCHOWEK_RE = re.compile(
    r"(?:^\s*(?:na\s+(?:pc|komputer|kompa|laptopa?|telefon|tel)\s*:|schowek\s*:)|"
    r"\b(?:skopiuj|wy[śs]lij|wrzu[ćc]|prze[śs]lij)\s+(?:mi\s+)?(?:to\s+)?na\s+"
    r"(?:pc|komputer|kompa|laptopa?|telefon|tel|schowek)\b)",
    re.IGNORECASE,
)
_FILM_LINK_RE = re.compile(r"https?://(?:www\.|m\.)?(?:filmweb\.pl|imdb\.com)/\S*", re.IGNORECASE)
_FILM_RE = re.compile(
    r"(?:^\s*(?:film|serial)\s*:|"
    r"\b(?:do\s+obejrzenia|obejrze[ćc]|obejrzyj|"
    r"(?:pobierz|[śs]ci[ąa]gnij)\s+(?:film|serial))\b)",
    re.IGNORECASE,
)
_ZADANIE_RE = re.compile(
    r"(?:\bprzypomnij\b|"
    r"^\s*(?:kup(?:i[ćc])?|dokup|dopisz\s+do\s+zakup[óo]w|dodaj\s+do\s+zakup[óo]w|"
    r"do\s+kupienia|zakupy\s*:|todo\s*:|zadanie\s*:)\b|"
    r"\b(?:musz[ęe]|trzeba|nale[żz]y|powinienem|powinnam|mam\s+do\s+zrobienia)\b)",
    re.IGNORECASE,
)
_NOTATKA_RE = re.compile(
    r"\b(?:zapami[ęe]taj|pomys[łl]|notatka)\b",
    re.IGNORECASE,
)

_PRZYPOMNIJ_PREFIKS_RE = re.compile(
    r"^\s*przypomnij(?:\s+mi)?(?:\s*,?\s*[żz]eby)?\b\s*",
    re.IGNORECASE,
)
PAPERLESS_ROZSZ: frozenset[str] = frozenset({
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".tif",
    ".tiff",
    ".webp",
    ".gif",
})
PAPERLESS_MIME: frozenset[str] = frozenset({
    "application/pdf",
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/tiff",
    "image/webp",
    "image/gif",
})


def _zamaskuj_url(tekst: str) -> str:
    """Zastępuje URL spacjami tej samej długości, aby zachować indeksy znaków."""
    return _URL_RE.sub(lambda m: " " * len(m.group(0)), tekst)


def _zamaskuj_zakres(tekst: str, start: int, end: int) -> str:
    return tekst[:start] + (" " * (end - start)) + tekst[end:]


def _bezpieczna_data(rok: int | None, miesiac: int, dzien: int, dzis: date) -> date | None:
    if rok is not None:
        try:
            return date(rok, miesiac, dzien)
        except ValueError:
            return None
    for przesuniecie in range(0, 5):
        try:
            kandydat = date(dzis.year + przesuniecie, miesiac, dzien)
        except ValueError:
            continue
        if kandydat >= dzis:
            return kandydat
    return None


def _znajdz_date(zamaskowany: str, dzis: date) -> tuple[date, tuple[int, int]] | None:
    m = _KONIEC_ROKU_RE.search(zamaskowany)
    if m:
        return date(dzis.year, 12, 31), m.span()

    m = _WZGLEDNE_RE.search(zamaskowany)
    if m:
        slowo = m.group(1).lower()
        przes = 0 if slowo.startswith("dzi") else (1 if slowo == "jutro" else 2)
        return dzis + timedelta(days=przes), m.span()

    m = _DZIEN_TYG_RE.search(zamaskowany)
    if m:
        modyfikator = (m.group(1) or "").lower()
        dzien_tyg = _DNI_TYGODNIA[m.group(2).lower()]
        delta = (dzien_tyg - dzis.weekday()) % 7
        if delta == 0:
            delta = 7
        if modyfikator.startswith("przysz"):
            delta += 7
        return dzis + timedelta(days=delta), m.span()

    for m in _DATA_SLOWNIE_RE.finditer(zamaskowany):
        dzien = int(m.group(1))
        miesiac = _MIESIACE[m.group(2).lower()]
        rok = int(m.group(3)) if m.group(3) else None
        wynik = _bezpieczna_data(rok, miesiac, dzien, dzis)
        if wynik is not None:
            return wynik, m.span()

    for m in _DATA_ISO_RE.finditer(zamaskowany):
        wynik = _bezpieczna_data(int(m.group(1)), int(m.group(2)), int(m.group(3)), dzis)
        if wynik is not None:
            return wynik, m.span()

    for m in _DATA_KROPKI_RE.finditer(zamaskowany):
        przed = zamaskowany[: m.start()]
        po = zamaskowany[m.end() :]
        if _ETYKIETA_PRZED_RE.search(przed) or _JEDNOSTKI_PO_RE.match(po):
            continue
        dzien = int(m.group(1))
        miesiac = int(m.group(2))
        rok = int(m.group(3)) if m.group(3) else None
        wynik = _bezpieczna_data(rok, miesiac, dzien, dzis)
        if wynik is not None:
            return wynik, m.span()

    return None


def _dostosuj_pore(godzina: int, pora: str | None) -> int:
    if not pora:
        return godzina
    p = pora.lower()
    if ("wieczor" in p or "południ" in p or "poludni" in p) and 1 <= godzina <= 11:
        return godzina + 12
    if "nocy" in p and godzina == 12:
        return 0
    return godzina


def _znajdz_godzine(
    zamaskowany: str, ma_date: bool
) -> tuple[tuple[int, int], tuple[int, int]] | None:
    for m in _GODZ_DWUKROPEK_RE.finditer(zamaskowany):
        po = zamaskowany[m.end() :]
        if _JEDNOSTKI_PO_RE.match(po):
            continue
        godz = _dostosuj_pore(int(m.group(1)), m.group(3))
        minuta = int(m.group(2))
        return (godz, minuta), m.span()

    for m in _GODZ_SLOWNIE_RE.finditer(zamaskowany):
        po = zamaskowany[m.end() :]
        if _JEDNOSTKI_PO_RE.match(po):
            continue
        godz = _dostosuj_pore(int(m.group(1)), m.group(2))
        return (godz, 0), m.span()

    for m in _GODZ_PRZYIMEK_RE.finditer(zamaskowany):
        przyimek = m.group(1).lower()
        godz_raw = int(m.group(2))
        pora = m.group(3)
        po = zamaskowany[m.end() :]
        if _JEDNOSTKI_PO_RE.match(po):
            continue
        # Samo "na <liczba>" bez daty i bez pory dnia łatwo pomylić z liczbą sztuk/osób.
        if przyimek == "na" and not ma_date and not pora:
            continue
        godz = _dostosuj_pore(godz_raw, pora)
        return (godz, 0), m.span()

    m = _POLNOC_POLUDNIE_RE.search(zamaskowany)
    if m:
        if "połudn" in m.group(1).lower() or "poludn" in m.group(1).lower():
            return (12, 0), m.span()
        return (0, 0), m.span()

    return None


def _usun_zakresy(tekst: str, zakresy: list[tuple[int, int]]) -> str:
    if not zakresy:
        return re.sub(r"\s+", " ", tekst).strip()
    wynik = tekst
    for start, end in sorted(zakresy, reverse=True):
        wynik = wynik[:start] + " " + wynik[end:]
    wynik = re.sub(r"\s+", " ", wynik).strip()
    wynik = re.sub(r"^[,;:\-–—]+\s*", "", wynik)
    wynik = re.sub(r"\s*[,;:\-–—]+$", "", wynik)
    return wynik.strip()


def parsuj_termin(tekst: str, teraz: datetime) -> tuple[str | None, str]:
    """Wyciąga polski termin (datę i/lub godzinę) i zwraca (termin_iso | None, tekst_bez_frazy)."""
    dzis = teraz.date()
    roboczy = _zamaskuj_url(tekst)
    zakresy: list[tuple[int, int]] = []

    znaleziona_data = _znajdz_date(roboczy, dzis)
    data_val: date | None = None
    if znaleziona_data is not None:
        data_val, span_d = znaleziona_data
        zakresy.append(span_d)
        roboczy = _zamaskuj_zakres(roboczy, *span_d)

    znaleziona_godz = _znajdz_godzine(roboczy, ma_date=data_val is not None)
    godz_val: tuple[int, int] | None = None
    if znaleziona_godz is not None:
        godz_val, span_g = znaleziona_godz
        zakresy.append(span_g)

    if data_val is None and godz_val is None:
        return None, re.sub(r"\s+", " ", tekst).strip()

    if godz_val is not None:
        d = data_val or dzis
        termin = f"{d:%Y-%m-%d}T{godz_val[0]:02d}:{godz_val[1]:02d}"
    else:
        assert data_val is not None
        termin = f"{data_val:%Y-%m-%d}"

    return termin, _usun_zakresy(tekst, zakresy)


def _wyczysc_tytul(tekst: str, zapasowy: str) -> str:
    t = _PRZYPOMNIJ_PREFIKS_RE.sub("", tekst)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^[,;:\-–—]+\s*", "", t).strip()
    if not t:
        t = re.sub(r"\s+", " ", zapasowy).strip()
    return t[:300]


def _normalizuj_pliki(pliki: Sequence[Any] | None) -> list[tuple[str, str]]:
    wynik: list[tuple[str, str]] = []
    for p in pliki or ():
        if isinstance(p, dict):
            wynik.append((str(p.get("nazwa", "")), str(p.get("mime", ""))))
        elif isinstance(p, (tuple, list)) and len(p) >= 2:
            wynik.append((str(p[0]), str(p[1])))
    return wynik


def czy_plik_do_paperless(nazwa: str, mime: str, pozwol_txt: bool = False) -> bool:
    """Sprawdza, czy plik jest obsługiwany przez Paperless (HEIC i inne traktujemy jako zwykły plik)."""
    n = (nazwa or "").strip().lower()
    kropka = n.rfind(".")
    rozsz = n[kropka:] if kropka > 0 and "/" not in n[kropka:] and "\\" not in n[kropka:] else ""
    m = (mime or "").split(";", 1)[0].strip().lower()
    if rozsz:
        if rozsz in PAPERLESS_ROZSZ:
            return True
        if pozwol_txt and rozsz == ".txt":
            return True
        return False
    if m in PAPERLESS_MIME:
        return True
    if pozwol_txt and m == "text/plain":
        return True
    return False


def _czy_dokument_plik(nazwa: str, mime: str) -> bool:
    return czy_plik_do_paperless(nazwa, mime, pozwol_txt=False)


def rozpoznaj(
    tekst: str,
    teraz: datetime,
    pliki: Sequence[tuple[str, str]] | None = None,
) -> Wynik:
    """Klasyfikuje zgłoszenie deterministycznymi regułami. Niepewne zwraca z kategoria=None, pewne=False."""
    czysty = re.sub(r"\s+", " ", tekst or "").strip()
    lista_plikow = _normalizuj_pliki(pliki)

    # 1. Załączniki: PDF i obrazy -> dokument, pozostałe -> plik.
    if lista_plikow:
        kat = "dokument" if any(_czy_dokument_plik(n, m) for n, m in lista_plikow) else "plik"
        zapas = ", ".join(n for n, _ in lista_plikow if n) or "załącznik"
        tytul = _wyczysc_tytul(czysty, zapas)
        return Wynik(kategoria=kat, tytul=tytul, termin=None, pewne=True)

    # 2. Pytania (znak zapytania na początku/końcu lub słowo pytające na początku).
    if czysty.startswith("?"):
        bez_znaku = czysty.lstrip("?").strip()
        if bez_znaku:
            return Wynik(kategoria="pytanie", tytul=bez_znaku[:300], termin=None, pewne=True)
    if czysty.endswith("?") or _PYTANIE_START_RE.search(czysty):
        return Wynik(kategoria="pytanie", tytul=czysty[:300], termin=None, pewne=True)

    # 3. Schowek (przesłanie tekstu/linku na urządzenie).
    if _SCHOWEK_RE.search(czysty):
        return Wynik(kategoria="schowek", tytul=czysty[:300], termin=None, pewne=True)

    # 4. Filmy i seriale.
    if _FILM_LINK_RE.search(czysty) or _FILM_RE.search(czysty):
        return Wynik(kategoria="film", tytul=czysty[:300], termin=None, pewne=True)

    # Parsowanie terminu — potrzebne zarówno dla pewnych zadań/kalendarza, jak i niepewnych.
    termin, bez_terminu = parsuj_termin(czysty, teraz)
    tytul = _wyczysc_tytul(bez_terminu, czysty)

    # 5. Jednoznaczne zadania / przypomnienia / zakupy (przed kalendarzem!).
    if _ZADANIE_RE.search(czysty):
        return Wynik(kategoria="zadanie", tytul=tytul, termin=termin, pewne=True)

    # 6. Kalendarz: data + godzina bez prefiksu przypomnienia/zadania.
    if termin is not None and "T" in termin:
        return Wynik(kategoria="kalendarz", tytul=tytul, termin=termin, pewne=True)

    # 7. Notatka: jawne słowa kluczowe lub sam link.
    if _NOTATKA_RE.search(czysty) or _TYLKO_LINK_RE.match(czysty):
        return Wynik(kategoria="notatka", tytul=czysty[:300], termin=None, pewne=True)

    # 8. Resztę rozstrzyga model (ale termin zachowujemy z reguł).
    return Wynik(kategoria=None, tytul=tytul, termin=termin, pewne=False)
