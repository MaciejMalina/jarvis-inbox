"""Jarvis Skrzynka — logika rozpoznawania, kolejkowania i wykonywania zgłoszeń."""

KATEGORIE: tuple[str, ...] = (
    "zadanie",
    "kalendarz",
    "notatka",
    "dokument",
    "plik",
    "schowek",
    "film",
    "pytanie",
)

KATEGORIE_WYBORY: frozenset[str] = frozenset({"zadanie", "kalendarz", "notatka"})

KATEGORIE_WYKONYWANE: frozenset[str] = frozenset({
    "zadanie",
    "kalendarz",
    "notatka",
    "dokument",
    "plik",
    "film",
    "pytanie",
})

KATEGORIE_V1: frozenset[str] = KATEGORIE_WYKONYWANE
