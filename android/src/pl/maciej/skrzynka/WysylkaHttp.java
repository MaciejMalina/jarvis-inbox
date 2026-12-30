package pl.maciej.skrzynka;

import android.content.ContentResolver;
import android.content.Context;
import org.json.JSONObject;

import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.NoRouteToHostException;
import java.net.SocketTimeoutException;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.UUID;
import javax.net.ssl.SSLException;

/** Strumieniowy klient HTTP wysyłający zgłoszenie multipart/form-data na serwer Skrzynki. */
final class WysylkaHttp {
    private static final int ROZMIAR_BUFORA = 64 * 1024;
    private static final byte[] CRLF = "\r\n".getBytes(StandardCharsets.US_ASCII);

    private WysylkaHttp() {}

    static final class BladWysylki extends Exception {
        BladWysylki(String komunikat) {
            super(komunikat);
        }
    }

    static void wyslij(
            Context appContext,
            String adresBazowy,
            String zgloszenieId,
            String tekst,
            List<PlikDoWyslania> pliki,
            Cel cel)
            throws BladWysylki {
        String baza = adresBazowy == null ? "" : adresBazowy.trim();
        while (baza.endsWith("/")) {
            baza = baza.substring(0, baza.length() - 1);
        }
        if (!baza.startsWith("https://")) {
            throw new BladWysylki("Adres serwera musi zaczynać się od https://");
        }

        String czystyTekst = tekst == null ? "" : tekst.trim();
        boolean maPliki = pliki != null && !pliki.isEmpty();
        if (czystyTekst.isEmpty() && !maPliki) {
            throw new BladWysylki("Puste zgłoszenie — wpisz tekst albo wybierz plik.");
        }
        if (maPliki && pliki.size() > 10) {
            throw new BladWysylki("Można wysłać maksymalnie 10 plików naraz.");
        }

        // Zadanie mogło powstać z innym adresem niż ten, który działa teraz (dom / poza domem).
        baza = Dom.wybierz(baza);

        String granica = "----SkrzynkaBoundary" + UUID.randomUUID().toString().replace("-", "");
        HttpURLConnection conn = null;
        try {
            conn = Dom.otworz(baza + cel.sciezka);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setUseCaches(false);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(120000);
            conn.setChunkedStreamingMode(ROZMIAR_BUFORA);
            conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + granica);
            conn.setRequestProperty("X-Skrzynka", "1");
            conn.setRequestProperty("X-Zgloszenie-Id", zgloszenieId);

            ContentResolver cr = appContext.getContentResolver();
            try (OutputStream out = new BufferedOutputStream(conn.getOutputStream(), ROZMIAR_BUFORA)) {
                if (!czystyTekst.isEmpty()) {
                    zapiszTekst(out, granica, czystyTekst);
                }
                if (maPliki) {
                    for (PlikDoWyslania plik : pliki) {
                        zapiszPlik(out, granica, cr, plik);
                    }
                }
                out.write(("--" + granica + "--\r\n").getBytes(StandardCharsets.US_ASCII));
                out.flush();
            }

            int kod = conn.getResponseCode();
            if (kod >= 200 && kod < 300) {
                return;
            }

            String trescBledu = odczytajKrotkiTekst(conn.getErrorStream());
            String komunikatZJson = wyciagnijBladZJson(trescBledu);
            if (kod == 401 || kod == 403) {
                throw new BladWysylki(
                        "Brak uprawnień (HTTP " + kod + ") — sprawdź, czy Tailscale jest włączony.");
            }
            if (kod == 413) {
                throw new BladWysylki("Przekroczono limit rozmiaru plików (100 MB).");
            }
            if (komunikatZJson != null && !komunikatZJson.isEmpty()) {
                throw new BladWysylki(komunikatZJson);
            }
            throw new BladWysylki("Błąd serwera (HTTP " + kod + ").");
        } catch (BladWysylki e) {
            throw e;
        } catch (UnknownHostException | ConnectException | NoRouteToHostException e) {
            throw new BladWysylki(
                    "Nie można połączyć ze Skrzynką — sprawdź, czy Tailscale jest włączony.");
        } catch (SocketTimeoutException e) {
            throw new BladWysylki(
                    "Przekroczono czas połączenia — sprawdź, czy Tailscale jest włączony.");
        } catch (SSLException e) {
            throw new BladWysylki(
                    "Błąd połączenia HTTPS — sprawdź adres serwera i czy Tailscale jest włączony.");
        } catch (IOException e) {
            throw new BladWysylki(
                    "Błąd połączenia — sprawdź, czy Tailscale jest włączony (" + e.getMessage() + ").");
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /** GET /komputery – wywoływać tylko z wątku tła. */
    static JSONObject stanKomputerow(String adresBazowy) throws BladWysylki {
        String baza = Konfig.normalizujBaze(adresBazowy);
        if (!baza.startsWith("https://")) {
            throw new BladWysylki("Adres serwera musi zaczynać się od https://");
        }
        baza = Dom.wybierz(baza);
        HttpURLConnection conn = null;
        try {
            conn = Dom.otworz(baza + "/komputery");
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(10000);
            int kod = conn.getResponseCode();
            if (kod < 200 || kod >= 300) {
                throw new BladWysylki("Błąd serwera (HTTP " + kod + ").");
            }
            return new JSONObject(odczytajKrotkiTekst(conn.getInputStream()));
        } catch (BladWysylki e) {
            throw e;
        } catch (Exception e) {
            throw new BladWysylki("Nie można sprawdzić stanu: " + e.getMessage());
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private static void zapiszTekst(OutputStream out, String granica, String tekst) throws IOException {
        String naglowki =
                "--"
                        + granica
                        + "\r\n"
                        + "Content-Disposition: form-data; name=\"tekst\"\r\n"
                        + "Content-Type: text/plain; charset=UTF-8\r\n\r\n";
        out.write(naglowki.getBytes(StandardCharsets.UTF_8));
        out.write(tekst.getBytes(StandardCharsets.UTF_8));
        out.write(CRLF);
    }

    private static void zapiszPlik(
            OutputStream out, String granica, ContentResolver cr, PlikDoWyslania plik)
            throws IOException, BladWysylki {
        String bezpiecznaNazwa = plik.nazwa.replace("\"", "_").replace("\r", "").replace("\n", "");
        String bezpiecznyMime = plik.mime.replace("\r", "").replace("\n", "");
        String naglowki =
                "--"
                        + granica
                        + "\r\n"
                        + "Content-Disposition: form-data; name=\"plik\"; filename=\""
                        + bezpiecznaNazwa
                        + "\"\r\n"
                        + "Content-Type: "
                        + bezpiecznyMime
                        + "\r\n\r\n";
        out.write(naglowki.getBytes(StandardCharsets.UTF_8));

        try (InputStream in = cr.openInputStream(plik.uri)) {
            if (in == null) {
                throw new BladWysylki("Nie można odczytać pliku: " + plik.nazwa);
            }
            byte[] buf = new byte[ROZMIAR_BUFORA];
            int n;
            while ((n = in.read(buf)) != -1) {
                out.write(buf, 0, n);
            }
        }
        out.write(CRLF);
    }

    private static String odczytajKrotkiTekst(InputStream stream) {
        if (stream == null) {
            return "";
        }
        try (InputStream in = stream) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[2048];
            int razem = 0;
            int n;
            while ((n = in.read(buf)) != -1 && razem < 8192) {
                bos.write(buf, 0, n);
                razem += n;
            }
            return bos.toString("UTF-8");
        } catch (IOException ignored) {
            return "";
        }
    }

    private static String wyciagnijBladZJson(String body) {
        if (body == null || body.trim().isEmpty()) {
            return null;
        }
        try {
            JSONObject obj = new JSONObject(body);
            String blad = obj.optString("blad", "");
            return blad.trim().isEmpty() ? null : blad.trim();
        } catch (Exception ignored) {
            return null;
        }
    }
}
