package pl.maciej.skrzynka;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Set;

/**
 * Czeka na odpowiedź z „Zapytaj” także po wyjściu z aplikacji i wysyła powiadomienie.
 * Powtarza to samo żądanie co strona (ten sam id), więc serwer liczy odpowiedź tylko raz.
 */
public final class PytanieUsluga extends Service {
    static final String EXTRA_ADRES = "adres";
    static final String EXTRA_PYTANIE = "pytanie";

    private static final String KANAL_CZEKANIE = "czekanie";
    private static final String KANAL_ODPOWIEDZI = "odpowiedzi";
    private static final int ID_CZEKANIE = 1;
    private static final int PROBY = 4;
    private static final int LIMIT_ODPOWIEDZI_MS = 360000;

    private final Set<String> wToku = new HashSet<String>();
    private final Handler glowny = new Handler(Looper.getMainLooper());

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        utworzKanaly();
        startForeground(
                ID_CZEKANIE,
                new Notification.Builder(this, KANAL_CZEKANIE)
                        .setSmallIcon(android.R.drawable.stat_notify_chat)
                        .setContentTitle(getString(R.string.pytanie_czekam))
                        .setContentIntent(otworzZapytaj())
                        .setOngoing(true)
                        .build(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);

        final String adres = intent == null ? null : intent.getStringExtra(EXTRA_ADRES);
        final String tresc = intent == null ? null : intent.getStringExtra(EXTRA_PYTANIE);
        String id = "";
        if (tresc != null) {
            try {
                id = new JSONObject(tresc).optString("id");
            } catch (JSONException e) {
                id = "";
            }
        }
        if (adres == null || id.isEmpty()) {
            zakonczJesliPusto();
        } else if (wToku.add(id)) {
            czekaj(adres, tresc, id);
        }
        return START_NOT_STICKY;
    }

    /** Android 15+ ogranicza czas usług dataSync; po limicie trzeba się zatrzymać. */
    @Override
    public void onTimeout(int startId, int typ) {
        stopSelf();
    }

    private void czekaj(final String adres, final String tresc, final String id) {
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        final PowerManager.WakeLock blokada =
                pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "skrzynka:pytanie");
        blokada.acquire(LIMIT_ODPOWIEDZI_MS + 60000L);
        new Thread(new Runnable() {
            @Override
            public void run() {
                boolean ok = false;
                String tekst = getString(R.string.pytanie_brak_polaczenia);
                for (int proba = 1; proba <= PROBY; proba++) {
                    try {
                        JSONObject odp = wyslij(adres, tresc);
                        ok = odp.optBoolean("ok");
                        tekst = odp.optString(ok ? "odpowiedz" : "blad");
                        break;
                    } catch (IOException | JSONException e) {
                        try {
                            Thread.sleep(5000);
                        } catch (InterruptedException przerwane) {
                            break;
                        }
                    }
                }
                final boolean udane = ok;
                final String wynik = tekst;
                glowny.post(new Runnable() {
                    @Override
                    public void run() {
                        if (!MainActivity.widacZapytaj()) {
                            powiadom(id, udane, wynik);
                        }
                        wToku.remove(id);
                        if (blokada.isHeld()) {
                            blokada.release();
                        }
                        zakonczJesliPusto();
                    }
                });
            }
        }).start();
    }

    private static JSONObject wyslij(String adres, String tresc) throws IOException, JSONException {
        HttpURLConnection polaczenie = (HttpURLConnection) new URL(adres).openConnection();
        try {
            polaczenie.setRequestMethod("POST");
            polaczenie.setInstanceFollowRedirects(false);
            polaczenie.setConnectTimeout(15000);
            polaczenie.setReadTimeout(LIMIT_ODPOWIEDZI_MS);
            polaczenie.setRequestProperty("Content-Type", "application/json");
            polaczenie.setRequestProperty("X-Skrzynka", "1");
            polaczenie.setDoOutput(true);
            try (OutputStream wy = polaczenie.getOutputStream()) {
                wy.write(tresc.getBytes(StandardCharsets.UTF_8));
            }
            InputStream we = polaczenie.getResponseCode() < 400
                    ? polaczenie.getInputStream()
                    : polaczenie.getErrorStream();
            if (we == null) {
                throw new IOException("Pusta odpowiedź");
            }
            ByteArrayOutputStream bufor = new ByteArrayOutputStream();
            try (InputStream strumien = we) {
                byte[] kawalek = new byte[8192];
                int n;
                while ((n = strumien.read(kawalek)) > 0) {
                    bufor.write(kawalek, 0, n);
                }
            }
            return new JSONObject(new String(bufor.toByteArray(), StandardCharsets.UTF_8));
        } finally {
            polaczenie.disconnect();
        }
    }

    private void powiadom(String id, boolean ok, String tekst) {
        String skrot = tekst.length() > 300 ? tekst.substring(0, 300) + "…" : tekst;
        Notification n = new Notification.Builder(this, KANAL_ODPOWIEDZI)
                .setSmallIcon(android.R.drawable.stat_notify_chat)
                .setContentTitle(getString(ok ? R.string.pytanie_gotowe : R.string.pytanie_blad))
                .setContentText(skrot)
                .setStyle(new Notification.BigTextStyle().bigText(skrot))
                .setContentIntent(otworzZapytaj())
                .setAutoCancel(true)
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .build();
        ((NotificationManager) getSystemService(NOTIFICATION_SERVICE)).notify(id, 2, n);
    }

    private PendingIntent otworzZapytaj() {
        Intent i = new Intent(this, MainActivity.class)
                .putExtra(MainActivity.EXTRA_ZAPYTAJ, true)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return PendingIntent.getActivity(
                this, 0, i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private void utworzKanaly() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        nm.createNotificationChannel(new NotificationChannel(
                KANAL_CZEKANIE, getString(R.string.kanal_czekanie), NotificationManager.IMPORTANCE_LOW));
        nm.createNotificationChannel(new NotificationChannel(
                KANAL_ODPOWIEDZI, getString(R.string.kanal_odpowiedzi), NotificationManager.IMPORTANCE_HIGH));
    }

    private void zakonczJesliPusto() {
        if (wToku.isEmpty()) {
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        }
    }
}
