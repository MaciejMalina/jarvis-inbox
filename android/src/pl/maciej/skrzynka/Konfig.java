package pl.maciej.skrzynka;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;

/** Przechowywanie adresu serwera Skrzynki w SharedPreferences i budowanie adresów zakładek. */
final class Konfig {
    static final int PORT_PANELU = 8448;

    private static final String PREFS = "skrzynka_prefs";
    private static final String KLUCZ_SERWER = "adres_serwera";
    private static final String KLUCZ_CEL = "cel_wysylki";

    private Konfig() {}

    /** Adres z .env, wpisywany do zasobów przez buduj.sh. */
    private static String domyslny(Context ctx) {
        return ctx.getString(R.string.domyslny_serwer);
    }

    /** Adres, z którego teraz korzystać: w domu bezpośredni, poza domem zapisany (Tailscale). */
    static String pobierzSerwer(Context ctx) {
        String domowy = Dom.aktywny();
        return domowy != null ? domowy : pobierzZapisany(ctx);
    }

    static String pobierzZapisany(Context ctx) {
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String zapisany = prefs.getString(KLUCZ_SERWER, domyslny(ctx));
        if (zapisany == null || zapisany.trim().isEmpty()) {
            return domyslny(ctx);
        }
        return zapisany.trim();
    }

    static void zapiszSerwer(Context ctx, String adres) {
        String czysty = adres == null ? "" : adres.trim();
        if (czysty.isEmpty()) {
            czysty = domyslny(ctx);
        }
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putString(KLUCZ_SERWER, czysty)
                .apply();
    }

    /** Ostatnio wybrany cel zakładki Wyślij (ShareActivity go nie czyta). */
    static Cel pobierzCel(Context ctx) {
        String zapisany =
                ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                        .getString(KLUCZ_CEL, Cel.SKRZYNKA.name());
        try {
            return Cel.valueOf(zapisany);
        } catch (IllegalArgumentException e) {
            return Cel.SKRZYNKA;
        }
    }

    static void zapiszCel(Context ctx, Cel cel) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putString(KLUCZ_CEL, cel.name())
                .apply();
    }

    static String normalizujBaze(String adres) {
        String baza = adres == null ? "" : adres.trim();
        while (baza.endsWith("/")) {
            baza = baza.substring(0, baza.length() - 1);
        }
        return baza;
    }

    private static AdresStrony adresSciezki(String adresSerwera, String sciezka) {
        String baza = normalizujBaze(adresSerwera);
        Uri uri = Uri.parse(baza);
        if (!baza.startsWith("https://") || uri.getHost() == null || uri.getHost().isEmpty()) {
            return null;
        }
        return new AdresStrony(baza + sciezka, uri);
    }

    static AdresStrony adresStart(String adresSerwera) {
        return adresSciezki(adresSerwera, "/start");
    }

    static AdresStrony adresZapytaj(String adresSerwera) {
        return adresSciezki(adresSerwera, "/zapytaj");
    }

    static AdresStrony adresNotatki(String adresSerwera) {
        return adresSciezki(adresSerwera, "/notatki");
    }

    static AdresStrony adresPanel(String adresSerwera) {
        String baza = normalizujBaze(adresSerwera);
        Uri uri = Uri.parse(baza);
        String host = uri.getHost();
        if (!baza.startsWith("https://") || host == null || host.isEmpty()) {
            return null;
        }
        String hostDoUri =
                (host.contains(":") && !host.startsWith("[")) ? ("[" + host + "]") : host;
        int port = baza.equals(Dom.aktywny()) ? Dom.portPanelu() : PORT_PANELU;
        String origin = "https://" + hostDoUri + ":" + port;
        return new AdresStrony(origin + "/?telefon=1", Uri.parse(origin));
    }

    static final class AdresStrony {
        final String url;
        final Uri origin;

        AdresStrony(String url, Uri origin) {
            this.url = url;
            this.origin = origin;
        }
    }
}
