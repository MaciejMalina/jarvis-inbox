package pl.maciej.skrzynka;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.util.Collections;
import java.util.UUID;

/** Główny ekran aplikacji Skrzynka: szybkie wpisanie tekstu i konfiguracja adresu serwera. */
public class MainActivity extends Activity implements WysylkaManager.Listener {
    private static final String STAN_ZGLOSZENIE_ID = "zgloszenie_id";

    private EditText poleTekst;
    private EditText poleSerwer;
    private TextView tekstBlad;
    private ProgressBar postep;
    private Button przyciskWyslij;

    private String zgloszenieId;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        poleTekst = findViewById(R.id.pole_tekst);
        poleSerwer = findViewById(R.id.pole_serwer);
        tekstBlad = findViewById(R.id.tekst_blad);
        postep = findViewById(R.id.postep);
        przyciskWyslij = findViewById(R.id.przycisk_wyslij);

        if (savedInstanceState != null) {
            zgloszenieId = savedInstanceState.getString(STAN_ZGLOSZENIE_ID);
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
    }

    @Override
    protected void onStart() {
        super.onStart();
        WysylkaManager.podlacz(zgloszenieId, this);
    }

    @Override
    protected void onPause() {
        super.onPause();
        Konfig.zapiszSerwer(this, poleSerwer.getText().toString());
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
