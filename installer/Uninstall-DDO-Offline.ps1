<#
.SYNOPSIS
    Cleanly uninstalls DDO Offline while offering to preserve player character saves.
#>
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms

$AppRoot = Split-Path -Parent $PSScriptRoot
$ans = [System.Windows.Forms.MessageBox]::Show(
    "Remove Dungeons & Dragons Online - Offline Edition from:`n$AppRoot?`n`nClick YES to remove app files (keeping your saved characters in Documents\DDO-Offline-Backup).`nClick NO to remove everything including saves.`nClick CANCEL to abort.",
    "Uninstall DDO Offline",
    [System.Windows.Forms.MessageBoxButtons]::YesNoCancel,
    [System.Windows.Forms.MessageBoxIcon]::Question
)
if ($ans -eq [System.Windows.Forms.DialogResult]::Cancel) { exit 0 }

if ($ans -eq [System.Windows.Forms.DialogResult]::Yes) {
    $db = Join-Path $AppRoot "data\ddo_offline.db"
    if (Test-Path $db) {
        $bak = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "DDO-Offline-Backup"
        New-Item -ItemType Directory -Force -Path $bak | Out-Null
        Copy-Item $db (Join-Path $bak "ddo_offline.db") -Force
        if (Test-Path (Join-Path $AppRoot "config.json")) {
            Copy-Item (Join-Path $AppRoot "config.json") (Join-Path $bak "config.json") -Force
        }
    }
}

# Remove shortcuts & Add/Remove Programs entry
$deskLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Play DDO Offline.lnk"
if (Test-Path $deskLnk) { Remove-Item $deskLnk -Force -ErrorAction SilentlyContinue }
$smDir = Join-Path ([Environment]::GetFolderPath("Programs")) "DDO Offline"
if (Test-Path $smDir) { Remove-Item $smDir -Recurse -Force -ErrorAction SilentlyContinue }
Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\DDOOffline" -Force -ErrorAction SilentlyContinue

# Schedule folder removal after script exits
Start-Process -FilePath "cmd.exe" -ArgumentList "/c ping 127.0.0.1 -n 3 >nul & rmdir /s /q `"$AppRoot`"" -WindowStyle Hidden
[System.Windows.Forms.MessageBox]::Show("DDO Offline has been uninstalled.", "DDO Offline", "OK", "Information") | Out-Null
