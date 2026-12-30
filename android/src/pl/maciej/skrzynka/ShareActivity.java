package pl.maciej.skrzynka;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.RadioGroup;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/** Okno dialogowe obsługujące systemowe „Udostępnij” (SEND i SEND_MULTIPLE dla dowolnych typów). */
public class ShareActivity extends Activity implements WysylkaManager.Listener {
    private static final String STAN_ZGLOSZENIE_ID = "zgloszenie_id";
    private static final String STAN_CEL = "cel";

    private TextView podglad;
    private EditText poleDopisek;
    private TextView tekstBlad;
    private View sekcjaPostep;
    private Button przyciskWyslij;
    private Button przyciskAnuluj;
    private RadioGroup wyborCelu;
    private TextView stanCelu;

    private String zgloszenieId;
    private Cel wybranyCel = Cel.SKRZYNKA;
    private String udostepnionyTekst = "";
    private final List<PlikDoWyslania> pliki = new ArrayList<>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        Dom.init(this);
        setContentView(R.layout.activity_share);
        setFinishOnTouchOutside(false);

        podglad = findViewById(R.id.podglad);
        poleDopisek = findViewById(R.id.pole_dopisek);
        tekstBlad = findViewById(R.id.tekst_blad);
        sekcjaPostep = findViewById(R.id.sekcja_postep);
        przyciskWyslij = findViewById(R.id.przycisk_wyslij);
        przyciskAnuluj = findViewById(R.id.przycisk_anuluj);
        wyborCelu = findViewById(R.id.wybor_celu);
        stanCelu = findViewById(R.id.stan_celu);

        if (savedInstanceState != null) {
            zgloszenieId = savedInstanceState.getString(STAN_ZGLOSZENIE_ID);
            wybranyCel = Cel.valueOf(savedInstanceState.getString(STAN_CEL, Cel.SKRZYNKA.name()));
        }
        wyborCelu.check(wybranyCel.idRadia());
        wyborCelu.setOnCheckedChangeListener(
                new RadioGroup.OnCheckedChangeListener() {
                    @Override
                    public void onCheckedChanged(RadioGroup group, int checkedId) {
                        zmienCel(Cel.zRadia(checkedId));
                    }
                });
        if (zgloszenieId == null || zgloszenieId.isEmpty()) {
            zgloszenieId = UUID.randomUUID().toString();
        }

        wczytajIntent(getIntent());
        odswiezPodglad();

