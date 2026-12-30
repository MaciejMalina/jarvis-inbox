package pl.maciej.skrzynka;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Bitmap;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Bundle;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

/** Wspólna obsługa zakładki WebView (Start / Panel): bezpieczeństwo, błędy, cykl życia i rotacja. */
final class KartaWebView {
    interface DostawcaAdresu {
        Konfig.AdresStrony zbuduj(String adresSerwera);
    }

    private final Activity activity;
    private final FrameLayout kontener;
    private final String prefiksStanu;
    private final int bladPolaczenieResId;
    private final DostawcaAdresu dostawcaAdresu;

    private WebView webView;
    private final ProgressBar postep;
    private final View bladWidok;
    private final TextView bladTekst;
    private final Button przyciskPonow;

    private String ostatniAdresSerwera;
    private Uri dozwolonyOrigin;
    private boolean zaladowano = false;
    private boolean zaladowanoWBiezacejInstancji = false;
    private boolean bladMainFrame = false;
    private boolean bladWidoczny = false;
    private boolean zakladkaAktywna = false;
    private boolean aktywnoscAktywna = false;
    private Bundle oczekujacyStanWebView;

    KartaWebView(
            Activity activity,
            FrameLayout kontener,
            String prefiksStanu,
            int bladPolaczenieResId,
            DostawcaAdresu dostawcaAdresu) {
        this.activity = activity;
        this.kontener = kontener;
        this.prefiksStanu = prefiksStanu;
        this.bladPolaczenieResId = bladPolaczenieResId;
        this.dostawcaAdresu = dostawcaAdresu;

        LayoutInflater.from(activity).inflate(R.layout.karta_webview, kontener, true);
        webView = kontener.findViewById(R.id.karta_webview);
        postep = kontener.findViewById(R.id.karta_postep);
        bladWidok = kontener.findViewById(R.id.karta_blad_widok);
        bladTekst = kontener.findViewById(R.id.karta_blad_tekst);
        przyciskPonow = kontener.findViewById(R.id.karta_przycisk_ponow);

        webView.setId(View.generateViewId());
        postep.setId(View.generateViewId());
        bladWidok.setId(View.generateViewId());
        bladTekst.setId(View.generateViewId());
        przyciskPonow.setId(View.generateViewId());

        skonfigurujWebView();

        przyciskPonow.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        zaladuj(Konfig.normalizujBaze(Konfig.pobierzSerwer(KartaWebView.this.activity)));
                    }
                });

        webView.setVisibility(View.GONE);
        webView.onPause();
    }

    /** Most JS → aplikacja; wołać przed pierwszym załadowaniem strony. */
    void dodajMost(Object most, String nazwa) {
        webView.addJavascriptInterface(most, nazwa);
    }

    void przywrocStan(Bundle savedInstanceState) {
        if (savedInstanceState == null) {
            return;
        }
        zaladowano = savedInstanceState.getBoolean(klucz("zaladowano"), false);
        ostatniAdresSerwera = savedInstanceState.getString(klucz("ostatni_adres"));
        bladWidoczny = savedInstanceState.getBoolean(klucz("blad_widoczny"), false);
        oczekujacyStanWebView = savedInstanceState.getBundle(klucz("webview"));
        if (ostatniAdresSerwera != null && !ostatniAdresSerwera.isEmpty()) {
            Konfig.AdresStrony cel = dostawcaAdresu.zbuduj(ostatniAdresSerwera);
            dozwolonyOrigin = cel == null ? null : cel.origin;
        }
    }

    void zapiszStan(Bundle outState) {
        outState.putBoolean(klucz("zaladowano"), zaladowano);
        outState.putString(klucz("ostatni_adres"), ostatniAdresSerwera);
        outState.putBoolean(klucz("blad_widoczny"), bladWidoczny);
        if (zaladowano && !bladWidoczny) {
            if (oczekujacyStanWebView != null) {
                outState.putBundle(klucz("webview"), oczekujacyStanWebView);
            } else if (webView != null) {
                Bundle stanWv = new Bundle();
                webView.saveState(stanWv);
                outState.putBundle(klucz("webview"), stanWv);
            }
        }
    }

    void ustawAktywna(boolean aktywna, String adresSerwera) {
        zakladkaAktywna = aktywna;
        if (!aktywna) {
            if (webView != null) {
                webView.setVisibility(View.GONE);
                webView.onPause();
            }
            kontener.setVisibility(View.GONE);
            return;
        }

        kontener.setVisibility(View.VISIBLE);
        String aktualnaBaza = Konfig.normalizujBaze(adresSerwera);
        boolean adresSieZmienil =
                ostatniAdresSerwera == null || !aktualnaBaza.equals(ostatniAdresSerwera);

        if (adresSieZmienil) {
            oczekujacyStanWebView = null;
            zaladuj(aktualnaBaza);
        } else if (!zaladowanoWBiezacejInstancji) {
            if (!bladWidoczny && oczekujacyStanWebView != null && webView != null) {
                Bundle stan = oczekujacyStanWebView;
                oczekujacyStanWebView = null;
                if (webView.restoreState(stan) != null) {
                    zaladowano = true;
                    zaladowanoWBiezacejInstancji = true;
                    bladWidok.setVisibility(View.GONE);
                    postep.setVisibility(View.GONE);
                    webView.setVisibility(View.VISIBLE);
                } else {
                    zaladuj(aktualnaBaza);
                }
            } else {
                oczekujacyStanWebView = null;
                zaladuj(aktualnaBaza);
            }
        } else {
            if (bladWidoczny) {
                if (webView != null) {
                    webView.setVisibility(View.GONE);
                }
                bladWidok.setVisibility(View.VISIBLE);
            } else {
                bladWidok.setVisibility(View.GONE);
                if (webView != null) {
                    webView.setVisibility(View.VISIBLE);
                }
            }
        }

        zaktualizujStanCykluZycia();
    }

    void naWznowienieAktywnosci() {
        aktywnoscAktywna = true;
        zaktualizujStanCykluZycia();
    }

    void naPauzeAktywnosci() {
        aktywnoscAktywna = false;
        if (webView != null) {
            webView.onPause();
        }
    }

    boolean obsluzWstecz() {
        if (zakladkaAktywna && !bladWidoczny && webView != null && webView.canGoBack()) {
            webView.goBack();
            return true;
        }
        return false;
    }

    void zniszcz() {
        if (webView != null) {
            webView.stopLoading();
            webView.setWebChromeClient(null);
            webView.setWebViewClient(new WebViewClient());
            ViewGroup rodzic = (ViewGroup) webView.getParent();
            if (rodzic != null) {
                rodzic.removeView(webView);
            }
            webView.destroy();
            webView = null;
        }
    }

    private void skonfigurujWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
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
                        if (czySchematHttp(schemat) && czyTenSamOrigin(cel, dozwolonyOrigin)) {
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
                        if (webView == null) {
                            return;
                        }
                        bladMainFrame = false;
                        postep.setVisibility(View.VISIBLE);
                    }

                    @Override
                    public void onPageFinished(WebView view, String url) {
                        super.onPageFinished(view, url);
                        if (webView == null) {
                            return;
                        }
                        postep.setVisibility(View.GONE);
                        if (!bladMainFrame) {
                            bladWidoczny = false;
                            bladWidok.setVisibility(View.GONE);
                            webView.setVisibility(zakladkaAktywna ? View.VISIBLE : View.GONE);
                        }
                    }

                    @Override
                    public void onReceivedError(
                            WebView view, WebResourceRequest request, WebResourceError error) {
                        super.onReceivedError(view, request, error);
                        if (webView == null) {
                            return;
                        }
                        if (request != null && request.isForMainFrame()) {
                            pokazBlad(activity.getString(bladPolaczenieResId));
                        }
                    }

                    @Override
                    public void onReceivedHttpError(
                            WebView view,
                            WebResourceRequest request,
                            WebResourceResponse errorResponse) {
                        super.onReceivedHttpError(view, request, errorResponse);
                        if (webView == null) {
                            return;
                        }
                        if (request != null
                                && request.isForMainFrame()
                                && errorResponse != null) {
                            int kod = errorResponse.getStatusCode();
                            if (kod >= 400) {
                                String msg =
                                        (kod == 401 || kod == 403)
                                                ? activity.getString(
                                                        R.string.blad_start_uprawnienia, kod)
                                                : activity.getString(R.string.blad_start_http, kod);
                                pokazBlad(msg);
                            }
                        }
                    }

                    @Override
                    public void onReceivedSslError(
                            WebView view, SslErrorHandler handler, SslError error) {
                        // Własny certyfikat malinki przechodzi tylko, gdy zgadza się przypięty odcisk.
                        if (Dom.certyfikatPasuje(error)) {
                            handler.proceed();
                            return;
                        }
                        handler.cancel();
                        if (webView == null) {
                            return;
                        }
                        pokazBlad(activity.getString(R.string.blad_start_ssl));
                    }
                });
    }

    private void zaladuj(String bazaSerwera) {
        if (webView == null) {
            return;
        }
        ostatniAdresSerwera = bazaSerwera;
        zaladowano = true;
        zaladowanoWBiezacejInstancji = true;

        Konfig.AdresStrony cel = dostawcaAdresu.zbuduj(bazaSerwera);
        if (cel == null) {
            dozwolonyOrigin = null;
            pokazBlad(activity.getString(R.string.blad_start_adres));
            return;
        }

        dozwolonyOrigin = cel.origin;
        bladMainFrame = false;
        bladWidoczny = false;
        bladWidok.setVisibility(View.GONE);
        postep.setVisibility(View.VISIBLE);
        webView.setVisibility(zakladkaAktywna ? View.VISIBLE : View.GONE);
        webView.stopLoading();
        Dom.ustawCiastko(cel.url);
        webView.loadUrl(cel.url);
    }

    private void pokazBlad(String komunikat) {
        bladMainFrame = true;
        bladWidoczny = true;
        postep.setVisibility(View.GONE);
        if (webView != null) {
            webView.setVisibility(View.GONE);
        }
        bladTekst.setText(komunikat);
        bladWidok.setVisibility(View.VISIBLE);
    }

    private void zaktualizujStanCykluZycia() {
        if (webView == null) {
            return;
        }
        if (aktywnoscAktywna && zakladkaAktywna) {
            webView.onResume();
        } else {
            webView.onPause();
        }
    }

    private void otworzWPrzegladarce(Uri uri) {
        try {
            activity.startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (ActivityNotFoundException ignored) {
            Toast.makeText(activity, R.string.blad_brak_przegladarki, Toast.LENGTH_SHORT).show();
        }
    }

    private String klucz(String nazwa) {
        return "karta_" + prefiksStanu + "_" + nazwa;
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
}
