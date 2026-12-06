<#
.SYNOPSIS
    One-command installer for DDO Capture Helper (always runs as Administrator).
    Installs portable Python 3.12, the DDO packet decoder from GitHub, compiles/places
    DDO-Capture-Helper.exe with a requireAdministrator manifest, creates Desktop & Start Menu
    shortcuts, and launches the app.
#>
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$HelperRoot = Join-Path $env:LOCALAPPDATA "DDO-Capture-Helper"
$AppDir     = Join-Path $HelperRoot "app"
$PythonDir  = Join-Path $HelperRoot "python"
$ExePath    = Join-Path $HelperRoot "DDO-Capture-Helper.exe"

Write-Host "Installing DDO Capture Helper into $HelperRoot ..." -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $HelperRoot | Out-Null

# 1. Install portable embedded Python 3.12 if missing
$PyExe = Join-Path $PythonDir "python.exe"
if (-not (Test-Path $PyExe)) {
    Write-Host "  [1/4] Downloading portable Python 3.12 (~10 MB)..."
    $pyZip = Join-Path $HelperRoot "python-embed.zip"
    Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip" -OutFile $pyZip -UseBasicParsing
    New-Item -ItemType Directory -Force -Path $PythonDir | Out-Null
    Expand-Archive -Path $pyZip -DestinationPath $PythonDir -Force
    Remove-Item $pyZip -Force -ErrorAction SilentlyContinue
    Get-ChildItem $PythonDir -Filter "python*._pth" | ForEach-Object {
        $c = Get-Content $_.FullName -Raw
        if ($c -notmatch "import site") { Add-Content $_.FullName "`nimport site" }
        if ($c -notmatch [regex]::Escape($AppDir)) { Add-Content $_.FullName $AppDir }
    }
} else {
    Write-Host "  [1/4] Portable Python 3.12 already installed."
}

# 2. Download latest ddo-offline capture/decoder toolkit from GitHub
Write-Host "  [2/4] Downloading latest DDO decoder & task catalog from GitHub..."
$zipPath = Join-Path $HelperRoot "ddo-offline.zip"
$tmpDir  = Join-Path $HelperRoot "_tmp_extract"
Invoke-WebRequest -Uri "https://github.com/ajtchess-code/ddo-offline/archive/refs/heads/main.zip" -OutFile $zipPath -UseBasicParsing
if (Test-Path $tmpDir) { Remove-Item $tmpDir -Recurse -Force }
Expand-Archive -Path $zipPath -DestinationPath $tmpDir -Force
$inner = Get-ChildItem $tmpDir -Directory | Select-Object -First 1
if (-not $inner) { throw "Downloaded archive was empty." }
if (Test-Path $AppDir) { Remove-Item $AppDir -Recurse -Force }
Move-Item $inner.FullName $AppDir
Remove-Item $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item $zipPath -Force -ErrorAction SilentlyContinue

# 3. Compile native admin DDO-Capture-Helper.exe using built-in Windows .NET csc.exe
Write-Host "  [3/4] Building native DDO-Capture-Helper.exe (requireAdministrator)..."
$buildScript = Join-Path $AppDir "installer\build_capture_helper_exe.ps1"
& powershell -NoProfile -ExecutionPolicy Bypass -File $buildScript -OutExe $ExePath
if (-not (Test-Path $ExePath)) { throw "Failed to build $ExePath" }

# 4. Create Desktop & Start Menu shortcuts
Write-Host "  [4/4] Creating Desktop and Start Menu shortcuts..."
$wsh = New-Object -ComObject WScript.Shell
$desktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "DDO Capture Helper.lnk"
$startDir   = Join-Path ([Environment]::GetFolderPath("Programs")) "DDO Capture Helper"
New-Item -ItemType Directory -Force -Path $startDir | Out-Null
$startLnk   = Join-Path $startDir "DDO Capture Helper.lnk"

foreach ($lnk in @($desktopLnk, $startLnk)) {
    $sc = $wsh.CreateShortcut($lnk)
    $sc.TargetPath = $ExePath
    $sc.WorkingDirectory = $HelperRoot
    $sc.Description = "Record & auto-upload missing DDO packet captures (always runs as Administrator)"
    $sc.IconLocation = "$ExePath,0"
    $sc.Save()
}

Write-Host "`nDone! Launching DDO Capture Helper (UAC admin prompt will appear)..." -ForegroundColor Green
Start-Process -FilePath $ExePath -WorkingDirectory $HelperRoot
