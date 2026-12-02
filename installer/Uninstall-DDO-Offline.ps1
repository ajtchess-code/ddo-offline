<#
.SYNOPSIS
    Cleanly uninstalls DDO Offline while offering to preserve player character saves.

.NOTES
    Only files and folders that DDO Offline itself installs are removed. The install folder is
    deleted only if it is empty afterwards, so installing into a shared folder (e.g. D:\Games) or
    by mistake into the DDO client folder can never wipe unrelated files.
#>
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms

$AppRoot = Split-Path -Parent $PSScriptRoot

# Safety check: refuse to touch a folder that is not a DDO Offline install.
if (-not (Test-Path (Join-Path $AppRoot "ddo_offline\__init__.py"))) {
    [System.Windows.Forms.MessageBox]::Show(
        "This doesn't look like a DDO Offline install folder:`n$AppRoot`n`nNothing was removed.",
        "Uninstall DDO Offline", "OK", "Warning") | Out-Null
    exit 1
}

$ans = [System.Windows.Forms.MessageBox]::Show(
    "Remove Dungeons & Dragons Online - Offline Edition from:`n$AppRoot`n`n" +
    "YES = remove DDO Offline and KEEP a backup of your saved characters in Documents\DDO-Offline-Backup.`n" +
    "NO = remove DDO Offline AND permanently delete your saved characters.`n" +
    "CANCEL = do nothing.",
    "Uninstall DDO Offline",
    [System.Windows.Forms.MessageBoxButtons]::YesNoCancel,
    [System.Windows.Forms.MessageBoxIcon]::Question
)
if ($ans -eq [System.Windows.Forms.DialogResult]::Cancel) { exit 0 }

if ($ans -eq [System.Windows.Forms.DialogResult]::No) {
    $confirm = [System.Windows.Forms.MessageBox]::Show(
        "Permanently delete your saved characters too? This cannot be undone.",
        "Uninstall DDO Offline",
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Warning
    )
    if ($confirm -ne [System.Windows.Forms.DialogResult]::Yes) { exit 0 }
}

if ($ans -eq [System.Windows.Forms.DialogResult]::Yes) {
    $bak = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "DDO-Offline-Backup"
    New-Item -ItemType Directory -Force -Path $bak | Out-Null
    # Include SQLite's -wal/-shm side files so changes not yet merged into the .db are kept.
    foreach ($name in @("data\ddo_offline.db", "data\ddo_offline.db-wal", "data\ddo_offline.db-shm", "config.json")) {
        $src = Join-Path $AppRoot $name
        if (Test-Path $src) { Copy-Item $src (Join-Path $bak (Split-Path -Leaf $src)) -Force }
    }
}

# Remove shortcuts & Add/Remove Programs entry
$deskLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Play DDO Offline.lnk"
if (Test-Path $deskLnk) { Remove-Item $deskLnk -Force -ErrorAction SilentlyContinue }
$smDir = Join-Path ([Environment]::GetFolderPath("Programs")) "DDO Offline"
if (Test-Path $smDir) { Remove-Item $smDir -Recurse -Force -ErrorAction SilentlyContinue }
Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\DDOOffline" -Force -ErrorAction SilentlyContinue

# Only what DDO Offline installs (this script's own folder, `installer`, is removed last by cmd.exe).
# Folder -> a file that proves the folder is ours (generic names like `data` may belong to other apps
# in a shared folder). An empty marker means the name is specific enough on its own.
$ownedDirs = [ordered]@{
    "ddo_offline"     = "__init__.py"
    "tests"           = "test_turbine_protocol.py"
    "data"            = "zone_catalog.json.gz"
    "runtime"         = "python.exe"
    "captures"        = ""
    "docs"            = "img\banner.jpg"
    ".update_staging" = ""
    ".github"         = "workflows\tests.yml"
}
$ownedFiles = @("DDO-Offline-Launcher.exe", "DDO-Offline-Capture.exe", "config.json", "README.md", "LICENSE",
                "pyproject.toml", ".gitignore", "launcher_error.log")
foreach ($d in $ownedDirs.Keys) {
    $p = Join-Path $AppRoot $d
    if (-not (Test-Path $p)) { continue }
    $marker = $ownedDirs[$d]
    if ($marker -and -not (Test-Path (Join-Path $p $marker))) { continue }
    Remove-Item $p -Recurse -Force -ErrorAction SilentlyContinue
}
foreach ($f in $ownedFiles) {
    $p = Join-Path $AppRoot $f
    if (Test-Path $p) { Remove-Item $p -Force -ErrorAction SilentlyContinue }
}

# After this script exits: remove the `installer` folder, then the install folder only if it is now empty.
$installerDir = Join-Path $AppRoot "installer"
$cmd = "/c ping 127.0.0.1 -n 3 >nul & rmdir /s /q `"$installerDir`" & rmdir `"$AppRoot`" 2>nul"
Start-Process -FilePath "cmd.exe" -ArgumentList $cmd -WindowStyle Hidden
[System.Windows.Forms.MessageBox]::Show("DDO Offline has been uninstalled.", "DDO Offline", "OK", "Information") | Out-Null
