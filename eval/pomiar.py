"""Etap 2 i v1: pomiar trafności klasyfikacji i parsowania terminów Skrzynki.

Przykłady użycia:
  python pomiar.py reguly [plik.tsv]
  python pomiar.py silnik:qwen3.5:4b [plik.tsv]
  python pomiar.py ollama:gemma4:e2b-it-qat ollama:qwen3.5:4b haiku
Wyniki dla modeli/silnika: wyniki-<model>.tsv i podsumowanie na stdout.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OLLAMA = os.environ.get("OLLAMA_URL", "")
TERAZ = datetime(2026, 12, 24, 10, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
CATS = ["zadanie", "kalendarz", "notatka", "dokument", "plik", "schowek", "film", "pytanie"]
SCHEMA = {
    "type": "object",
    "properties": {"kategoria": {"type": "string", "enum": CATS}, "termin": {"type": ["string", "null"]}},
    "required": ["kategoria", "termin"],
}
SYSTEM = """Rozdzielasz zgłoszenia z prywatnej skrzynki. Odpowiadasz wyłącznie JSON-em {"kategoria": ..., "termin": ...}.
kategorie:
- zadanie: coś do zrobienia, zakupy, przypomnienia (także z dniem, bez godziny)
- kalendarz: wydarzenie o konkretnej godzinie (spotkanie, wizyta, zaliczenie)
- notatka: informacja lub link do zapamiętania, pomysł
- dokument: plik lub zdjęcie do archiwum (faktura, paragon, umowa, polisa, gwarancja, wyniki)
- plik: inny plik do przechowania lub przesłania na urządzenie
- schowek: tekst lub adres do przekazania na inne urządzenie
- film: film lub serial do obejrzenia albo pobrania
- pytanie: pytanie o coś z własnych danych
termin: dla zadania "RRRR-MM-DD" lub null; dla kalendarza "RRRR-MM-DDTGG:MM"; w pozostałych null.
Dziś jest czwartek 2026-12-24. Najbliższe dni: pt 25.12, sob 26.12, ndz 27.12, pon 28.12, wt 29.12, śr 30.12,
czw 31.12, pt 01.01.2027, sob 02.01, ndz 03.01, pon 04.01, wt 05.01, śr 06.01.
„W przyszły poniedziałek” to 2027-01-04, „w poniedziałek” to 2026-12-28."""

_PLIK_RE = re.compile(r"\[plik\]\s+(\S+)\s+\(([^)]+)\)")


def rozbij_zalaczniki(text):
    """Wyciąga wpisy '[plik] nazwa (mime)' jako listę załączników (nazwa, mime)."""
    pliki = [(m.group(1), m.group(2)) for m in _PLIK_RE.finditer(text)]
    bez = re.sub(r"\s+", " ", _PLIK_RE.sub(" ", text)).strip()
    return bez, pliki


def wczytaj_wiersze(sciezka):
    p = Path(sciezka)
    if not p.exists():
        p = HERE / sciezka
    return [line.split("\t") for line in p.read_text(encoding="utf-8").splitlines() if line]


def ollama(model, text):
    body = {
        "model": model, "stream": False, "think": False, "format": SCHEMA, "keep_alive": "10m",
        "options": {"temperature": 0, "num_ctx": 2048},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
    }
    req = urllib.request.Request(f"{OLLAMA}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)["message"]["content"]


def haiku(text):
    cmd = ["claude", "-p", "--model", "claude-haiku-5-5", "--system-prompt", SYSTEM, "--tools", "",
           "--setting-sources", "", "--strict-mcp-config"]
    r = subprocess.run(cmd, input=text, capture_output=True, text=True, encoding="utf-8",
                       cwd=tempfile.gettempdir(), timeout=120, check=True)
    return r.stdout


def parse(raw):
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0))
        term = d.get("termin")
        return d.get("kategoria"), "-" if term in (None, "", "null") else str(term)[:16]
    except (AttributeError, ValueError):
        return None, "?"


def pomiar_reguly(rows):
    from inbox.reguly import rozpoznaj

    pewne = 0
    pewne_ok = 0
    term_razem = 0
    term_ok = 0
    bledy_kat = []
    bledy_term = []

    for cat, term, raw_text in rows:
        tekst, pliki = rozbij_zalaczniki(raw_text)
        w = rozpoznaj(tekst, TERAZ, pliki)
        if w.pewne:
            pewne += 1
            if w.kategoria == cat:
                pewne_ok += 1
            else:
                bledy_kat.append(f"  [kat] było {w.kategoria!r}, oczekiwano {cat!r}: {raw_text}")
        if cat in ("zadanie", "kalendarz"):
            term_razem += 1
            got_term = w.termin or "-"
            if got_term == term:
                term_ok += 1
            else:
                bledy_term.append(f"  [term] było {got_term!r}, oczekiwano {term!r}: {raw_text}")

    pct_kat = (100.0 * pewne_ok / pewne) if pewne else 0.0
    pct_term = (100.0 * term_ok / term_razem) if term_razem else 0.0
    print(
        f"reguly: pewne {pewne}/{len(rows)}, "
        f"poprawne z pewnych {pewne_ok}/{pewne} ({pct_kat:.1f}%), "
        f"terminy (zadanie/kalendarz) {term_ok}/{term_razem} ({pct_term:.1f}%)",
        flush=True,
    )
    for linia in bledy_kat + bledy_term:
        print(linia, flush=True)


async def _pomiar_silnik_async(model_name, rows):
    import aiohttp
    from inbox.model import klasyfikuj
    from inbox.reguly import rozpoznaj

    out, ok_cat, ok_both, pewne_cnt, times = [], 0, 0, 0, []
    async with aiohttp.ClientSession() as session:
        # Rozgrzewka modelu na jednym wywołaniu.
        try:
            await klasyfikuj(session, OLLAMA, model_name, "rozgrzewka", TERAZ)
        except Exception:
            pass
        for cat, term, raw_text in rows:
            tekst, pliki = rozbij_zalaczniki(raw_text)
            start = time.time()
            w = rozpoznaj(tekst, TERAZ, pliki)
            got_term = w.termin or "-"
            if w.pewne and w.kategoria is not None:
                pewne_cnt += 1
                got_cat = w.kategoria
            else:
                try:
                    got_cat = await klasyfikuj(session, OLLAMA, model_name, tekst or raw_text, TERAZ)
                except Exception as e:
                    got_cat = f"błąd: {type(e).__name__}"
            if got_cat not in ("zadanie", "kalendarz"):
                got_term = "-"
            times.append(time.time() - start)
            ok_cat += got_cat == cat
            ok_both += got_cat == cat and got_term == term
            if got_cat != cat or got_term != term:
                out.append(f"{cat}\t{term}\t{got_cat}\t{got_term}\t{raw_text}")

    name = f"silnik:{model_name}"
    safe = re.sub(r"\W+", "-", name)
    (HERE / f"wyniki-{safe}.tsv").write_text(
        "kategoria\ttermin\tmodel_kategoria\tmodel_termin\ttekst\n" + "\n".join(out),
        encoding="utf-8",
    )
    times.sort()
    print(
        f"{name}: kategoria {ok_cat}/{len(rows)}, kategoria+termin {ok_both}/{len(rows)}, "
        f"z reguł {pewne_cnt}/{len(rows)}, "
        f"mediana {times[len(times) // 2]:.2f} s, max {times[-1]:.2f} s",
        flush=True,
    )


def _czy_plik_tsv(arg):
    return arg.endswith(".tsv") or Path(arg).is_file() or (HERE / arg).is_file()


def main():
    args = sys.argv[1:]
    if not args:
        print("Użycie: python pomiar.py <reguly|silnik:MODEL|ollama:MODEL|haiku> [plik.tsv]", flush=True)
        return

    # Tryb reguly [plik.tsv] lub silnik:model [plik.tsv]
    if args[0] == "reguly":
        sciezka = args[1] if len(args) > 1 else HERE / "przyklady.tsv"
        pomiar_reguly(wczytaj_wiersze(sciezka))
        return

    if args[0].startswith("silnik:"):
        model_name = args[0].removeprefix("silnik:")
        sciezka = args[1] if len(args) > 1 else HERE / "przyklady.tsv"
        asyncio.run(_pomiar_silnik_async(model_name, wczytaj_wiersze(sciezka)))
        return

    # Istniejące tryby (ollama:..., haiku) z opcjonalnym plikiem .tsv na końcu.
    sciezka = HERE / "przyklady.tsv"
    if len(args) > 1 and _czy_plik_tsv(args[-1]):
        sciezka = args[-1]
        args = args[:-1]

    rows = wczytaj_wiersze(sciezka)
    for name in args:
        if name == "reguly":
            pomiar_reguly(rows)
            continue
        if name.startswith("silnik:"):
            asyncio.run(_pomiar_silnik_async(name.removeprefix("silnik:"), rows))
            continue
        ask = haiku if name == "haiku" else lambda t, m=name.removeprefix("ollama:"): ollama(m, t)
        if name != "haiku":
            ask("rozgrzewka")
        out, ok_cat, ok_both, times = [], 0, 0, []
        for cat, term, text in rows:
            start = time.time()
            try:
                got_cat, got_term = parse(ask(text))
            except Exception as e:  # pomiar ma dojść do końca, błąd liczy się jako pudło
                got_cat, got_term = None, f"błąd: {type(e).__name__}"
            times.append(time.time() - start)
            ok_cat += got_cat == cat
            ok_both += got_cat == cat and got_term == term
            if got_cat != cat or got_term != term:
                out.append(f"{cat}\t{term}\t{got_cat}\t{got_term}\t{text}")
        safe = re.sub(r"\W+", "-", name)
        (HERE / f"wyniki-{safe}.tsv").write_text(
            "kategoria\ttermin\tmodel_kategoria\tmodel_termin\ttekst\n" + "\n".join(out), encoding="utf-8")
        times.sort()
        print(f"{name}: kategoria {ok_cat}/{len(rows)}, kategoria+termin {ok_both}/{len(rows)}, "
              f"mediana {times[len(times) // 2]:.1f} s, max {times[-1]:.1f} s", flush=True)


if __name__ == "__main__":
    main()
