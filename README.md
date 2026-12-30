# Jarvis Skrzynka

Prywatna skrzynka na zgłoszenia z kanału Discorda oraz z aplikacji Android („Udostępnij” przez Tailscale).
Deterministyczne reguły rozpoznają oczywiste przypadki i polskie terminy; niepewne zgłoszenia
klasyfikuje lokalny model w Ollamie.

Automatycznie obsługiwane kategorie:
- `zadanie` — lista zadań (Todo),
- `kalendarz` — kalendarz w panelu (z potwierdzeniem, gdy kategoria pochodzi z modelu),
- `notatka` — plik `.md` w folderze `Skrzynka` na Nextcloudzie (WebDAV),
- `dokument` — PDF i obrazy wysyłane do Paperless-ngx 3.x, API `version=9` (z obsługą duplikatów i cofania),
- `plik` — inne pliki (w tym np. HEIC) strumieniowo na Nextcloud do folderu `Skrzynka` (+ opcjonalny `.md` z opisem),
- `film` — wyszukiwanie w Radarrze (linki IMDb/Filmweb lub tytuł) i wybór przyciskiem na Discordzie (seriale oraz `schowek` zostają w kolejce jako `pozniej`),
- `pytanie` — wyszukiwanie i odpowiedź na podstawie własnych notatek przez usługę `pamiec/` (również wiadomości zaczynające się od `?`; bez konfiguracji `PAMIEC_URL`/`PAMIEC_TOKEN` zostaje jako `pozniej`).

## Wymagania

- Python 3.11+
- Zainstalowane w istniejącym bocie: `discord.py`, `aiohttp`, `tzdata` + biblioteka standardowa.
- Do zbudowania aplikacji Android: Android SDK (`build-tools` i `platforms`) + JDK w `PATH` + Git Bash (bez Gradle).

## Zmienne środowiskowe (`.env`)

| Zmienna | Domyślna wartość | Opis |
| --- | --- | --- |
| `DISCORD_CH_INBOX` | *(brak — wyłącza cog)* | ID kanału Discorda ze skrzynką. Gdy brak, cog się nie ładuje. |
| `DISCORD_CH_OKAZJE` | *(brak — kanał skrzynki)* | ID kanału na zbiorcze powiadomienia łowcy okazji. |
| `DISCORD_OWNER_ID` | *(wymagane)* | ID użytkownika Discorda — bot reaguje wyłącznie na tę osobę (wiadomości i przyciski). |
| `TODO_URL` | (z `.env`) | Adres serwisu listy zadań. |
| `PANEL_URL` | (z `.env`) | Adres panelu (kalendarz, `/api/dash` dla `/start` oraz `/api/serwer/*`). |
| `PANEL_TOKEN` | *(puste)* | Opcjonalny token panelu przekazywany jako `X-Panel-Token` w `POST /start/serwer/{akcja}`. |
| `OLLAMA_URL` | (z `.env`) | Adres serwera Ollama. |
| `OLLAMA_MODEL` | `qwen3.5:4b` | Model używany do klasyfikacji niepewnych zgłoszeń. |
| `WHISPER_URL` | (z `.env`) | Adres serwisu Whisper ASR dla wiadomości głosowych i nagrań audio. |
| `NC_URL` | *(puste)* | Adres Nextclouda (notatki, pliki WebDAV i sonda `/status.php`). |
| `NC_USER` | *(puste)* | Login Nextclouda (Basic Auth). |
| `NC_PASS` | *(puste)* | Hasło / hasło aplikacji Nextclouda. |
| `PAPERLESS_URL` | *(puste)* | Adres Paperless-ngx (upload dokumentów i sonda `/accounts/login/`). |
| `PAPERLESS_TOKEN` | *(puste)* | Token API Paperlessa (`Authorization: Token <t>`). |
| `RADARR_URL` | *(puste)* | Adres Radarra (API v3 i sonda `/ping`). |
| `RADARR_KEY` | *(puste)* | Klucz API Radarra (`X-Api-Key`). |
| `RADARR_PROFIL` | *(puste — auto)* | Opcjonalne ID profilu jakości w Radarrze; puste wybiera najczęstszy profil w bibliotece. |
| `PAMIEC_URL` | *(puste)* | Adres usługi Pamięci domowej (`pamiec/`, sonda `/zdrowie` i zapytania `/pytaj`). |
| `PAMIEC_TOKEN` | *(puste)* | Token Bearer usługi Pamięci domowej (`Authorization: Bearer <t>`). |
| `SKRZYNKA_DB` | `data/skrzynka.db` | Ścieżka bazy SQLite (obok powstają katalog `pliki/` oraz opcjonalne `kafelki.json` i `skrzynka.apk`). |
| `SKRZYNKA_TS_LOGIN` | *(puste — wyłącza HTTP)* | Oczekiwana wartość nagłówka `Tailscale-User-Login` z `tailscale serve`. Gdy brak, serwer HTTP nie startuje. |
| `SKRZYNKA_PORT` | `8088` | Lokalny port serwera HTTP (nasłuch wyłącznie na `localhost`). |
| `SKRZYNKA_PODSUMOWANIE` | *(puste — wyłączone)* | `1` włącza poranne podsumowanie na kanale skrzynki. |
| `SKRZYNKA_PODSUMOWANIE_GODZINA` | `07:30` | Godzina wysyłki `GG:MM` (Europe/Warsaw). |

