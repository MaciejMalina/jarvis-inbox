"""Klasyfikacja niepewnych zgłoszeń za pomocą Ollamy."""

from __future__ import annotations

import json
import re
from datetime import datetime

import aiohttp

from . import KATEGORIE

SCHEMA = {
    "type": "object",
    "properties": {"kategoria": {"type": "string", "enum": list(KATEGORIE)}},
    "required": ["kategoria"],
}

SYSTEM_PROMPT = """Rozdzielasz zgłoszenia z prywatnej skrzynki. Odpowiadasz wyłącznie JSON-em {"kategoria": ...}.
kategorie:
- zadanie: coś do zrobienia, zakupy, przypomnienia (także z dniem, bez godziny)
- kalendarz: wydarzenie o konkretnej godzinie (spotkanie, wizyta, zaliczenie)
- notatka: informacja lub link do zapamiętania, pomysł
- dokument: plik lub zdjęcie do archiwum (faktura, paragon, umowa, polisa, gwarancja, wyniki)
- plik: inny plik do przechowania lub przesłania na urządzenie
- schowek: tekst lub adres do przekazania na inne urządzenie
- film: film lub serial do obejrzenia albo pobrania
- pytanie: pytanie o coś z własnych danych"""


def _wyciagnij_kategorie(raw: str) -> str:
    try:
        dane = json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            raise ValueError(f"Nieprawidłowa odpowiedź modelu: {raw!r}")
        dane = json.loads(m.group(0))
    kat = dane.get("kategoria") if isinstance(dane, dict) else None
    if kat not in KATEGORIE:
        raise ValueError(f"Nieznana kategoria z modelu: {kat!r}")
    return str(kat)


async def klasyfikuj(
    session: aiohttp.ClientSession,
    url: str,
    model: str,
    tekst: str,
    teraz: datetime,
) -> str:
    """Pyta Ollamę wyłącznie o kategorię zgłoszenia (terminy liczą reguły)."""
    _ = teraz  # zachowane w sygnaturze dla spójności wywołania
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "format": SCHEMA,
        "keep_alive": "10m",
        "options": {"temperature": 0, "num_ctx": 2048},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": tekst},
        ],
    }
    endpoint = f"{url.rstrip('/')}/api/chat"
    timeout = aiohttp.ClientTimeout(total=180)
    async with session.post(endpoint, json=payload, timeout=timeout) as resp:
        resp.raise_for_status()
        body = await resp.json()
    content = body.get("message", {}).get("content", "")
    return _wyciagnij_kategorie(content)
