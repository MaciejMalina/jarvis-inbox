#!/usr/bin/env bash
# Buduje podpisaną aplikację Android Skrzynka bez Gradle (czysty Android SDK + JDK).
# Uruchamianie w Git Bash na Windows (lub w bashu na Linuksie):
#   bash android/buduj.sh

set -euo pipefail

KATALOG="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD="$KATALOG/build"
KLUCZ_DIR="$KATALOG/klucz"
KLUCZ="$KLUCZ_DIR/skrzynka.jks"

# Sekrety i adresy tylko z .env w katalogu głównym repo (wzór: .env.example).
z_env() {
    { grep -E "^$1=" "$KATALOG/../.env" 2>/dev/null || true; } | head -n 1 | cut -d= -f2- | tr -d '\r'
}
KLUCZ_HASLO="$(z_env KLUCZ_HASLO)"
SERWER="$(z_env SKRZYNKA_URL)"
if [[ -z "$KLUCZ_HASLO" || -z "$SERWER" ]]; then
    echo "Błąd: uzupełnij KLUCZ_HASLO i SKRZYNKA_URL w $KATALOG/../.env" >&2
    exit 1
fi
KLUCZ_ALIAS="skrzynka"

winpath() {
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -w "$1"
    else
        printf '%s\n' "$1"
    fi
}

unixpath() {
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -u "$1"
    else
        printf '%s\n' "$1"
    fi
}

znajdz_sdk() {
    if [[ -n "${ANDROID_HOME:-}" ]]; then
        unixpath "$ANDROID_HOME"
    elif [[ -n "${LOCALAPPDATA:-}" ]]; then
        printf '%s/Android/Sdk\n' "$(unixpath "$LOCALAPPDATA")"
    else
        echo "Błąd: ustaw ANDROID_HOME albo LOCALAPPDATA ze ścieżką do Android SDK." >&2
        exit 1
    fi
}

SDK="$(znajdz_sdk)"
if [[ ! -d "$SDK" ]]; then
    echo "Błąd: nie znaleziono katalogu Android SDK: $SDK" >&2
    exit 1
fi

BUILD_TOOLS_VER="$(ls -1 "$SDK/build-tools" | sort -V | tail -n 1)"
PLATFORM_VER="$(ls -1 "$SDK/platforms" | grep '^android-' | sort -V | tail -n 1)"

if [[ -z "$BUILD_TOOLS_VER" || -z "$PLATFORM_VER" ]]; then
    echo "Błąd: brak build-tools lub platforms w $SDK" >&2
    exit 1
fi

BT="$SDK/build-tools/$BUILD_TOOLS_VER"
ANDROID_JAR="$SDK/platforms/$PLATFORM_VER/android.jar"

narzedzie() {
    local nazwa="$1"
    if [[ -x "$BT/$nazwa.exe" ]]; then
        printf '%s\n' "$BT/$nazwa.exe"
    elif [[ -f "$BT/$nazwa.bat" ]]; then
        printf '%s\n' "$BT/$nazwa.bat"
    elif [[ -x "$BT/$nazwa" ]]; then
        printf '%s\n' "$BT/$nazwa"
    else
        echo "Błąd: nie znaleziono narzędzia $nazwa w $BT" >&2
        exit 1
    fi
}

AAPT2="$(narzedzie aapt2)"
ZIPALIGN="$(narzedzie zipalign)"

uruchom_d8() {
    if [[ -f "$BT/lib/d8.jar" ]]; then
        java -cp "$(winpath "$BT/lib/d8.jar")" com.android.tools.r8.D8 "$@"
    else
        "$(narzedzie d8)" "$@"
    fi
}

uruchom_apksigner() {
    if [[ -f "$BT/lib/apksigner.jar" ]]; then
        java -jar "$(winpath "$BT/lib/apksigner.jar")" "$@"
    else
        "$(narzedzie apksigner)" "$@"
    fi
}

echo "SDK:         $SDK"
echo "build-tools: $BUILD_TOOLS_VER"
echo "platform:    $PLATFORM_VER"

