package pl.maciej.skrzynka;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Zarządza wysyłką w tle niezależnie od cyklu życia Activity,
 * dzięki czemu obrót ekranu nie przerywa ani nie dubluje wysyłki.
 */
final class WysylkaManager {
    enum Stan {
        BEZCZYNNA,
        W_TOKU,
        SUKCES,
        BLAD
    }

    interface Listener {
        void naZmianeStanu(Stan stan, String komunikatBledu);
    }

    private static final class Zadanie {
        Stan stan = Stan.BEZCZYNNA;
        String blad = null;
        Listener listener = null;
    }

    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final Map<String, Zadanie> ZADANIA = new HashMap<>();

    private WysylkaManager() {}

    static synchronized void podlacz(String zgloszenieId, Listener listener) {
        Zadanie z = ZADANIA.get(zgloszenieId);
        if (z == null) {
            listener.naZmianeStanu(Stan.BEZCZYNNA, null);
            return;
        }
        z.listener = listener;
        listener.naZmianeStanu(z.stan, z.blad);
    }

    static synchronized void odlacz(String zgloszenieId, Listener listener) {
        Zadanie z = ZADANIA.get(zgloszenieId);
        if (z != null && z.listener == listener) {
            z.listener = null;
        }
    }

    static synchronized void wyczysc(String zgloszenieId) {
        Zadanie z = ZADANIA.get(zgloszenieId);
        if (z != null && z.stan != Stan.W_TOKU) {
            ZADANIA.remove(zgloszenieId);
        }
    }

    static void wyslij(
            Context ctx,
            final String zgloszenieId,
            final String adresSerwera,
            final String tekst,
            final List<PlikDoWyslania> pliki,
            final Cel cel,
            Listener listener) {
        final Context appCtx = ctx.getApplicationContext();
        final List<PlikDoWyslania> kopiaPlikow =
                pliki == null ? new ArrayList<PlikDoWyslania>() : new ArrayList<>(pliki);

        synchronized (WysylkaManager.class) {
            Zadanie z = ZADANIA.get(zgloszenieId);
            if (z == null) {
                z = new Zadanie();
                ZADANIA.put(zgloszenieId, z);
            }
            z.listener = listener;
            if (z.stan == Stan.W_TOKU || z.stan == Stan.SUKCES) {
                powiadomNaMain(z.listener, z.stan, z.blad);
                return;
            }
            z.stan = Stan.W_TOKU;
            z.blad = null;
            powiadomNaMain(z.listener, Stan.W_TOKU, null);
        }

        Thread watek =
                new Thread(
                        new Runnable() {
                            @Override
                            public void run() {
                                try {
                                    WysylkaHttp.wyslij(
                                            appCtx, adresSerwera, zgloszenieId, tekst, kopiaPlikow, cel);
                                    zakoncz(zgloszenieId, Stan.SUKCES, null);
                                } catch (WysylkaHttp.BladWysylki e) {
                                    zakoncz(zgloszenieId, Stan.BLAD, e.getMessage());
                                } catch (Exception e) {
                                    zakoncz(
                                            zgloszenieId,
                                            Stan.BLAD,
                                            "Nieoczekiwany błąd wysyłki: " + e.getMessage());
                                }
                            }
                        },
                        "skrzynka-wysylka-" + zgloszenieId);
        watek.start();
    }

    private static void zakoncz(String zgloszenieId, final Stan stan, final String blad) {
        final Listener listener;
        synchronized (WysylkaManager.class) {
            Zadanie z = ZADANIA.get(zgloszenieId);
            if (z == null) {
                return;
            }
            z.stan = stan;
            z.blad = blad;
            listener = z.listener;
        }
        powiadomNaMain(listener, stan, blad);
    }

    private static void powiadomNaMain(final Listener listener, final Stan stan, final String blad) {
        if (listener == null) {
            return;
        }
        MAIN.post(
                new Runnable() {
                    @Override
                    public void run() {
                        listener.naZmianeStanu(stan, blad);
                    }
                });
    }
}
