# Instalacja odbiornika: kopiuje odbiornik.ps1 do %LOCALAPPDATA% i uruchamia go przy logowaniu.
# Przykład: instaluj.ps1 -Cel laptop -Serwer https://skrzynka.ts.net
#           instaluj.ps1 -Cel laptop -Serwer https://skrzynka.ts.net -Odinstaluj
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('laptop', 'pc')]
    [string]$Cel,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^https://\S+$')]
    [string]$Serwer,

    [switch]$Odinstaluj
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$katalog = Join-Path $env:LOCALAPPDATA 'JarvisOdbiornik'
$skrypt = Join-Path $katalog 'odbiornik.ps1'
$nazwaZadania = "JarvisOdbiornik-$Cel"
$skrot = Join-Path ([Environment]::GetFolderPath('Startup')) "$nazwaZadania.lnk"
$uzytkownik = "$env:USERDOMAIN\$env:USERNAME"

function Usun-Autostart {
    Unregister-ScheduledTask -TaskName $nazwaZadania -Confirm:$false -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $skrot) { Remove-Item -LiteralPath $skrot -Force }
}

if ($Odinstaluj) {
    Usun-Autostart
    Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
        Where-Object { $_.CommandLine -like "*$skrypt*-Cel $Cel*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    Write-Output "Odinstalowano odbiornik ($Cel)."
    exit 0
}

New-Item -ItemType Directory -Force -Path $katalog | Out-Null
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'odbiornik.ps1') -Destination $skrypt -Force

$argumenty = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$skrypt`" -Serwer $Serwer -Cel $Cel"
# Sam -WindowStyle Hidden nie wystarcza, gdy domyślnym terminalem jest Windows Terminal.
$argumentyConhost = "--headless powershell.exe $argumenty"

try {
    # Zadanie Harmonogramu: przy logowaniu bieżącego użytkownika, bez praw administratora, z restartem po awarii.
    $akcja = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument $argumentyConhost
    $wyzwalacz = New-ScheduledTaskTrigger -AtLogOn -User $uzytkownik
    $zasada = New-ScheduledTaskPrincipal -UserId $uzytkownik -LogonType Interactive -RunLevel Limited
    $ustawienia = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $nazwaZadania -Action $akcja -Trigger $wyzwalacz `
        -Principal $zasada -Settings $ustawienia -Force | Out-Null
    Start-ScheduledTask -TaskName $nazwaZadania
    Write-Output "Zainstalowano zadanie Harmonogramu '$nazwaZadania' i uruchomiono odbiornik."
} catch {
    # Harmonogram odmówił: skrót w Autostarcie, uruchamiany w tle (zminimalizowane okno).
    Write-Warning "Harmonogram niedostępny ($($_.Exception.Message)). Używam Autostartu."
    $powloka = New-Object -ComObject WScript.Shell
    $link = $powloka.CreateShortcut($skrot)
    $link.TargetPath = 'conhost.exe'
    $link.Arguments = $argumentyConhost
    $link.WindowStyle = 7
    $link.Save()
    Start-Process -FilePath 'conhost.exe' -ArgumentList $argumentyConhost -WindowStyle Hidden
    Write-Output "Zainstalowano skrót w Autostarcie i uruchomiono odbiornik."
}
