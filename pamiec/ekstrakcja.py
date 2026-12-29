"""Wyciąganie tekstu z PDF i DOCX (funkcje synchroniczne — wywoływać przez asyncio.to_thread)."""

from __future__ import annotations

import io
import logging
import re
import xml.etree.ElementTree as ET
import zipfile

log = logging.getLogger(__name__)

MAX_ZNAKOW = 200_000
MAX_ROZMIAR_XML = 50 * 1024 * 1024  # rozpakowany word/document.xml (ochrona przed bombą zip)

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_POWTORKI_RE = re.compile(r"([._\-·…])\1{8,}")
_DLUGI_CIAG_RE = re.compile(r"[A-Za-z0-9_.-]{4000}(?=[A-Za-z0-9_.-])")


class BrakTekstu(Exception):
    """Plik jest poprawny, ale nie zawiera tekstu (np. skan bez OCR)."""


class UszkodzonyPlik(Exception):
    """Pliku nie da się odczytać; ponowna próba ma sens dopiero po jego zmianie."""


def uporzadkuj(tekst: str) -> str:
    """Przycina tekst do limitu i rozbija ciągi, na których wyrażenia maskujące działałyby kwadratowo."""
    czysty = tekst[:MAX_ZNAKOW].replace("\x00", "")
    czysty = _POWTORKI_RE.sub(r"\1\1\1", czysty)
    return _DLUGI_CIAG_RE.sub(r"\g<0> ", czysty)


def _tekst_pdf(dane: bytes) -> str:
    from pypdf import PdfReader  # brak pakietu to błąd instalacji, nie uszkodzony plik

    try:
        czytnik = PdfReader(io.BytesIO(dane))
        if czytnik.is_encrypted:
            czytnik.decrypt("")
        strony: list[str] = []
        dlugosc = 0
        for strona in czytnik.pages:
            try:
                tekst = (strona.extract_text() or "").strip()
            except Exception as exc:
                log.debug("Nie udało się odczytać strony PDF: %s", exc)
                continue
            if not tekst:
                continue
            strony.append(tekst)
            dlugosc += len(tekst)
            if dlugosc >= MAX_ZNAKOW:
                break
    except MemoryError:
        raise
    except Exception as exc:
        raise UszkodzonyPlik(f"Uszkodzony PDF: {type(exc).__name__}") from exc
    return "\n\n".join(strony)


def _tekst_docx(dane: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(dane)) as archiwum:
            with archiwum.open("word/document.xml") as plik:
                xml = plik.read(MAX_ROZMIAR_XML + 1)
        if len(xml) > MAX_ROZMIAR_XML or b"<!DOCTYPE" in xml:
            raise UszkodzonyPlik("Niedozwolona zawartość DOCX.")

        akapity: list[str] = []
        dlugosc = 0
        for _, el in ET.iterparse(io.BytesIO(xml)):
            if el.tag != f"{_W}p":
                continue
            czesci: list[str] = []
            for dziecko in el.iter():
                if dziecko.tag == f"{_W}t":
                    czesci.append(dziecko.text or "")
                elif dziecko.tag == f"{_W}tab":
                    czesci.append("\t")
                elif dziecko.tag in (f"{_W}br", f"{_W}cr"):
                    czesci.append("\n")
            el.clear()
            akapit = "".join(czesci).strip()
            if akapit:
                akapity.append(akapit)
                dlugosc += len(akapit)
                if dlugosc >= MAX_ZNAKOW:
                    break
    except (UszkodzonyPlik, MemoryError):
        raise
    except Exception as exc:
        raise UszkodzonyPlik(f"Uszkodzony DOCX: {type(exc).__name__}") from exc
    return "\n\n".join(akapity)


def wyciagnij_tekst(rozszerzenie: str, dane: bytes) -> str:
    """Zwraca tekst z pliku .pdf lub .docx; zgłasza BrakTekstu albo UszkodzonyPlik."""
    funkcja = _tekst_pdf if rozszerzenie == ".pdf" else _tekst_docx
    tekst = uporzadkuj(funkcja(dane))
    if not tekst.strip():
        raise BrakTekstu("Brak tekstu w pliku.")
    return tekst