# 1. Wygeneruj lokalny klucz podpisujący, gdy brak.
if [[ ! -f "$KLUCZ" ]]; then
    mkdir -p "$KLUCZ_DIR"
    echo "Generuję klucz podpisujący $KLUCZ…"
    keytool -genkeypair -v \
        -keystore "$(winpath "$KLUCZ")" \
        -alias "$KLUCZ_ALIAS" \
        -keyalg RSA -keysize 2048 -validity 10000 \
        -storepass "$KLUCZ_HASLO" -keypass "$KLUCZ_HASLO" \
        -dname "CN=Skrzynka, OU=Dom, L=Polska, C=PL"
fi

# 2. Świeży katalog build/.
rm -rf "$BUILD"
mkdir -p "$BUILD/gen" "$BUILD/classes" "$BUILD/dex" "$BUILD/gen-res/values"
printf '<resources><string name="domyslny_serwer" translatable="false">%s</string></resources>\n' "$SERWER" > "$BUILD/gen-res/values/serwer.xml"

# 3. Kompilacja i linkowanie zasobów przez aapt2.
echo "Kompiluję zasoby (aapt2)…"
"$AAPT2" compile --dir "$(winpath "$KATALOG/res")" -o "$(winpath "$BUILD/res.zip")"
"$AAPT2" compile --dir "$(winpath "$BUILD/gen-res")" -o "$(winpath "$BUILD/gen-res.zip")"

"$AAPT2" link \
    -o "$(winpath "$BUILD/niepodpisane.apk")" \
    -I "$(winpath "$ANDROID_JAR")" \
    --manifest "$(winpath "$KATALOG/AndroidManifest.xml")" \
    --java "$(winpath "$BUILD/gen")" \
    --min-sdk-version 29 \
    --target-sdk-version 35 \
    "$(winpath "$BUILD/res.zip")" \
    "$(winpath "$BUILD/gen-res.zip")"

# 4. Kompilacja źródeł Java.
echo "Kompiluję źródła Java (javac)…"
JAVA_FILES=()
while IFS= read -r plik; do
    JAVA_FILES+=("$(winpath "$plik")")
done < <(find "$KATALOG/src" "$BUILD/gen" -name '*.java' | sort)

javac \
    -encoding UTF-8 \
    -source 8 -target 8 \
    -Xlint:-options \
    -bootclasspath "$(winpath "$ANDROID_JAR")" \
    -d "$(winpath "$BUILD/classes")" \
    "${JAVA_FILES[@]}"

# 5. Konwersja bajtkodu na classes.dex przez d8.
echo "Tworzę classes.dex (d8)…"
CLASS_FILES=()
while IFS= read -r plik; do
    CLASS_FILES+=("$(winpath "$plik")")
done < <(find "$BUILD/classes" -name '*.class' | sort)

uruchom_d8 \
    --min-api 29 \
    --lib "$(winpath "$ANDROID_JAR")" \
    --output "$(winpath "$BUILD/dex")" \
    "${CLASS_FILES[@]}"

# 6. Dołożenie classes.dex do APK.
echo "Dodaję classes.dex do APK…"
(cd "$BUILD/dex" && jar -uf "$(winpath "$BUILD/niepodpisane.apk")" classes.dex)

# 7. Wyrównanie (zipalign) i podpisanie (apksigner).
echo "Wyrównuję i podpisuję APK…"
"$ZIPALIGN" -f -p 4 \
    "$(winpath "$BUILD/niepodpisane.apk")" \
    "$(winpath "$BUILD/wyrownane.apk")"

uruchom_apksigner sign \
    --ks "$(winpath "$KLUCZ")" \
    --ks-key-alias "$KLUCZ_ALIAS" \
    --ks-pass "pass:$KLUCZ_HASLO" \
    --key-pass "pass:$KLUCZ_HASLO" \
    --out "$(winpath "$BUILD/skrzynka.apk")" \
    "$(winpath "$BUILD/wyrownane.apk")"

uruchom_apksigner verify "$(winpath "$BUILD/skrzynka.apk")"

echo "Gotowe: $BUILD/skrzynka.apk"