## Poranne podsumowanie

Po ustawieniu `SKRZYNKA_PODSUMOWANIE=1` bot raz dziennie wysyła na `DISCORD_CH_INBOX` krótką wiadomość:
terminy z najbliższych 7 dni, nowe zgłoszenia z ostatnich 24 h oraz błędy i oczekujące (bez LLM i bez budzenia
komputerów). Gdy nie ma nic, nic nie wysyła. Wysłany dzień zapisuje w `podsumowanie.txt` obok bazy, więc restart
nie powtarza wiadomości; bot włączony po czasie nadrabia ją najwyżej przez 4 godziny.

## Wejście HTTP przez Tailscale

Serwer `inbox/serwer.py` nasłuchuje wyłącznie na `localhost:$SKRZYNKA_PORT`. Zewnętrzny dostęp HTTPS
zapewnia `tailscale serve` (doklejając nagłówek `Tailscale-User-Login`):

```bash
tailscale serve --bg --https=8447 http://localhost:8088
```

Aby działała zakładka **Panel** w aplikacji Android, udostępnij również panel przez `tailscale serve` na porcie `8448`:

```bash
tailscale serve --bg --https=8448 http://127.0.0.1:8084
```

Endpointy (wszystkie wymagają zgodnego `Tailscale-User-Login`):
- `GET /zdrowie` — zwraca `{"ok": true}`,
- `GET /apk` — serwuje `data/skrzynka.apk` do pobrania na telefon (404, gdy brak pliku),
- `GET /start` — mobilna strona startowa „Jarvis” (jasny i ciemny motyw, stan serwera z akcjami Obudź/Uśpij/Restart, stan malinki, pogoda, problemy z Uptime Kuma, otwarte zadania i kafelki usług, odświeżanie co 10 s na widocznej karcie),
- `GET /start/stan` — zwraca JSON `{"ok", "panel_ok", "dane": {serwer, malinka, pogoda, kuma, todo}, "kafelki": [...]}` na podstawie `GET {PANEL_URL}/api/dash` (timeout 8 s; gdy panel nie odpowiada, zwraca status 200 z `panel_ok: false` i kafelkami),
- `POST /start/serwer/{akcja}` — akcje `wake`, `sleep`, `reboot` (inne = 404); wymaga nagłówka `X-Skrzynka: 1`; przekazuje `POST {PANEL_URL}/api/serwer/{akcja}` z `Content-Type: application/json`, ciałem `{}` i opcjonalnym nagłówkiem `X-Panel-Token`,
- `POST /zgloszenie` — `multipart/form-data` (pola `tekst`, `plik` 0..10, limit 100 MB), wymaga nagłówków `X-Skrzynka: 1` oraz `X-Zgloszenie-Id: <UUID>`.

### Kafelki usług (`kafelki.json`)

Obok pliku bazy `SKRZYNKA_DB` (domyślnie `data/kafelki.json`) można umieścić listę skrótów pokazywanych na stronie `/start`:

```json
[
  {"nazwa": "Nextcloud", "url": "https://nc.twoj-tailnet.ts.net", "ikona": "☁️"},
  {"nazwa": "Paperless", "url": "https://docs.twoj-tailnet.ts.net", "ikona": "📄"}
]
```

Akceptowane są wyłącznie adresy ze schematem `http://` lub `https://` (pozostałe wpisy są odrzucane). Brak pliku lub niepoprawny JSON daje pustą listę kafelków.

## Budowanie aplikacji Android (`android/`)

Aplikacja **Jarvis** (`pl.maciej.skrzynka`, wersja 2.1, minSdk 29, targetSdk 35) jest napisana w czystej Javie bez Gradle i bez
bibliotek zewnętrznych. Posiada dolny pasek z trzema zakładkami:
- **Start** (domyślna) — `WebView` ładujący `<adres serwera>/start` (linki poza adresem serwera otwierają się w przeglądarce; przy braku połączenia wyświetlany jest natywny komunikat z przyciskiem „Spróbuj ponownie”),
- **Panel** — osobny `WebView` ładowany dopiero przy pierwszym otwarciu zakładki pod adresem `https://<host z adresu serwera>:8448/?telefon=1` (z własnym stanem, obsługą `localStorage`, nawigacją Wstecz i wstrzymywaniem przy przełączeniu na inną zakładkę),
- **Wyślij** — formularz szybkiego wysyłania zgłoszeń oraz konfiguracja adresu serwera.

