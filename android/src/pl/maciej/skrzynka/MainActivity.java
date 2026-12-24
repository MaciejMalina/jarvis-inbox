package pl.maciej.skrzynka;

import android.app.Activity;
import android.content.Context;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.util.Collections;
import java.util.UUID;

/** Główny ekran aplikacji Jarvis: zakładki Start, Panel (WebView) oraz Wyślij (formularz). */
public class MainActivity extends Activity implements WysylkaManager.Listener {
    private static final String STAN_ZGLOSZENIE_ID = "zgloszenie_id";
    private static final String STAN_ZAKLADKA = "wybrana_zakladka";

    private static final int ZAKLADKA_START = 0;
    private static final int ZAKLADKA_PANEL = 1;
    private static final int ZAKLADKA_WYSLIJ = 2;

    private View korzenGlowny;
    private View kontenerWyslij;
    private View pasekZakladek;

    private KartaWebView kartaStart;
    private KartaWebView kartaPanel;

    private View zakladkaStart;
    private View zakladkaPanel;
    private View zakladkaWyslij;
    private View wskaznikStart;
    private View wskaznikPanel;
    private View wskaznikWyslij;
    private TextView etykietaStart;
    private TextView etykietaPanel;
    private TextView etykietaWyslij;

    private EditText poleTekst;
    private EditText poleSerwer;
    private TextView tekstBlad;
    private ProgressBar postep;
    private Button przyciskWyslij;

    private String zgloszenieId;
    private int wybranaZakladka = ZAKLADKA_START;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        korzenGlowny = findViewById(R.id.korzen_glowny);
        FrameLayout kontenerStart = findViewById(R.id.kontener_start);
        FrameLayout kontenerPanel = findViewById(R.id.kontener_panel);
        kontenerWyslij = findViewById(R.id.kontener_wyslij);
        pasekZakladek = findViewById(R.id.pasek_zakladek);

        zakladkaStart = findViewById(R.id.zakladka_start);
        zakladkaPanel = findViewById(R.id.zakladka_panel);
        zakladkaWyslij = findViewById(R.id.zakladka_wyslij);
        wskaznikStart = findViewById(R.id.wskaznik_start);
        wskaznikPanel = findViewById(R.id.wskaznik_panel);
        wskaznikWyslij = findViewById(R.id.wskaznik_wyslij);
        etykietaStart = findViewById(R.id.etykieta_start);
        etykietaPanel = findViewById(R.id.etykieta_panel);
        etykietaWyslij = findViewById(R.id.etykieta_wyslij);

        poleTekst = findViewById(R.id.pole_tekst);
        poleSerwer = findViewById(R.id.pole_serwer);
        tekstBlad = findViewById(R.id.tekst_blad);
        postep = findViewById(R.id.postep);
        przyciskWyslij = findViewById(R.id.przycisk_wyslij);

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

        if (savedInstanceState != null) {
            zgloszenieId = savedInstanceState.getString(STAN_ZGLOSZENIE_ID);
            wybranaZakladka = savedInstanceState.getInt(STAN_ZAKLADKA, ZAKLADKA_START);
            if (wybranaZakladka != ZAKLADKA_START
                    && wybranaZakladka != ZAKLADKA_PANEL
                    && wybranaZakladka != ZAKLADKA_WYSLIJ) {
                wybranaZakladka = ZAKLADKA_START;
            }
            kartaStart.przywrocStan(savedInstanceState);
            kartaPanel.przywrocStan(savedInstanceState);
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

        zastosujWidokZakladki();
    }

    @Override
    protected void onStart() {
        super.onStart();
        WysylkaManager.podlacz(zgloszenieId, this);
    }

    @Override
    protected void onResume() {
        super.onResume();
        kartaStart.naWznowienieAktywnosci();
        kartaPanel.naWznowienieAktywnosci();
    }

    @Override
    protected void onPause() {
        super.onPause();
        zapiszSerwerZFormularza();
        kartaStart.naPauzeAktywnosci();
        kartaPanel.naPauzeAktywnosci();
    }

    @Override
    protected void onStop() {
        super.onStop();
        WysylkaManager.odlacz(zgloszenieId, this);
    }

    @Override
    protected void onDestroy() {
        if (kartaStart != null) {
            kartaStart.zniszcz();
        }
        if (kartaPanel != null) {
            kartaPanel.zniszcz();
        }
        super.onDestroy();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        outState.putString(STAN_ZGLOSZENIE_ID, zgloszenieId);
        outState.putInt(STAN_ZAKLADKA, wybranaZakladka);
        if (kartaStart != null) {
            kartaStart.zapiszStan(outState);
        }
        if (kartaPanel != null) {
            kartaPanel.zapiszStan(outState);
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
        wybranaZakladka = zakladka;
        zastosujWidokZakladki();
    }

    private void zastosujWidokZakladki() {
        boolean startAktywny = wybranaZakladka == ZAKLADKA_START;
        boolean panelAktywny = wybranaZakladka == ZAKLADKA_PANEL;
        boolean wyslijAktywny = wybranaZakladka == ZAKLADKA_WYSLIJ;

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

        if (startAktywny) {
            kartaStart.ustawAktywna(true, adresSerwera);
        } else if (panelAktywny) {
            kartaPanel.ustawAktywna(true, adresSerwera);
        } else {
            kontenerWyslij.setVisibility(View.VISIBLE);
        }

        ustawStylZakladki(zakladkaStart, wskaznikStart, etykietaStart, startAktywny);
        ustawStylZakladki(zakladkaPanel, wskaznikPanel, etykietaPanel, panelAktywny);
        ustawStylZakladki(zakladkaWyslij, wskaznikWyslij, etykietaWyslij, wyslijAktywny);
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
