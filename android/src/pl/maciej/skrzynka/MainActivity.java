package pl.maciej.skrzynka;

import android.webkit.JavascriptInterface;
import android.util.Log;
import android.content.pm.PackageManager;
import android.content.Intent;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Context;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.hardware.biometrics.BiometricManager;
import android.hardware.biometrics.BiometricPrompt;
import android.os.Build;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.RadioGroup;
import android.widget.TextView;
import android.widget.Toast;

import java.util.Collections;
import java.util.UUID;

/**
 * Główny ekran aplikacji Jarvis: zakładki Start, Panel, Wyślij, Zapytaj i Notatki (za blokadą).
 */
public class MainActivity extends Activity implements WysylkaManager.Listener {
    private static final String STAN_ZGLOSZENIE_ID = "zgloszenie_id";
    private static final String STAN_ZAKLADKA = "wybrana_zakladka";
    private static final String STAN_NOTATKI_ODBLOKOWANE = "notatki_odblokowane";

    private static final int ZAKLADKA_START = 0;
    private static final int ZAKLADKA_PANEL = 1;
    private static final int ZAKLADKA_WYSLIJ = 2;
    private static final int ZAKLADKA_ZAPYTAJ = 3;
    private static final int ZAKLADKA_NOTATKI = 4;
    static final String EXTRA_ZAPYTAJ = "zapytaj";
    private static volatile boolean naWierzchu;
    private static volatile int zakladkaNaEkranie;

    private View korzenGlowny;
    private View kontenerWyslij;
    private View kontenerNotatki;
    private View blokadaNotatek;
    private TextView tekstBlokadyNotatek;
    private Button przyciskOdblokujNotatki;
    private View pasekZakladek;

    private KartaWebView kartaStart;
    private KartaWebView kartaPanel;
    private KartaWebView kartaZapytaj;
    private KartaWebView kartaNotatki;

    private View zakladkaStart;
    private View zakladkaPanel;
    private View zakladkaWyslij;
    private View zakladkaZapytaj;
    private View zakladkaNotatki;
    private View wskaznikStart;
    private View wskaznikPanel;
    private View wskaznikWyslij;
    private View wskaznikZapytaj;
    private View wskaznikNotatki;
    private TextView etykietaStart;
    private TextView etykietaPanel;
    private TextView etykietaWyslij;
    private TextView etykietaZapytaj;
    private TextView etykietaNotatki;

    private EditText poleTekst;
    private EditText poleSerwer;
    private TextView tekstBlad;
    private ProgressBar postep;
    private Button przyciskWyslij;
    private RadioGroup wyborCelu;
    private TextView stanCelu;

    private String zgloszenieId;
    private Cel wybranyCel = Cel.SKRZYNKA;
    private int wybranaZakladka = ZAKLADKA_START;
    private boolean notatkiOdblokowane = false;
    private boolean promptBiometriiAktywny = false;
    private CancellationSignal sygnalBiometrii;
    private String komunikatBlokadyNotatek;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        Dom.init(this);
        setContentView(R.layout.activity_main);

        korzenGlowny = findViewById(R.id.korzen_glowny);
        FrameLayout kontenerStart = findViewById(R.id.kontener_start);
        FrameLayout kontenerPanel = findViewById(R.id.kontener_panel);
        kontenerWyslij = findViewById(R.id.kontener_wyslij);
        FrameLayout kontenerZapytaj = findViewById(R.id.kontener_zapytaj);
        kontenerNotatki = findViewById(R.id.kontener_notatki);
        FrameLayout kontenerNotatkiWebView = findViewById(R.id.kontener_notatki_webview);
        blokadaNotatek = findViewById(R.id.blokada_notatek);
        tekstBlokadyNotatek = findViewById(R.id.tekst_blokady_notatek);
        przyciskOdblokujNotatki = findViewById(R.id.przycisk_odblokuj_notatki);
        pasekZakladek = findViewById(R.id.pasek_zakladek);

