package pl.maciej.skrzynka;

import android.os.Handler;
import android.os.Looper;
import org.json.JSONObject;

/** Stan laptopa i PC z GET /komputery: „aktywny”, gdy był widziany mniej niż 30 s temu. */
final class StanKomputerow {
    interface Odbiorca {
        void naWynik(Cel cel, String tekst);
    }

    private static final int PROG_AKTYWNOSCI_S = 30;
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private StanKomputerow() {}

    /** Sprawdza stan w tle i wywołuje odbiorcę na wątku UI. */
    static void pobierz(final String adresSerwera, final Cel cel, final Odbiorca odbiorca) {
        Thread watek =
                new Thread(
                        new Runnable() {
                            @Override
                            public void run() {
                                final String tekst = opisStanu(adresSerwera, cel);
                                MAIN.post(
                                        new Runnable() {
                                            @Override
                                            public void run() {
                                                odbiorca.naWynik(cel, tekst);
                                            }
                                        });
                            }
                        },
                        "skrzynka-stan-celu");
        watek.start();
    }

    private static String opisStanu(String adresSerwera, Cel cel) {
        try {
            JSONObject dane =
                    WysylkaHttp.stanKomputerow(adresSerwera)
                            .getJSONObject("cele")
                            .getJSONObject(cel.klucz);
            if (dane.isNull("widziany_s_temu")) {
                return "dostanie po włączeniu";
            }
            return dane.getInt("widziany_s_temu") < PROG_AKTYWNOSCI_S
                    ? "aktywny"
                    : "dostanie po włączeniu";
        } catch (Exception e) {
            return "stan nieznany";
        }
    }
}
