package pl.maciej.skrzynka;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Handler;
import android.os.Looper;
import android.webkit.CookieManager;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSession;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * Połączenie z malinką w sieci domowej bez Tailscale. Adres, odcisk certyfikatu i klucz aplikacja
 * pobiera raz przez Tailscale; potem w domu łączy się bezpośrednio, ufając tylko temu certyfikatowi.
 */
final class Dom {
    private static final String PREFS = "skrzynka_dom";
    private static final int CZAS_PROBY_MS = 1500;

    private static volatile Context ctx;
    /** Adres domowy, gdy ostatnia próba się powiodła; null = korzystamy z Tailscale. */
    private static volatile String aktywny;

    private Dom() {}

    static void init(Context c) {
        ctx = c.getApplicationContext();
    }

    static String aktywny() {
        return aktywny;
    }

    static int portPanelu() {
        return prefs().getInt("port_panelu", 8451);
    }

    private static SharedPreferences prefs() {
        return ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static String adres() {
        return ctx == null ? "" : prefs().getString("url", "");
    }

    private static boolean domowy(String url) {
        String dom = adres();
        if (dom.isEmpty() || url == null) {
            return false;
        }
        Uri a = Uri.parse(url);
        Uri b = Uri.parse(dom);
        return "https".equals(a.getScheme()) && b.getHost() != null && b.getHost().equals(a.getHost());
    }

    /** Sprawdza w tle, czy jesteśmy w domu, i dociąga konfigurację; wynik zgłasza tylko przy zmianie. */
    static void odswiez(final Runnable poZmianie) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                String przed = aktywny;
                sprawdz();
                if (pobierzKonfiguracje() && aktywny == null) {
                    sprawdz();
                }
                String po = aktywny;
                if (przed == null ? po != null : !przed.equals(po)) {
                    new Handler(Looper.getMainLooper()).post(poZmianie);
                }
            }
        }, "skrzynka-dom").start();
    }

    /** Tylko z wątku tła: adres, którego użyć zamiast podanego. */
    static String wybierz(String baza) {
        if (sprawdz()) {
            return aktywny;
        }
        return domowy(baza) && ctx != null ? Konfig.pobierzZapisany(ctx) : baza;
    }

    private static boolean sprawdz() {
        String dom = adres();
        if (dom.isEmpty()) {
            aktywny = null;
            return false;
        }
        HttpURLConnection conn = null;
        boolean ok = false;
        try {
            conn = otworz(dom + "/zdrowie");
            conn.setConnectTimeout(CZAS_PROBY_MS);
            conn.setReadTimeout(CZAS_PROBY_MS);
            ok = conn.getResponseCode() == 200;
        } catch (IOException e) {
            ok = false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
        aktywny = ok ? dom : null;
        return ok;
    }

    private static boolean pobierzKonfiguracje() {
        if (ctx == null) {
            return false;
        }
        String baza = Konfig.normalizujBaze(Konfig.pobierzZapisany(ctx));
        if (!baza.startsWith("https://")) {
            return false;
        }
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(baza + "/dom").openConnection();
            conn.setConnectTimeout(5000);
            conn.setReadTimeout(5000);
            if (conn.getResponseCode() != 200) {
                return false;
            }
            ByteArrayOutputStream bufor = new ByteArrayOutputStream();
            try (InputStream we = conn.getInputStream()) {
                byte[] kawalek = new byte[2048];
                int n;
                while ((n = we.read(kawalek)) > 0 && bufor.size() < 8192) {
                    bufor.write(kawalek, 0, n);
                }
            }
            JSONObject o = new JSONObject(bufor.toString("UTF-8"));
            prefs().edit()
                    .putString("url", o.getString("url"))
                    .putString("odcisk", o.getString("odcisk"))
                    .putString("klucz", o.getString("klucz"))
                    .putInt("port_panelu", o.getInt("port_panelu"))
                    .apply();
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /** Zwykłe połączenie, a dla adresu domowego: przypięty certyfikat i klucz w nagłówku. */
    static HttpURLConnection otworz(String url) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        if (!domowy(url) || !(conn instanceof HttpsURLConnection)) {
            return conn;
        }
        try {
            SSLContext kontekst = SSLContext.getInstance("TLS");
            kontekst.init(null, new TrustManager[] {new Przypiety(prefs().getString("odcisk", ""))}, null);
            HttpsURLConnection https = (HttpsURLConnection) conn;
            https.setSSLSocketFactory(kontekst.getSocketFactory());
            https.setHostnameVerifier(new HostnameVerifier() {
                @Override
                public boolean verify(String host, SSLSession sesja) {
                    // Tożsamość potwierdza odcisk certyfikatu; nazwa musi być adresem domowym.
                    return host.equals(Uri.parse(adres()).getHost());
                }
            });
        } catch (java.security.GeneralSecurityException e) {
            throw new IOException("Nie można przygotować połączenia domowego", e);
        }
        conn.setInstanceFollowRedirects(false);
        conn.setRequestProperty("X-Skrzynka-Klucz", prefs().getString("klucz", ""));
        return conn;
    }

    static boolean certyfikatPasuje(SslError blad) {
        if (ctx == null || blad == null || !domowy(blad.getUrl())) {
            return false;
        }
        X509Certificate cert = blad.getCertificate().getX509Certificate();
        return cert != null && odciskZgodny(cert, prefs().getString("odcisk", ""));
    }

    static void ustawCiastko(String url) {
        if (domowy(url)) {
            CookieManager.getInstance().setCookie(url,
                    "skrzynka_klucz=" + prefs().getString("klucz", "") + "; Path=/; Secure; HttpOnly; SameSite=Strict");
        }
    }

    private static boolean odciskZgodny(X509Certificate cert, String odcisk) {
        try {
            byte[] skrot = MessageDigest.getInstance("SHA-256").digest(cert.getEncoded());
            StringBuilder s = new StringBuilder();
            for (byte b : skrot) {
                s.append(String.format("%02x", b & 0xff));
            }
            return !odcisk.isEmpty() && s.toString().equals(odcisk);
        } catch (java.security.GeneralSecurityException e) {
            return false;
        }
    }

    private static final class Przypiety implements X509TrustManager {
        private final String odcisk;

        Przypiety(String odcisk) {
            this.odcisk = odcisk;
        }

        @Override
        public void checkClientTrusted(X509Certificate[] lancuch, String typ) throws CertificateException {
            throw new CertificateException("Nieobsługiwane");
        }

        @Override
        public void checkServerTrusted(X509Certificate[] lancuch, String typ) throws CertificateException {
            if (lancuch == null || lancuch.length == 0 || !odciskZgodny(lancuch[0], odcisk)) {
                throw new CertificateException("Obcy certyfikat");
            }
        }

        @Override
        public X509Certificate[] getAcceptedIssuers() {
            return new X509Certificate[0];
        }
    }
}