Systemowe „Udostępnij” (`ShareActivity`) działa bez zmian. Nazwa pakietu, klucz podpisujący i nazwa pliku APK (`skrzynka.apk`) pozostają niezmienione.

1. Upewnij się, że masz zainstalowane Android SDK (`ANDROID_HOME` lub `%LOCALAPPDATA%\Android\Sdk`) oraz JDK (`javac`, `keytool`, `jar`) w `PATH`.
2. W Git Bash na Windows (lub w bashu na Linuksie) uruchom:
   ```bash
   bash android/buduj.sh
   ```
3. Przy pierwszym uruchomieniu skrypt automatycznie wygeneruje klucz podpisujący `android/klucz/skrzynka.jks`.
4. Gotowy, podpisany plik APK pojawi się w `android/build/skrzynka.apk`. Aby udostępnić go przez endpoint `GET /apk`, skopiuj go do `data/skrzynka.apk` na Raspberry Pi.

## Wdrożenie w istniejącym bocie

1. Skopiuj katalogi `inbox/` oraz `cogs/skrzynka.py` do projektu bota.
2. Dodaj potrzebne zmienne z tabeli powyżej do pliku `.env` (upewnij się, że katalog z `SKRZYNKA_DB` jest na trwałym wolumenie kontenera).
3. Załaduj rozszerzenie przy starcie bota:
   ```python
   await bot.load_extension("cogs.skrzynka")
   ```
4. Upewnij się, że bot ma włączony intent `message_content` oraz uprawnienia do czytania wiadomości, dodawania reakcji i odpowiadania na kanale `DISCORD_CH_INBOX`.

## Pamięć domowa (`pamiec/`)

Usługa `pamiec/` indeksuje wybrane foldery na Nextcloudzie (`.md`, `.txt`, `.pdf`, `.docx`) oraz opcjonalnie dokumenty z Paperless-ngx (SQLite + FTS5 + embeddingi w Ollamie) i odpowiada na pytania wyłącznie na podstawie znalezionych fragmentów, zwracając linki do źródeł.

- **Uruchomienie serwisu (Docker):** w katalogu `pamiec/` skopiuj `pamiec/.env.example` do `.env`, uzupełnij zmienne (`PAMIEC_TOKEN`, `PAMIEC_FOLDERY`, dane Nextclouda i `OLLAMA_URL`) i uruchom `docker compose up -d --build`. Endpointy: `GET /zdrowie`, `POST /pytaj`, `POST /szukaj`, `POST /indeksuj` (wymagają `Authorization: Bearer <PAMIEC_TOKEN>`, poza `/zdrowie`).
- **Paperless-ngx 3.x:** ustaw `PAPERLESS_URL` i `PAPERLESS_TOKEN` (opcjonalnie `PAPERLESS_LINK_BAZA` dla linków). Indeksowany jest tekst OCR, przyrostowo po `modified`; dokumenty o tytułach z „hasło”, „token”, „sekret” itp. są pomijane. Gdy listowanie któregokolwiek źródła się nie uda, nic nie jest usuwane z indeksu.
- **Limity i pomijanie:** `.md`/`.txt` do 500 KiB, `.pdf`/`.docx` do 25 MiB i 200 000 znaków tekstu; skany bez tekstu są pomijane. Pomijane są m.in. katalogi ukryte, `Sekrety`, `node_modules`, `venv`, `vendor`, `bin`, `obj`, `dist`, `build`, `__pycache__`, `site-packages`, `photos`, „kopia bazy metal-mix” oraz nazwy z `PAMIEC_POMIJAJ` (po przecinku).
- **Wyszukiwanie bez modelu:** `POST /szukaj` z `{"pytanie": "...", "ile": 8}` (`ile` od 1 do 15) zwraca fragmenty `sciezka`, `tekst`, `link`.
- **Open WebUI:** wklej `pamiec/openwebui_narzedzie.py` w Workspace → Tools i w Valves ustaw `url` oraz `token`.
- **Zbieracz na laptopa (`pamiec/zbierz.py`, tylko stdlib):** kopiuje wybrane pliki `.md`/`.txt` do folderu synchronizowanego z Nextcloudem, maskując sekrety przed zapisem i pomijając wrażliwe katalogi oraz pliki. Wzór konfiguracji: `pamiec/zrodla.przyklad.json`. Podgląd bez zmian: `python -m pamiec.zbierz zrodla.json --sucho`.
- **Pytania w bocie:** ustaw `PAMIEC_URL` i `PAMIEC_TOKEN` w `.env` bota. Wiadomość rozpoznana jako `pytanie` (w tym zaczynająca się od `?`) budzi serwer w razie potrzeby i odpowiada z listą źródeł (bez przycisku cofania).