        zakladkaStart = findViewById(R.id.zakladka_start);
        zakladkaPanel = findViewById(R.id.zakladka_panel);
        zakladkaWyslij = findViewById(R.id.zakladka_wyslij);
        zakladkaZapytaj = findViewById(R.id.zakladka_zapytaj);
        zakladkaNotatki = findViewById(R.id.zakladka_notatki);
        wskaznikStart = findViewById(R.id.wskaznik_start);
        wskaznikPanel = findViewById(R.id.wskaznik_panel);
        wskaznikWyslij = findViewById(R.id.wskaznik_wyslij);
        wskaznikZapytaj = findViewById(R.id.wskaznik_zapytaj);
        wskaznikNotatki = findViewById(R.id.wskaznik_notatki);
        etykietaStart = findViewById(R.id.etykieta_start);
        etykietaPanel = findViewById(R.id.etykieta_panel);
        etykietaWyslij = findViewById(R.id.etykieta_wyslij);
        etykietaZapytaj = findViewById(R.id.etykieta_zapytaj);
        etykietaNotatki = findViewById(R.id.etykieta_notatki);

        poleTekst = findViewById(R.id.pole_tekst);
        poleSerwer = findViewById(R.id.pole_serwer);
        tekstBlad = findViewById(R.id.tekst_blad);
        postep = findViewById(R.id.postep);
        przyciskWyslij = findViewById(R.id.przycisk_wyslij);
        wyborCelu = findViewById(R.id.wybor_celu);
        stanCelu = findViewById(R.id.stan_celu);

        skonfigurujEdgeToEdge();

        kartaStart =
                new KartaWebView(
                        this,
                        kontenerStart,
                        "start",
                        R.string.blad_start_polaczenie,
                        new KartaWebView.DostawcaAdresu() {
                            @Override
                            public Konfig.AdresStrony zbuduj(String adresSerwera) {
                                return Konfig.adresStart(adresSerwera);
                            }
                        });

        kartaPanel =
                new KartaWebView(
                        this,
                        kontenerPanel,
                        "panel",
                        R.string.blad_panel_polaczenie,
                        new KartaWebView.DostawcaAdresu() {
                            @Override
                            public Konfig.AdresStrony zbuduj(String adresSerwera) {
                                return Konfig.adresPanel(adresSerwera);
                            }
                        });

        kartaZapytaj =
                new KartaWebView(
                        this,
                        kontenerZapytaj,
                        "zapytaj",
                        R.string.blad_zapytaj_polaczenie,
                        new KartaWebView.DostawcaAdresu() {
                            @Override
                            public Konfig.AdresStrony zbuduj(String adresSerwera) {
                                return Konfig.adresZapytaj(adresSerwera);
                            }
                        });

        kartaNotatki =
                new KartaWebView(
                        this,
                        kontenerNotatkiWebView,
                        "notatki",
                        R.string.blad_notatki_polaczenie,
                        new KartaWebView.DostawcaAdresu() {
                            @Override
                            public Konfig.AdresStrony zbuduj(String adresSerwera) {
                                return Konfig.adresNotatki(adresSerwera);
                            }
                        });

        kartaZapytaj.dodajMost(new MostPytan(), "JarvisApka");