        przyciskAnuluj.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        WysylkaManager.wyczysc(zgloszenieId);
                        finish();
                    }
                });

        przyciskWyslij.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        uruchomWysylke();
                    }
                });
    }

    @Override
    protected void onStart() {
        super.onStart();
        WysylkaManager.podlacz(zgloszenieId, this);
    }

    @Override
    protected void onStop() {
        super.onStop();
        WysylkaManager.odlacz(zgloszenieId, this);
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        outState.putString(STAN_ZGLOSZENIE_ID, zgloszenieId);
        outState.putString(STAN_CEL, wybranyCel.name());
    }

    /** Zmiana celu po błędzie wymaga nowego X-Zgloszenie-Id, więc id zawsze odnawiamy. */
    private void zmienCel(Cel nowy) {
        if (nowy == wybranyCel) {
            return;
        }
        wybranyCel = nowy;
        WysylkaManager.wyczysc(zgloszenieId);
        zgloszenieId = UUID.randomUUID().toString();
        tekstBlad.setVisibility(View.GONE);
        naZmianeStanu(WysylkaManager.Stan.BEZCZYNNA, null);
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

    @SuppressWarnings("deprecation")
    private void wczytajIntent(Intent intent) {
        if (intent == null) {
            return;
        }
        String akcja = intent.getAction();
        String typ = intent.getType();

        CharSequence extraText = intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
        CharSequence extraSubject = intent.getCharSequenceExtra(Intent.EXTRA_SUBJECT);
        String t = extraText == null ? "" : extraText.toString().trim();
        String temat = extraSubject == null ? "" : extraSubject.toString().trim();
        if (!temat.isEmpty() && !t.isEmpty() && !t.contains(temat)) {
            udostepnionyTekst = temat + "\n" + t;
        } else if (!t.isEmpty()) {
            udostepnionyTekst = t;
        } else {
            udostepnionyTekst = temat;
        }

        if (Intent.ACTION_SEND.equals(akcja)) {
            Uri uri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (uri != null) {
                pliki.add(PlikDoWyslania.zUri(getContentResolver(), uri, typ));
            }
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(akcja)) {
            ArrayList<Uri> lista = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (lista != null) {
                for (Uri uri : lista) {
                    if (uri != null) {
                        pliki.add(PlikDoWyslania.zUri(getContentResolver(), uri, typ));
                    }
                }
            }
        }
    }

    private void odswiezPodglad() {
        StringBuilder sb = new StringBuilder();
        if (!udostepnionyTekst.isEmpty()) {
            String skrot =
                    udostepnionyTekst.length() > 300
                            ? udostepnionyTekst.substring(0, 297) + "…"
                            : udostepnionyTekst;
            sb.append(skrot);
        }
        if (!pliki.isEmpty()) {
            if (sb.length() > 0) {
                sb.append("\n\n");
            }
            sb.append("Pliki (").append(pliki.size()).append("):\n");
            for (int i = 0; i < pliki.size(); i++) {
                sb.append("• ").append(pliki.get(i).nazwa);
                if (i + 1 < pliki.size()) {
                    sb.append("\n");
                }
            }
        }
        if (sb.length() == 0) {
            podglad.setText(R.string.blad_puste);
        } else {
            podglad.setText(sb.toString());
        }
    }

    private void uruchomWysylke() {
        String dopisek = poleDopisek.getText().toString().trim();
        String calyTekst;
        if (!udostepnionyTekst.isEmpty() && !dopisek.isEmpty()) {
            calyTekst = dopisek + "\n" + udostepnionyTekst;
        } else if (!dopisek.isEmpty()) {
            calyTekst = dopisek;
        } else {
            calyTekst = udostepnionyTekst;
        }

        if (calyTekst.isEmpty() && pliki.isEmpty()) {
            tekstBlad.setText(R.string.blad_puste);
            tekstBlad.setVisibility(View.VISIBLE);
            return;
        }

        WysylkaManager.wyslij(
                this,
                zgloszenieId,
                Konfig.pobierzSerwer(this),
                calyTekst,
                pliki,
                wybranyCel,
                this);
    }

    @Override
    public void naZmianeStanu(WysylkaManager.Stan stan, String komunikatBledu) {
        if (isFinishing() || isDestroyed()) {
            return;
        }
        ustawWyborCelu(stan != WysylkaManager.Stan.W_TOKU);
        if (stan == WysylkaManager.Stan.W_TOKU) {
            sekcjaPostep.setVisibility(View.VISIBLE);
            tekstBlad.setVisibility(View.GONE);
            poleDopisek.setEnabled(false);
            przyciskWyslij.setEnabled(false);
            przyciskAnuluj.setEnabled(false);
        } else if (stan == WysylkaManager.Stan.SUKCES) {
            WysylkaManager.wyczysc(zgloszenieId);
            Toast.makeText(getApplicationContext(), R.string.toast_przyjete, Toast.LENGTH_SHORT)
                    .show();
            finish();
        } else if (stan == WysylkaManager.Stan.BLAD) {
            sekcjaPostep.setVisibility(View.GONE);
            poleDopisek.setEnabled(true);
            przyciskWyslij.setEnabled(true);
            przyciskAnuluj.setEnabled(true);
            przyciskWyslij.setText(R.string.przycisk_ponow);
            tekstBlad.setText(komunikatBledu);
            tekstBlad.setVisibility(View.VISIBLE);
        } else {
            sekcjaPostep.setVisibility(View.GONE);
            poleDopisek.setEnabled(true);
            przyciskWyslij.setEnabled(true);
            przyciskAnuluj.setEnabled(true);
            przyciskWyslij.setText(R.string.przycisk_wyslij);
        }
    }
}