## Testy i pomiar trafności

```bash
python -m unittest discover -s tests
python eval/pomiar.py reguly
python eval/pomiar.py silnik:qwen3.5:4b
```

## Konfiguracja

Adresy, hasła i klucze są tylko w `.env` (poza gitem). Wzór: `.env.example`.

## Zapytaj i Notatki (etap 3, moduł `inbox/ekrany.py`)

- `/zapytaj` — czat z lokalnym modelem: tryb „Z notatek” (usługa `pamiec`) albo „Ogólne” (Ollama).
- `/notatki` — `.md` ze `Skrzynka`, `Pamiec`, `Notatki-AI` i `YTFactory` (`NOTATKI_FOLDERY`); dodawanie i edycja tylko w `Skrzynka` (bez usuwania;
  zapis chroniony etagiem). W apce zakładka otwiera się po odcisku palca lub PIN-ie.

Gdy serwer śpi, obie strony proponują jego obudzenie. Blokada odciskiem to blokada ekranu w apce; dostępu do
samych adresów pilnuje logowanie Tailscale.

## Wysyłanie na laptop i PC (etap 4)

W apce (zakładka „Wyślij” i „Udostępnij”) można wybrać Skrzynkę, laptop albo PC. Przesyłka czeka na malince
(`inbox/komputery.py`, do 7 dni, łącznie 500 MB), a komputer pobiera ją odbiornikiem z folderu `komputer/`:

```powershell
powershell -ExecutionPolicy Bypass -File komputer\instaluj.ps1 -Cel laptop -Serwer https://<host-tailnet>:8447
```

Pliki trafiają do `Pobrane` (nic nie jest uruchamiane), tekst do schowka, pojedynczy adres otwiera się
w przeglądarce. Odinstalowanie: ta sama komenda z `-Odinstaluj`.

## Łowca okazji (etap 5, moduł `inbox/okazje.py`)

Strona `/okazje` (tylko przez Tailscale) pozwala dodać szukania na OLX (fraza, zakres cen, wykluczenia) albo
filtrować promocje z RSS Pepper (wszystkie słowa w tytule). Przebieg startuje co około 15 min razem z serwerem HTTP
i zapisuje wyniki w `data/okazje.db`. Pierwszy przebieg nowego szukania zapisuje trafienia bez powiadomienia,
kolejne nowe trafienia idą na `DISCORD_CH_OKAZJE` jednym zbiorczym komunikatem. Przycisk „Sprawdź teraz” działa
najwyżej co 60 s. Przy odpowiedzi 403 albo 429 serwis zostaje wstrzymany na 2 h. Trafienia nieobecne w źródle
przez 60 dni są kasowane. Testy: `python -m pytest -q tests/test_okazje.py` (bez sieci).

## Dostęp w domu bez Tailscale

`SKRZYNKA_DOM_HOST=<adres malinki w sieci domowej>` włącza HTTPS na portach 8450 (Skrzynka) i 8451 (panel). Certyfikat i klucz powstają w `data/dom/`; aplikacja pobiera je raz przez Tailscale (`GET /dom`) i potem w domu łączy się bezpośrednio. Usunięcie `data/dom/klucz.txt` i restart unieważnia klucz.

## Tryb „Internet” w „Zapytaj”

Wyszukiwanie przez DuckDuckGo (`ddgs` w `requirements.txt` bota) i odpowiedź modelu z serwera ze źródłami. Do wyszukiwarki trafia tylko fraza z pytania.

## Nauka („Zapytaj”, moduł `inbox/nauka.py`)

- „znajdź … i dopisz do notatek” / „naucz się …”: w tle układa listę tematów, szuka w sieci i pisze notatki ze źródłami do `<folder>/Wiedza/` na Nextcloudzie (`Enova`, `IT`, `Studia`, inaczej `Notatki-AI`). Gdy w folderze leży `*moduly*.md` ze stronami producenta, plan bierze się z niego. „jak idzie nauka” pokazuje postęp.
- „zapamiętaj: …”, „zapamiętaj to” albo „…, zapamiętaj”: dopisuje do `Wiedza/Zapamiętane.md`. Zapamiętane trafia do trybu „Ogólne”, a w „Z notatek” ma pierwszeństwo przed innymi notatkami.
- Mocniejsza karta: `SKRZYNKA_PC_URL`, `SKRZYNKA_PC_KLUCZ`, `SKRZYNKA_PC_MODEL` (domyślnie `qwen4`) wskazują proxy budzące PC. Przy włączonym trybie gry nauka czeka; po 12 h bierze model serwera.
