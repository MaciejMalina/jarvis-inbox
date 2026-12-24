package pl.maciej.skrzynka;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.inputmethod.InputMethodManager;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.util.Collections;
import java.util.UUID;

/** Główny ekran aplikacji Jarvis: zakładki Start (WebView) oraz Wyślij (formularz zgłoszenia). */
public class MainActivity extends Activity implements WysylkaManager.Listener {
    private static final String STAN_ZGLOSZENIE_ID = "zgloszenie_id";
    private static final String STAN_ZAKLADKA = "wybrana_zakladka";
    private static final String STAN_OSTATNI_ADRES = "ostatni_adres_start";
    private static final String STAN_BLAD_START = "blad_start_widoczny";
    private static final String STAN_WEBVIEW = "stan_webview";

    private static final int ZAKLADKA_START = 0;
    private static final int ZAKLADKA_WYSLIJ = 1;

    private View korzenGlowny;
    private View kontenerStart;
    private View kontenerWyslij;
    private View pasekZakladek;

    private WebView webView;
    private ProgressBar postepStart;
    private View bladStartWidok;
    private TextView bladStartTekst;
    private Button przyciskPonowStart;

    private View zakladkaStart;
    private View zakladkaWyslij;
    private View wskaznikStart;
    private View wskaznikWyslij;
    private TextView etykietaStart;
    private TextView etykietaWyslij;

    private EditText poleTekst;
    private EditText poleSerwer;
    private TextView tekstBlad;
    private ProgressBar postep;
    private Button przyciskWyslij;

    private String zgloszenieId;
    private int wybranaZakladka = ZAKLADKA_START;
    private String ostatniAdresStart;
    private Uri bazaSerweraUri;
    private boolean bladMainFrame = false;
    private boolean bladStartWidoczny = false;
    private boolean aktywnoscAktywna = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        korzenGlowny = findViewById(R.id.korzen_glowny);
        kontenerStart = findViewById(R.id.kontener_start);
        kontenerWyslij = findViewById(R.id.kontener_wyslij);
        pasekZakladek = findViewById(R.id.pasek_zakladek);

        webView = findViewById(R.id.webview_start);
        postepStart = findViewById(R.id.postep_start);
        bladStartWidok = findViewById(R.id.blad_start_widok);
        bladStartTekst = findViewById(R.id.blad_start_tekst);
        przyciskPonowStart = findViewById(R.id.przycisk_ponow_start);

        zakladkaStart = findViewById(R.id.zakladka_start);
        zakladkaWyslij = findViewById(R.id.zakladka_wyslij);
        wskaznikStart = findViewById(R.id.wskaznik_start);
        wskaznikWyslij = findViewById(R.id.wskaznik_wyslij);
        etykietaStart = findViewById(R.id.etykieta_start);
        etykietaWyslij = findViewById(R.id.etykieta_wyslij);

        poleTekst = findViewById(R.id.pole_tekst);
        poleSerwer = findViewById(R.id.pole_serwer);
        tekstBlad = findViewById(R.id.tekst_blad);
        postep = findViewById(R.id.postep);
        przyciskWyslij = findViewById(R.id.przycisk_wyslij);

        skonfigurujEdgeToEdge();
        skonfigurujWebView();

        boolean przywroconoWebView = false;
        if (savedInstanceState != null) {
            zgloszenieId = savedInstanceState.getString(STAN_ZGLOSZENIE_ID);
            wybranaZakladka = savedInstanceState.getInt(STAN_ZAKLADKA, ZAKLADKA_START);
            ostatniAdresStart = savedInstanceState.getString(STAN_OSTATNI_ADRES);
            bladStartWidoczny = savedInstanceState.getBoolean(STAN_BLAD_START, false);
            if (ostatniAdresStart != null && !ostatniAdresStart.isEmpty()) {
                bazaSerweraUri = Uri.parse(ostatniAdresStart);
            }
            Bundle stanWv = savedInstanceState.getBundle(STAN_WEBVIEW);
            if (!bladStartWidoczny && stanWv != null) {
                przywroconoWebView = webView.restoreState(stanWv) != null;
            }
        } else {
            poleSerwer.setText(Konfig.pobierzSerwer(this));
        }

        if (zgloszenieId == null || zgloszenieId.isEmpty()) {
            zgloszenieId = UUID.randomUUID().toString();
        }

