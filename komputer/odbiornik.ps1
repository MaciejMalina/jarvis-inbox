# Odbiornik przesyłek z telefonu na ten komputer (Windows PowerShell 5.1).
# Przykład: powershell.exe -NoProfile -ExecutionPolicy Bypass -File odbiornik.ps1 -Serwer https://skrzynka.ts.net -Cel laptop
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^https://\S+$')]
    [string]$Serwer,

    [Parameter(Mandatory = $true)]
    [ValidateSet('laptop', 'pc')]
    [string]$Cel,

    [string]$Folder = "$HOME\Downloads\Z telefonu",

    [switch]$RazPrzebieg
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
# Pasek postępu w 5.1 spowalnia pobieranie dużych plików wielokrotnie.
$ProgressPreference = 'SilentlyContinue'

# Schowek działa tylko w wątku STA.
if ([Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') {
    $argumenty = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Sta', '-File', $PSCommandPath,
        '-Serwer', $Serwer, '-Cel', $Cel, '-Folder', $Folder)
    if ($RazPrzebieg) { $argumenty += '-RazPrzebieg' }
    & powershell.exe @argumenty
    exit $LASTEXITCODE
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Zakazane = '[<>:"/\\|?*\x00-\x1F]'
$Zarezerwowane = @('CON', 'PRN', 'AUX', 'NUL') + (1..9 | ForEach-Object { "COM$_"; "LPT$_" })

function Get-BezpiecznaNazwa([string]$nazwa) {
    # Nazwa z serwera jest niezaufana: bierzemy sam rdzeń, bez ścieżki i znaków zabronionych.
    $nazwa = ($nazwa -split '[\\/]')[-1]
    $nazwa = [regex]::Replace($nazwa, $Zakazane, '_')
    $nazwa = $nazwa.Trim().TrimEnd('.', ' ')
    if ($nazwa -eq '') { $nazwa = 'plik' }
    $baza = ($nazwa -split '\.')[0]
    if ($Zarezerwowane -contains $baza.ToUpperInvariant()) { $nazwa = '_' + $nazwa }
    if ($nazwa.Length -gt 150) {
        $ext = [IO.Path]::GetExtension($nazwa)
        $nazwa = $nazwa.Substring(0, 150 - $ext.Length) + $ext
    }
    return $nazwa
}

function Get-WolnaSciezka([string]$folder, [string]$nazwa) {
    # Nigdy nie nadpisujemy: "nazwa (2).ext", "nazwa (3).ext"...
    $sciezka = Join-Path $folder $nazwa
    if (-not (Test-Path -LiteralPath $sciezka)) { return $sciezka }
    $baza = [IO.Path]::GetFileNameWithoutExtension($nazwa)
    $ext = [IO.Path]::GetExtension($nazwa)
    if ($baza -eq '') { $baza = $nazwa; $ext = '' }
    $nr = 2
    while (Test-Path -LiteralPath (Join-Path $folder "$baza ($nr)$ext")) { $nr++ }
    return Join-Path $folder "$baza ($nr)$ext"
}

function Get-AdresHttp([string]$tekst) {
    # Tylko jeden adres http/https, bez spacji i znaków sterujących; zwraca $null w innym przypadku.
    $t = $tekst.Trim()
    if ($t -match '\s') { return $null }
    $uri = $null
    if (-not [Uri]::TryCreate($t, [UriKind]::Absolute, [ref]$uri)) { return $null }
    if ($uri.Scheme -notin @('http', 'https')) { return $null }
    if ([string]::IsNullOrEmpty($uri.Host)) { return $null }
    return $uri
}

function Ustaw-ZoneId([string]$sciezka) {
    # Mark-of-the-Web: Windows ostrzeże przed otwarciem pliku z internetu.
    Set-Content -LiteralPath $sciezka -Stream Zone.Identifier -Value @('[ZoneTransfer]', 'ZoneId=3')
}

function Pobierz-Plik([string]$przesylkaUrl, [int]$nr, [string]$nazwaZSerwera, [string]$folder) {
    $nazwa = Get-BezpiecznaNazwa $nazwaZSerwera
    $sciezka = Get-WolnaSciezka $folder $nazwa
    $tymczasowy = Join-Path $folder ('.czesc-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        Invoke-WebRequest -Uri "$przesylkaUrl/plik/$nr" -OutFile $tymczasowy -UseBasicParsing | Out-Null
        Move-Item -LiteralPath $tymczasowy -Destination $sciezka
    } finally {
        if (Test-Path -LiteralPath $tymczasowy) { Remove-Item -LiteralPath $tymczasowy -Force }
    }
    Ustaw-ZoneId $sciezka
    return $sciezka
}

function Czekaj([int]$sekundy) {
    # Co 200 ms obsługujemy komunikaty, żeby dymek w zasobniku się pokazał.
    for ($i = 0; $i -lt $sekundy * 5; $i++) {
        Start-Sleep -Milliseconds 200
        [System.Windows.Forms.Application]::DoEvents()
    }
}

function Przetworz-Przesylke([string]$baza, $przesylka, [string]$folder, [hashtable]$stan) {
    $id = [string]$przesylka.id
    if ($id -notmatch '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$') {
        throw 'Nieprawidłowy identyfikator przesyłki.'
    }
    $przesylkaUrl = "$baza/$id"

    if (-not $stan.Gotowe.ContainsKey($id)) {
        $tekst = [string]$przesylka.tekst
        if (-not $stan.Tekst.ContainsKey($id) -and $tekst.Trim() -ne '') {
            [System.Windows.Forms.Clipboard]::SetText($tekst)
            $adres = Get-AdresHttp $tekst
            if ($adres) { Start-Process -FilePath $adres.AbsoluteUri }
            $stan.Tekst[$id] = $true
        }

        foreach ($plik in @($przesylka.pliki)) {
            $nr = [int]$plik.nr
            $klucz = "$id/$nr"
            if (-not $stan.Pliki.ContainsKey($klucz)) {
                $stan.Pliki[$klucz] = Pobierz-Plik $przesylkaUrl $nr ([string]$plik.nazwa) $folder
            }
        }

        # Wszystko zapisane: od tej chwili ponowne podejście do przesyłki nie pobiera ani nie pokazuje ponownie.
        $stan.Gotowe[$id] = $true
        $liczba = @($przesylka.pliki).Count
        $opis = if ($liczba -gt 0) { "$liczba plik(ów)" } else { 'tekst' }
        $script:ikona.ShowBalloonTip(5000, 'Z telefonu', "Odebrano: $opis", [System.Windows.Forms.ToolTipIcon]::Info)
    }

    $wynik = Invoke-RestMethod -Uri $przesylkaUrl -Method Delete -Headers @{ 'X-Skrzynka' = '1' }
    if ($wynik.ok -ne $true) { throw "Serwer nie potwierdził odbioru: $($wynik.blad)" }
}

# Start: wymuszamy, że działa tylko jedna instancja dla danego celu.
$mutex = New-Object System.Threading.Mutex($false, "Local\JarvisOdbiornik-$Cel")
if (-not $mutex.WaitOne(0)) {
    Write-Output "Odbiornik ($Cel) już działa."
    $mutex.Dispose()
    exit 0
}

$kod = 0
$baza = "$($Serwer.TrimEnd('/'))/komputery/$Cel"
$script:ikona = $null
try {
    New-Item -ItemType Directory -Force -Path $Folder | Out-Null
    $script:ikona = New-Object System.Windows.Forms.NotifyIcon
    $script:ikona.Icon = [System.Drawing.SystemIcons]::Information
    $script:ikona.Text = "Jarvis odbiornik ($Cel)"
    $script:ikona.Visible = $true

    $stan = @{ Pliki = @{}; Tekst = @{}; Gotowe = @{} }
    $pauza = 5
    while ($true) {
        try {
            $lista = Invoke-RestMethod -Uri "$baza/oczekujace" -Method Get
            if ($lista.ok -ne $true) { throw "Serwer zwrócił błąd: $($lista.blad)" }
            foreach ($przesylka in @($lista.przesylki)) {
                Przetworz-Przesylke $baza $przesylka $Folder $stan
            }
            $pauza = 5
        } catch {
            Write-Warning "Odbiornik ($Cel): $($_.Exception.Message)"
            $kod = 1
            $pauza = [Math]::Min(60, $pauza * 2)
        }
        if ($RazPrzebieg) { break }
        Czekaj $pauza
    }
} finally {
    if ($script:ikona) { $script:ikona.Dispose() }
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
exit $kod