        if (savedInstanceState != null) {
            zgloszenieId = savedInstanceState.getString(STAN_ZGLOSZENIE_ID);
            wybranaZakladka = savedInstanceState.getInt(STAN_ZAKLADKA, ZAKLADKA_START);
            if (wybranaZakladka < ZAKLADKA_START || wybranaZakladka > ZAKLADKA_NOTATKI) {
                wybranaZakladka = ZAKLADKA_START;
            }
            notatkiOdblokowane = savedInstanceState.getBoolean(STAN_NOTATKI_ODBLOKOWANE, false);
            kartaStart.przywrocStan(savedInstanceState);
            kartaPanel.przywrocStan(savedInstanceState);
            kartaZapytaj.przywrocStan(savedInstanceState);
            if (notatkiOdblokowane) {
                kartaNotatki.przywrocStan(savedInstanceState);
            }
        } else {
            poleSerwer.setText(Konfig.pobierzZapisany(this));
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

        wybranyCel = Konfig.pobierzCel(this);
        wyborCelu.check(wybranyCel.idRadia());
        wyborCelu.setOnCheckedChangeListener(
                new RadioGroup.OnCheckedChangeListener() {
                    @Override
                    public void onCheckedChanged(RadioGroup group, int checkedId) {
                        zmienCel(Cel.zRadia(checkedId));
                    }
                });

        przyciskOdblokujNotatki.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        uruchomOdblokowanieNotatek();
                    }
                });

        zakladkaStart.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        przelaczZakladke(ZAKLADKA_START);
                    }
                });

        zakladkaPanel.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        przelaczZakladke(ZAKLADKA_PANEL);
                    }
                });

        zakladkaWyslij.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        przelaczZakladke(ZAKLADKA_WYSLIJ);
                    }
                });

        zakladkaZapytaj.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        przelaczZakladke(ZAKLADKA_ZAPYTAJ);
                    }
                });

        zakladkaNotatki.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        przelaczZakladke(ZAKLADKA_NOTATKI);
                    }
                });

        if (getIntent().getBooleanExtra(EXTRA_ZAPYTAJ, false)) {
            wybranaZakladka = ZAKLADKA_ZAPYTAJ;
        }
        zastosujWidokZakladki();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (intent.getBooleanExtra(EXTRA_ZAPYTAJ, false)) {
            przelaczZakladke(ZAKLADKA_ZAPYTAJ);
        }
    }

    static boolean widacZapytaj() {
        return naWierzchu && zakladkaNaEkranie == ZAKLADKA_ZAPYTAJ;
    }

    /** Wywoływane ze strony „Zapytaj” (wątek WebView), więc przechodzimy na wątek główny. */
    private final class MostPytan {
        @JavascriptInterface
        public void zapisz(String klucz, String wartosc) {
            if (klucz != null && klucz.startsWith("jarvis_zapytaj_")
                    && (wartosc == null || wartosc.length() < 1000000)) {
                getSharedPreferences("zapytaj", MODE_PRIVATE).edit().putString(klucz, wartosc).apply();
            }
        }

        @JavascriptInterface
        public String odczytaj(String klucz) {
            return getSharedPreferences("zapytaj", MODE_PRIVATE).getString(klucz, "");
        }

        @JavascriptInterface
        public void pytanie(final String tresc) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    poprosOPowiadomienia();
                    Konfig.AdresStrony cel =
                            Konfig.adresZapytaj(Konfig.pobierzSerwer(MainActivity.this));
                    if (cel == null || tresc == null || tresc.length() > 100000) {
                        return;
                    }
                    try {
                        startForegroundService(
                                new Intent(MainActivity.this, PytanieUsluga.class)
                                        .putExtra(PytanieUsluga.EXTRA_ADRES, cel.url + "/api")
                                        .putExtra(PytanieUsluga.EXTRA_PYTANIE, tresc));
                    } catch (IllegalStateException e) {
                        // Aplikacja już w tle: odpowiedź poczeka na serwerze, bez powiadomienia.
                        Log.w("Skrzynka", "Nie można uruchomić czekania na odpowiedź", e);
                    }
                }
            });
        }
    }

    private void poprosOPowiadomienia() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                        != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {"android.permission.POST_NOTIFICATIONS"}, 7);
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
        naWierzchu = true;
        // Po wyjściu z domu albo powrocie przełączamy adres i przeładowujemy zakładkę.
        Dom.odswiez(new Runnable() {
            @Override
            public void run() {
                if (!isFinishing() && !isDestroyed() && naWierzchu) {
                    zastosujWidokZakladki();
                }
            }
        });
        kartaStart.naWznowienieAktywnosci();
        kartaPanel.naWznowienieAktywnosci();
        kartaZapytaj.naWznowienieAktywnosci();
        // Także przy zablokowanych notatkach: po odcisku nie ma kolejnego onResume, a karta
        // bez tej informacji ładuje stronę do wstrzymanej przeglądarki (pusty ekran).
        kartaNotatki.naWznowienieAktywnosci();
        if (!notatkiOdblokowane && wybranaZakladka == ZAKLADKA_NOTATKI) {
            zaktualizujEkranBlokadyNotatek();
        }
        if (wybranaZakladka == ZAKLADKA_WYSLIJ) {
            odswiezStanCelu();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        naWierzchu = false;
        zapiszSerwerZFormularza();
        kartaStart.naPauzeAktywnosci();
        kartaPanel.naPauzeAktywnosci();
        kartaZapytaj.naPauzeAktywnosci();
        kartaNotatki.naPauzeAktywnosci();
    }

    @Override
    protected void onStop() {
        super.onStop();
        WysylkaManager.odlacz(zgloszenieId, this);
        // Blokada wraca po zejściu aplikacji w tło, ale nie przy obrocie ekranu ani oknie biometrii/PIN.
        if (!isChangingConfigurations() && !promptBiometriiAktywny) {
            zablokujNotatki(false);
        }
    }

    @Override
    protected void onDestroy() {
        anulujPromptBiometrii();
        if (kartaStart != null) {
            kartaStart.zniszcz();
        }
        if (kartaPanel != null) {
            kartaPanel.zniszcz();
        }
        if (kartaZapytaj != null) {
            kartaZapytaj.zniszcz();
        }
        if (kartaNotatki != null) {
            kartaNotatki.zniszcz();
        }
        super.onDestroy();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        outState.putString(STAN_ZGLOSZENIE_ID, zgloszenieId);
        outState.putInt(STAN_ZAKLADKA, wybranaZakladka);
        boolean zachowajOdblokowanie = notatkiOdblokowane && isChangingConfigurations();
        outState.putBoolean(STAN_NOTATKI_ODBLOKOWANE, zachowajOdblokowanie);
        if (kartaStart != null) {
            kartaStart.zapiszStan(outState);
        }
        if (kartaPanel != null) {
            kartaPanel.zapiszStan(outState);
        }
        if (kartaZapytaj != null) {
            kartaZapytaj.zapiszStan(outState);
        }
        if (kartaNotatki != null && zachowajOdblokowanie) {
            kartaNotatki.zapiszStan(outState);
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (wybranaZakladka == ZAKLADKA_START && kartaStart != null && kartaStart.obsluzWstecz()) {
            return;
        }
        if (wybranaZakladka == ZAKLADKA_PANEL && kartaPanel != null && kartaPanel.obsluzWstecz()) {
            return;
        }
        if (wybranaZakladka == ZAKLADKA_ZAPYTAJ
                && kartaZapytaj != null
                && kartaZapytaj.obsluzWstecz()) {
            return;
        }
        if (wybranaZakladka == ZAKLADKA_NOTATKI
                && notatkiOdblokowane
                && kartaNotatki != null
                && kartaNotatki.obsluzWstecz()) {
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

    private void przelaczZakladke(int zakladka) {
        if (zakladka == wybranaZakladka) {
            return;
        }
        if (wybranaZakladka == ZAKLADKA_WYSLIJ) {
            zapiszSerwerZFormularza();
            ukryjKlawiature();
        }
        if (wybranaZakladka == ZAKLADKA_NOTATKI) {
            anulujPromptBiometrii();
        }
        wybranaZakladka = zakladka;
        zastosujWidokZakladki();
        if (wybranaZakladka == ZAKLADKA_WYSLIJ) {
            odswiezStanCelu();
        }
        if (wybranaZakladka == ZAKLADKA_NOTATKI && !notatkiOdblokowane) {
            uruchomOdblokowanieNotatek();
        }
    }

    private void zaktualizujFlageSecure() {
        if (wybranaZakladka == ZAKLADKA_NOTATKI) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        } else {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
        }
    }

    private void zastosujWidokZakladki() {
        boolean startAktywny = wybranaZakladka == ZAKLADKA_START;
        boolean panelAktywny = wybranaZakladka == ZAKLADKA_PANEL;
        boolean wyslijAktywny = wybranaZakladka == ZAKLADKA_WYSLIJ;
        boolean zapytajAktywny = wybranaZakladka == ZAKLADKA_ZAPYTAJ;
        boolean notatkiAktywne = wybranaZakladka == ZAKLADKA_NOTATKI;
        zakladkaNaEkranie = wybranaZakladka;

        zaktualizujFlageSecure();

        String adresSerwera = Konfig.pobierzSerwer(this);
        if (!startAktywny) {
            kartaStart.ustawAktywna(false, adresSerwera);
        }
        if (!panelAktywny) {
            kartaPanel.ustawAktywna(false, adresSerwera);
        }
        if (!wyslijAktywny) {
            kontenerWyslij.setVisibility(View.GONE);
        }
        if (!zapytajAktywny) {
            kartaZapytaj.ustawAktywna(false, adresSerwera);
        }
        if (!notatkiAktywne || !notatkiOdblokowane) {
            kartaNotatki.ustawAktywna(false, adresSerwera);
        }
        if (!notatkiAktywne) {
            kontenerNotatki.setVisibility(View.GONE);
        }

        if (startAktywny) {
            kartaStart.ustawAktywna(true, adresSerwera);
        } else if (panelAktywny) {
            kartaPanel.ustawAktywna(true, adresSerwera);
        } else if (wyslijAktywny) {
            kontenerWyslij.setVisibility(View.VISIBLE);
        } else if (zapytajAktywny) {
            kartaZapytaj.ustawAktywna(true, adresSerwera);
        } else if (notatkiAktywne) {
            kontenerNotatki.setVisibility(View.VISIBLE);
            if (notatkiOdblokowane) {
                blokadaNotatek.setVisibility(View.GONE);
                kartaNotatki.ustawAktywna(true, adresSerwera);
            } else {
                zaktualizujEkranBlokadyNotatek();
                blokadaNotatek.setVisibility(View.VISIBLE);
            }
        }

        ustawStylZakladki(zakladkaStart, wskaznikStart, etykietaStart, startAktywny);
        ustawStylZakladki(zakladkaPanel, wskaznikPanel, etykietaPanel, panelAktywny);
        ustawStylZakladki(zakladkaWyslij, wskaznikWyslij, etykietaWyslij, wyslijAktywny);
        ustawStylZakladki(zakladkaZapytaj, wskaznikZapytaj, etykietaZapytaj, zapytajAktywny);
        ustawStylZakladki(zakladkaNotatki, wskaznikNotatki, etykietaNotatki, notatkiAktywne);
    }

    private void zaktualizujEkranBlokadyNotatek() {
        if (!maBlokadeUrzadzenia()) {
            tekstBlokadyNotatek.setText(R.string.blokada_notatek_brak_zabezpieczen);
            przyciskOdblokujNotatki.setVisibility(View.GONE);
            return;
        }
        przyciskOdblokujNotatki.setVisibility(View.VISIBLE);
        if (komunikatBlokadyNotatek != null && !komunikatBlokadyNotatek.isEmpty()) {
            tekstBlokadyNotatek.setText(komunikatBlokadyNotatek);
        } else {
            tekstBlokadyNotatek.setText(R.string.blokada_notatek_opis);
        }
    }

    private boolean maBlokadeUrzadzenia() {
        KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
        if (km == null || !km.isDeviceSecure()) {
            return false;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            BiometricManager bm = getSystemService(BiometricManager.class);
            if (bm != null) {
                int stan =
                        bm.canAuthenticate(
                                BiometricManager.Authenticators.BIOMETRIC_WEAK
                                        | BiometricManager.Authenticators.DEVICE_CREDENTIAL);
                return stan == BiometricManager.BIOMETRIC_SUCCESS;
            }
        }
        return true;
    }

    @SuppressWarnings("deprecation")
    private static void ustawDeviceCredentialApi29(BiometricPrompt.Builder builder) {
        builder.setDeviceCredentialAllowed(true);
    }

    private void uruchomOdblokowanieNotatek() {
        if (notatkiOdblokowane || promptBiometriiAktywny || isFinishing() || isDestroyed()) {
            return;
        }
        if (!maBlokadeUrzadzenia()) {
            komunikatBlokadyNotatek = getString(R.string.blokada_notatek_brak_zabezpieczen);
            zaktualizujEkranBlokadyNotatek();
            return;
        }

        komunikatBlokadyNotatek = null;
        zaktualizujEkranBlokadyNotatek();

        BiometricPrompt.Builder builder =
                new BiometricPrompt.Builder(this)
                        .setTitle(getString(R.string.biometria_tytul))
                        .setSubtitle(getString(R.string.biometria_podtytul));

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            builder.setAllowedAuthenticators(
                    BiometricManager.Authenticators.BIOMETRIC_WEAK
                            | BiometricManager.Authenticators.DEVICE_CREDENTIAL);
        } else {
            ustawDeviceCredentialApi29(builder);
        }

        CancellationSignal sygnal = new CancellationSignal();
        sygnalBiometrii = sygnal;
        promptBiometriiAktywny = true;

        try {
            BiometricPrompt prompt = builder.build();
            prompt.authenticate(
                    sygnal,
                    getMainExecutor(),
                    new BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(
                                BiometricPrompt.AuthenticationResult result) {
                            promptBiometriiAktywny = false;
                            if (sygnalBiometrii == sygnal) {
                                sygnalBiometrii = null;
                            }
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            notatkiOdblokowane = true;
                            komunikatBlokadyNotatek = null;
                            if (wybranaZakladka == ZAKLADKA_NOTATKI) {
                                zastosujWidokZakladki();
                            }
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, CharSequence errString) {
                            promptBiometriiAktywny = false;
                            if (sygnalBiometrii == sygnal) {
                                sygnalBiometrii = null;
                            }
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            notatkiOdblokowane = false;
                            if (errorCode == BiometricPrompt.BIOMETRIC_ERROR_USER_CANCELED
                                    || errorCode == BiometricPrompt.BIOMETRIC_ERROR_CANCELED) {
                                komunikatBlokadyNotatek =
                                        getString(R.string.blokada_notatek_anulowano);
                            } else if (errString != null && errString.length() > 0) {
                                komunikatBlokadyNotatek = errString.toString();
                            } else {
                                komunikatBlokadyNotatek =
                                        getString(R.string.blokada_notatek_anulowano);
                            }
                            if (wybranaZakladka == ZAKLADKA_NOTATKI) {
                                zaktualizujEkranBlokadyNotatek();
                                blokadaNotatek.setVisibility(View.VISIBLE);
                            }
                        }
                    });
        } catch (RuntimeException exc) {
            promptBiometriiAktywny = false;
            sygnalBiometrii = null;
            notatkiOdblokowane = false;
            komunikatBlokadyNotatek = getString(R.string.blokada_notatek_brak_zabezpieczen);
            zaktualizujEkranBlokadyNotatek();
        }
    }

    private void anulujPromptBiometrii() {
        if (sygnalBiometrii != null) {
            CancellationSignal s = sygnalBiometrii;
            sygnalBiometrii = null;
            promptBiometriiAktywny = false;
            s.cancel();
        } else {
            promptBiometriiAktywny = false;
        }
    }

    private void zablokujNotatki(boolean anulujPrompt) {
        if (anulujPrompt) {
            anulujPromptBiometrii();
        }
        notatkiOdblokowane = false;
        komunikatBlokadyNotatek = null;
        if (kartaNotatki != null) {
            kartaNotatki.ustawAktywna(false, Konfig.pobierzSerwer(this));
        }
        if (wybranaZakladka == ZAKLADKA_NOTATKI && blokadaNotatek != null) {
            zaktualizujEkranBlokadyNotatek();
            blokadaNotatek.setVisibility(View.VISIBLE);
        }
    }

    private void ustawStylZakladki(
            View zakladka, View wskaznik, TextView etykieta, boolean aktywna) {
        int kolorAktywny = getColor(R.color.zakladka_aktywna);
        int kolorNieaktywny = getColor(R.color.zakladka_nieaktywna);

        wskaznik.setVisibility(aktywna ? View.VISIBLE : View.INVISIBLE);
        etykieta.setTextColor(aktywna ? kolorAktywny : kolorNieaktywny);
        etykieta.setTypeface(aktywna ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        zakladka.setSelected(aktywna);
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
                wybranyCel,
                this);
    }

    /** Zmiana celu po błędzie wymaga nowego X-Zgloszenie-Id, więc id zawsze odnawiamy. */
    private void zmienCel(Cel nowy) {
        if (nowy == wybranyCel) {
            return;
        }
        wybranyCel = nowy;
        Konfig.zapiszCel(this, nowy);
        WysylkaManager.wyczysc(zgloszenieId);
        zgloszenieId = UUID.randomUUID().toString();
        tekstBlad.setVisibility(View.GONE);
        naZmianeStanu(WysylkaManager.Stan.BEZCZYNNA, null);
        odswiezStanCelu();
    }

    private void odswiezStanCelu() {
        if (wybranyCel == Cel.SKRZYNKA) {
            stanCelu.setVisibility(View.GONE);
            return;
        }
        stanCelu.setText(R.string.stan_celu_sprawdzam);
        stanCelu.setVisibility(View.VISIBLE);
        StanKomputerow.pobierz(
                Konfig.pobierzSerwer(this),
                wybranyCel,
                new StanKomputerow.Odbiorca() {
                    @Override
                    public void naWynik(Cel cel, String tekst) {
                        if (isFinishing() || isDestroyed() || cel != wybranyCel) {
                            return;
                        }
                        stanCelu.setText(tekst);
                    }
                });
    }

    private void ustawWyborCelu(boolean wlaczony) {
        wyborCelu.setEnabled(wlaczony);
        for (int i = 0; i < wyborCelu.getChildCount(); i++) {
            wyborCelu.getChildAt(i).setEnabled(wlaczony);
        }
    }

    @Override
    public void naZmianeStanu(WysylkaManager.Stan stan, String komunikatBledu) {
        if (isFinishing() || isDestroyed()) {
            return;
        }
        ustawWyborCelu(stan != WysylkaManager.Stan.W_TOKU);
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
