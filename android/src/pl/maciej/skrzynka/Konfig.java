package pl.maciej.skrzynka;

import android.content.Context;
import android.content.SharedPreferences;

/** Przechowywanie adresu serwera Skrzynki w SharedPreferences. */
final class Konfig {
    private static final String PREFS = "skrzynka_prefs";
    private static final String KLUCZ_SERWER = "adres_serwera";

    private Konfig() {}

    /** Adres z .env, wpisywany do zasobów przez buduj.sh. */
    private static String domyslny(Context ctx) {
        return ctx.getString(R.string.domyslny_serwer);
    }

    static String pobierzSerwer(Context ctx) {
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
}
