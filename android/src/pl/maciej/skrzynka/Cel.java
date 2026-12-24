package pl.maciej.skrzynka;

/** Dokąd wysłać zgłoszenie: do Skrzynki albo na komputer (laptop lub PC). */
enum Cel {
    SKRZYNKA("/zgloszenie", null),
    LAPTOP("/komputery/laptop", "laptop"),
    PC("/komputery/pc", "pc");

    /** Ścieżka POST względem adresu serwera. */
    final String sciezka;
    /** Klucz celu w odpowiedzi GET /komputery (null dla Skrzynki). */
    final String klucz;

    Cel(String sciezka, String klucz) {
        this.sciezka = sciezka;
        this.klucz = klucz;
    }

    static Cel zRadia(int idRadia) {
        if (idRadia == R.id.cel_laptop) {
            return LAPTOP;
        }
        if (idRadia == R.id.cel_pc) {
            return PC;
        }
        return SKRZYNKA;
    }

    int idRadia() {
        if (this == LAPTOP) {
            return R.id.cel_laptop;
        }
        if (this == PC) {
            return R.id.cel_pc;
        }
        return R.id.cel_skrzynka;
    }
}