        przyciskWyslij.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        uruchomWysylke();
                    }
                });

        przyciskPonowStart.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        zaladujStart();
                    }
                });

        zakladkaStart.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        przelaczZakladke(ZAKLADKA_START);
                    }
                });

        zakladkaWyslij.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        przelaczZakladke(ZAKLADKA_WYSLIJ);
                    }
                });

        zastosujWidokZakladki();

        if (wybranaZakladka == ZAKLADKA_START) {
            String aktualnaBaza = normalizujBaze(Konfig.pobierzSerwer(this));
            if (!przywroconoWebView || !aktualnaBaza.equals(ostatniAdresStart)) {
                zaladujStart();
            }
        }
    }

    @Override
    protected void onStart() {
        super.onStart();
        WysylkaManager.podlacz(zgloszenieId, this);
    }

    @Override
    protected void onResume() {
        super.onResume();
        aktywnoscAktywna = true;
        zaktualizujStanWebView();
    }

    @Override
    protected void onPause() {
        super.onPause();
        aktywnoscAktywna = false;
        zapiszSerwerZFormularza();
        if (webView != null) {
            webView.onPause();
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        WysylkaManager.odlacz(zgloszenieId, this);
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.stopLoading();
            ViewGroup rodzic = (ViewGroup) webView.getParent();
            if (rodzic != null) {
                rodzic.removeView(webView);
            }
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        outState.putString(STAN_ZGLOSZENIE_ID, zgloszenieId);
        outState.putInt(STAN_ZAKLADKA, wybranaZakladka);
        outState.putString(STAN_OSTATNI_ADRES, ostatniAdresStart);
        outState.putBoolean(STAN_BLAD_START, bladStartWidoczny);
        if (webView != null && !bladStartWidoczny) {
            Bundle stanWv = new Bundle();
            webView.saveState(stanWv);
            outState.putBundle(STAN_WEBVIEW, stanWv);
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (wybranaZakladka == ZAKLADKA_START
                && !bladStartWidoczny
                && webView != null
                && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        super.onBackPressed();
    }

    private void skonfigurujEdgeToEdge() {
        korzenGlowny.setOnApplyWindowInsetsListener(
                new View.OnApplyWindowInsetsListener() {
                    @Override
                    @SuppressWarnings("deprecation")
                    public WindowInsets onApplyWindowInsets(View v, WindowInsets insets) {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                            Insets sys =
                                    insets.getInsets(
                                            WindowInsets.Type.systemBars()
                                                    | WindowInsets.Type.displayCutout());
                            Insets ime = insets.getInsets(WindowInsets.Type.ime());
                            if (ime.bottom > sys.bottom) {
                                v.setPadding(sys.left, sys.top, sys.right, ime.bottom);
                                pasekZakladek.setPadding(0, 0, 0, 0);
                            } else {
                                v.setPadding(sys.left, sys.top, sys.right, 0);
                                pasekZakladek.setPadding(0, 0, 0, sys.bottom);
                            }
                            return WindowInsets.CONSUMED;
                        }
                        v.setPadding(
                                insets.getSystemWindowInsetLeft(),
                                insets.getSystemWindowInsetTop(),
                                insets.getSystemWindowInsetRight(),
                                insets.getSystemWindowInsetBottom());
                        pasekZakladek.setPadding(0, 0, 0, 0);
                        return insets.consumeSystemWindowInsets();
                    }
                });
        korzenGlowny.requestApplyInsets();
    }

    private void skonfigurujWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);

        webView.setWebChromeClient(new WebChromeClient());
        webView.setWebViewClient(
                new WebViewClient() {
                    @Override
                    public boolean shouldOverrideUrlLoading(
                            WebView view, WebResourceRequest request) {
                        Uri cel = request == null ? null : request.getUrl();
                        if (cel == null) {
                            return true;
                        }
                        String schemat = cel.getScheme();
                        if (czySchematHttp(schemat) && czyTenSamOrigin(cel, bazaSerweraUri)) {
                            return false;
                        }
                        if (czySchematHttp(schemat)) {
                            otworzWPrzegladarce(cel);
                            return true;
                        }
                        return true;
                    }

                    @Override
                    public void onPageStarted(WebView view, String url, Bitmap favicon) {
                        super.onPageStarted(view, url, favicon);
                        bladMainFrame = false;
                        postepStart.setVisibility(View.VISIBLE);
                    }

                    @Override
                    public void onPageFinished(WebView view, String url) {
                        super.onPageFinished(view, url);
                        postepStart.setVisibility(View.GONE);
                        if (!bladMainFrame) {
                            bladStartWidoczny = false;
                            bladStartWidok.setVisibility(View.GONE);
                            webView.setVisibility(View.VISIBLE);
                        }
                    }

                    @Override
                    public void onReceivedError(
                            WebView view, WebResourceRequest request, WebResourceError error) {
                        super.onReceivedError(view, request, error);
                        if (request != null && request.isForMainFrame()) {
                            pokazBladStart(getString(R.string.blad_start_polaczenie));
                        }
                    }

                    @Override
                    public void onReceivedHttpError(
                            WebView view,
                            WebResourceRequest request,
                            WebResourceResponse errorResponse) {
                        super.onReceivedHttpError(view, request, errorResponse);
                        if (request != null
                                && request.isForMainFrame()
                                && errorResponse != null) {
                            int kod = errorResponse.getStatusCode();
                            if (kod >= 400) {
                                String msg =
                                        (kod == 401 || kod == 403)
                                                ? getString(R.string.blad_start_uprawnienia, kod)
                                                : getString(R.string.blad_start_http, kod);
                                pokazBladStart(msg);
                            }
                        }
                    }

                    @Override
                    public void onReceivedSslError(
                            WebView view, SslErrorHandler handler, SslError error) {
                        handler.cancel();
                        pokazBladStart(getString(R.string.blad_start_ssl));
                    }
                });
    }

    private void przelaczZakladke(int zakladka) {
        if (zakladka == wybranaZakladka) {
            return;
        }
        if (wybranaZakladka == ZAKLADKA_WYSLIJ) {
            zapiszSerwerZFormularza();
            ukryjKlawiature();
        }
        wybranaZakladka = zakladka;
        zastosujWidokZakladki();
        zaktualizujStanWebView();

        if (wybranaZakladka == ZAKLADKA_START) {
            String aktualnaBaza = normalizujBaze(Konfig.pobierzSerwer(this));
            if (ostatniAdresStart == null || !aktualnaBaza.equals(ostatniAdresStart)) {
                zaladujStart();
            }
        }
    }

    private void zastosujWidokZakladki() {
        boolean startAktywny = wybranaZakladka == ZAKLADKA_START;
        kontenerStart.setVisibility(startAktywny ? View.VISIBLE : View.GONE);
        kontenerWyslij.setVisibility(startAktywny ? View.GONE : View.VISIBLE);

        wskaznikStart.setVisibility(startAktywny ? View.VISIBLE : View.INVISIBLE);
        wskaznikWyslij.setVisibility(startAktywny ? View.INVISIBLE : View.VISIBLE);

        int kolorAktywny = getColor(R.color.zakladka_aktywna);
        int kolorNieaktywny = getColor(R.color.zakladka_nieaktywna);

        etykietaStart.setTextColor(startAktywny ? kolorAktywny : kolorNieaktywny);
        etykietaStart.setTypeface(startAktywny ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);

        etykietaWyslij.setTextColor(startAktywny ? kolorNieaktywny : kolorAktywny);
        etykietaWyslij.setTypeface(startAktywny ? Typeface.DEFAULT : Typeface.DEFAULT_BOLD);

        zakladkaStart.setSelected(startAktywny);
        zakladkaWyslij.setSelected(!startAktywny);
    }

    private void zaktualizujStanWebView() {
        if (webView == null) {
            return;
        }
        if (aktywnoscAktywna && wybranaZakladka == ZAKLADKA_START) {
            webView.onResume();
        } else {
            webView.onPause();
        }
    }

    private void zaladujStart() {
        if (webView == null) {
            return;
        }
        String baza = normalizujBaze(Konfig.pobierzSerwer(this));
        Uri uri = Uri.parse(baza);
        if (!baza.startsWith("https://") || uri.getHost() == null || uri.getHost().isEmpty()) {
            ostatniAdresStart = baza;
            bazaSerweraUri = null;
            pokazBladStart(getString(R.string.blad_start_adres));
            return;
        }

        ostatniAdresStart = baza;
        bazaSerweraUri = uri;
        bladMainFrame = false;
        bladStartWidoczny = false;
        bladStartWidok.setVisibility(View.GONE);
        postepStart.setVisibility(View.VISIBLE);
        webView.setVisibility(View.VISIBLE);
        webView.stopLoading();
        webView.loadUrl(baza + "/start");
    }

    private void pokazBladStart(String komunikat) {
        bladMainFrame = true;
        bladStartWidoczny = true;
        postepStart.setVisibility(View.GONE);
        if (webView != null) {
            webView.setVisibility(View.GONE);
        }
        bladStartTekst.setText(komunikat);
        bladStartWidok.setVisibility(View.VISIBLE);
    }

    private void otworzWPrzegladarce(Uri uri) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (ActivityNotFoundException ignored) {
            Toast.makeText(this, R.string.blad_brak_przegladarki, Toast.LENGTH_SHORT).show();
        }
    }

    private void ukryjKlawiature() {
        View focus = getCurrentFocus();
        if (focus == null) {
            return;
        }
        InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
        if (imm != null) {
            imm.hideSoftInputFromWindow(focus.getWindowToken(), 0);
        }
        focus.clearFocus();
    }

    private void zapiszSerwerZFormularza() {
        if (poleSerwer != null) {
            Konfig.zapiszSerwer(this, poleSerwer.getText().toString());
        }
    }

    private static String normalizujBaze(String adres) {
        String baza = adres == null ? "" : adres.trim();
        while (baza.endsWith("/")) {
            baza = baza.substring(0, baza.length() - 1);
        }
        return baza;
    }

    private static boolean czySchematHttp(String schemat) {
        return "https".equalsIgnoreCase(schemat) || "http".equalsIgnoreCase(schemat);
    }

    private static int efektywnyPort(Uri uri) {
        int port = uri.getPort();
        if (port != -1) {
            return port;
        }
        String schemat = uri.getScheme();
        if ("https".equalsIgnoreCase(schemat)) {
            return 443;
        }
        if ("http".equalsIgnoreCase(schemat)) {
            return 80;
        }
        return -1;
    }

    private static boolean czyTenSamOrigin(Uri cel, Uri baza) {
        if (cel == null || baza == null) {
            return false;
        }
        String s1 = cel.getScheme();
        String s2 = baza.getScheme();
        String h1 = cel.getHost();
        String h2 = baza.getHost();
        if (s1 == null || s2 == null || h1 == null || h2 == null) {
            return false;
        }
        return s1.equalsIgnoreCase(s2)
                && h1.equalsIgnoreCase(h2)
                && efektywnyPort(cel) == efektywnyPort(baza);
    }

    private void uruchomWysylke() {
        String adres = poleSerwer.getText().toString().trim();
        Konfig.zapiszSerwer(this, adres);

        String tekst = poleTekst.getText().toString().trim();
        if (tekst.isEmpty()) {
            tekstBlad.setText(R.string.blad_puste);
            tekstBlad.setVisibility(View.VISIBLE);
            return;
        }

        WysylkaManager.wyslij(
                this,
                zgloszenieId,
                Konfig.pobierzSerwer(this),
                tekst,
                Collections.<PlikDoWyslania>emptyList(),
                this);
    }

    @Override
    public void naZmianeStanu(WysylkaManager.Stan stan, String komunikatBledu) {
        if (isFinishing() || isDestroyed()) {
            return;
        }
        if (stan == WysylkaManager.Stan.W_TOKU) {
            postep.setVisibility(View.VISIBLE);
            tekstBlad.setVisibility(View.GONE);
            przyciskWyslij.setEnabled(false);
            przyciskWyslij.setText(R.string.status_wysylanie);
            poleTekst.setEnabled(false);
            poleSerwer.setEnabled(false);
        } else if (stan == WysylkaManager.Stan.SUKCES) {
            WysylkaManager.wyczysc(zgloszenieId);
            zgloszenieId = UUID.randomUUID().toString();
            poleTekst.setText("");
            poleTekst.setEnabled(true);
            poleSerwer.setEnabled(true);
            postep.setVisibility(View.GONE);
            tekstBlad.setVisibility(View.GONE);
            przyciskWyslij.setEnabled(true);
            przyciskWyslij.setText(R.string.przycisk_wyslij);
            Toast.makeText(getApplicationContext(), R.string.toast_przyjete, Toast.LENGTH_SHORT)
                    .show();
        } else if (stan == WysylkaManager.Stan.BLAD) {
            postep.setVisibility(View.GONE);
            poleTekst.setEnabled(true);
            poleSerwer.setEnabled(true);
            przyciskWyslij.setEnabled(true);
            przyciskWyslij.setText(R.string.przycisk_ponow);
            tekstBlad.setText(komunikatBledu);
            tekstBlad.setVisibility(View.VISIBLE);
        } else {
            postep.setVisibility(View.GONE);
            poleTekst.setEnabled(true);
            poleSerwer.setEnabled(true);
            przyciskWyslij.setEnabled(true);
            przyciskWyslij.setText(R.string.przycisk_wyslij);
        }
    }
}
