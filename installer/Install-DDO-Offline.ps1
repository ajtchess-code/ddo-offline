<#
.SYNOPSIS
    Dungeons & Dragons Online — Offline Edition Native Windows Installer (GPL-3.0).
    Styled to match DDO's native dark-gothic crimson & antique-gold installer.
    Requires NO administrator privileges and NO pre-installed Python or Git.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "DDO-Offline"),
    [string]$Repo = "ajtchess-code/ddo-offline",
    [string]$Branch = "main",
    [switch]$Silent
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.Windows.Forms.Application]::EnableVisualStyles()

# --- Theme Palette (Authentic DDO Native Installer / Eberron Gothic) ---
$C_BG       = [System.Drawing.Color]::FromArgb(13, 13, 19)
$C_PANEL    = [System.Drawing.Color]::FromArgb(20, 20, 30)
$C_SIDE     = [System.Drawing.Color]::FromArgb(16, 14, 22)
$C_INPUT    = [System.Drawing.Color]::FromArgb(10, 10, 15)
$C_GOLD     = [System.Drawing.Color]::FromArgb(217, 164, 65)
$C_GOLD_DIM = [System.Drawing.Color]::FromArgb(138, 104, 42)
$C_CRIMSON  = [System.Drawing.Color]::FromArgb(156, 22, 22)
$C_CRIM_HI  = [System.Drawing.Color]::FromArgb(204, 32, 32)
$C_TEXT     = [System.Drawing.Color]::FromArgb(236, 234, 244)
$C_MUTED    = [System.Drawing.Color]::FromArgb(168, 162, 184)
$C_OK       = [System.Drawing.Color]::FromArgb(92, 214, 133)
$C_WARN     = [System.Drawing.Color]::FromArgb(242, 184, 75)

$F_TITLE   = New-Object System.Drawing.Font("Georgia", 15, [System.Drawing.FontStyle]::Bold)
$F_SUB     = New-Object System.Drawing.Font("Georgia", 11, [System.Drawing.FontStyle]::Regular)
$F_H2      = New-Object System.Drawing.Font("Georgia", 12, [System.Drawing.FontStyle]::Bold)
$F_BODY    = New-Object System.Drawing.Font("Segoe UI", 9.5, [System.Drawing.FontStyle]::Regular)
$F_BOLD    = New-Object System.Drawing.Font("Segoe UI", 9.5, [System.Drawing.FontStyle]::Bold)
$F_SMALL   = New-Object System.Drawing.Font("Segoe UI", 8.5, [System.Drawing.FontStyle]::Regular)
$F_MONO    = New-Object System.Drawing.Font("Consolas", 8.5, [System.Drawing.FontStyle]::Regular)

$PYTHON_EMBED_URL = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip"

function Find-DdoInstall {
    $candidates = @(
        "C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online",
        "C:\Program Files\StandingStoneGames\Dungeons & Dragons Online",
        "C:\Program Files (x86)\Steam\steamapps\common\Dungeons & Dragons Online",
        "C:\Program Files\Steam\steamapps\common\Dungeons & Dragons Online",
        "C:\Program Files (x86)\Turbine\DDO Unlimited",
        "C:\Games\Dungeons & Dragons Online",
        "D:\SteamLibrary\steamapps\common\Dungeons & Dragons Online",
        "D:\Games\Dungeons & Dragons Online"
    )
    foreach ($p in $candidates) {
        if ((Test-Path (Join-Path $p "x64\dndclient64.exe")) -or (Test-Path (Join-Path $p "dndclient.exe"))) {
            return $p
        }
    }
    return ""
}

function Find-SystemPython {
    foreach ($cmd in @("python", "python3", "py")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        try {
            $args = if ($cmd -eq "py") { @("-3", "-c", "import sys; print(sys.executable); print(sys.version_info[0], sys.version_info[1])") }
                    else { @("-c", "import sys; print(sys.executable); print(sys.version_info[0], sys.version_info[1])") }
            $out = & $found.Source @args 2>$null
            if ($out -and $out.Count -ge 2) {
                $exe = $out[0].Trim()
                $parts = $out[1].Trim().Split(" ")
                if ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 10 -and (Test-Path $exe)) {
                    # Skip WindowsApps stub
                    if ($exe -notlike "*WindowsApps*") { return $exe }
                }
            }
        } catch {}
    }
    return ""
}

function New-DdoButton {
    param([string]$Text, [int]$X, [int]$Y, [int]$W = 116, [int]$H = 34, [bool]$Primary = $false)
    $btn = New-Object System.Windows.Forms.Button
    $btn.Text = $Text
    $btn.Location = New-Object System.Drawing.Point($X, $Y)
    $btn.Size = New-Object System.Drawing.Size($W, $H)
    $btn.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $btn.Font = $F_BOLD
    $btn.Cursor = [System.Windows.Forms.Cursors]::Hand
    if ($Primary) {
        $btn.BackColor = $C_CRIMSON
        $btn.ForeColor = [System.Drawing.Color]::White
        $btn.FlatAppearance.BorderColor = $C_GOLD
        $btn.FlatAppearance.BorderSize = 1
        $btn.FlatAppearance.MouseOverBackColor = $C_CRIM_HI
    } else {
        $btn.BackColor = [System.Drawing.Color]::FromArgb(32, 30, 44)
        $btn.ForeColor = $C_TEXT
        $btn.FlatAppearance.BorderColor = $C_GOLD_DIM
        $btn.FlatAppearance.BorderSize = 1
        $btn.FlatAppearance.MouseOverBackColor = [System.Drawing.Color]::FromArgb(46, 43, 62)
    }
    return $btn
}

function Create-Shortcut {
    param([string]$LnkPath, [string]$Target, [string]$Arguments, [string]$WorkDir, [string]$IconPath, [string]$Description)
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($LnkPath)
    $sc.TargetPath = $Target
    if ($Arguments) { $sc.Arguments = $Arguments }
    if ($WorkDir) { $sc.WorkingDirectory = $WorkDir }
    if ($IconPath -and (Test-Path $IconPath)) { $sc.IconLocation = "$IconPath,0" }
    if ($Description) { $sc.Description = $Description }
    $sc.WindowStyle = 7
    $sc.Save()
}

function Invoke-DdoInstall {
    param(
        [string]$TargetDir,
        [string]$DdoPath,
        [bool]$CreateDesktop,
        [bool]$CreateStartMenu,
        [bool]$AllowEmbedPython,
        [scriptblock]$OnProgress
    )
    $report = {
        param([int]$pct, [string]$msg)
        if ($OnProgress) { & $OnProgress $pct $msg }
    }

    & $report 5 "Preparing installation directory: $TargetDir"
    New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $TargetDir "data") | Out-Null

    # 1. Resolve or download Python 3.10+ runtime
    $pyExe = Find-SystemPython
    $embedPy = Join-Path $TargetDir "runtime\python.exe"
    if (-not $pyExe -and (Test-Path $embedPy)) { $pyExe = $embedPy }

    if (-not $pyExe) {
        if (-not $AllowEmbedPython) {
            throw "Python 3.10+ was not found and bundled Python download is disabled."
        }
        & $report 15 "Python 3.10+ not found. Downloading standalone Python 3.12 runtime (~10 MB)..."
        $rtDir = Join-Path $TargetDir "runtime"
        New-Item -ItemType Directory -Force -Path $rtDir | Out-Null
        $pyZip = Join-Path $env:TEMP "ddo_offline_py312.zip"
        Invoke-WebRequest -Uri $PYTHON_EMBED_URL -OutFile $pyZip -UseBasicParsing
        & $report 28 "Extracting standalone Python 3.12 runtime..."
        if (Test-Path $rtDir) { Remove-Item -Recurse -Force $rtDir -ErrorAction SilentlyContinue }
        [System.IO.Compression.ZipFile]::ExtractToDirectory($pyZip, $rtDir)
        Remove-Item $pyZip -Force -ErrorAction SilentlyContinue
        # Configure ._pth so `python -m ddo_offline` finds parent directory cleanly
        $pth = Get-ChildItem -Path $rtDir -Filter "python*._pth" | Select-Object -First 1
        if ($pth) {
            $lines = Get-Content $pth.FullName
            $lines = @("..") + $lines + @("import site")
            Set-Content -Path $pth.FullName -Value $lines -Encoding ASCII
        }
        $pyExe = $embedPy
        & $report 35 "Standalone Python runtime ready: $pyExe"
    } else {
        & $report 30 "Using Python runtime: $pyExe"
    }

    # 2. Fetch latest build from GitHub (always up-to-date!)
    $remoteSha = ""
    $remoteVer = "0.2.0"
    $zipUrl = "https://github.com/$Repo/archive/refs/heads/$Branch.zip"
    try {
        & $report 40 "Querying GitHub ($Repo @ $Branch) for latest build..."
        $hdrs = @{ "User-Agent" = "ddo-offline-installer"; "Accept" = "application/vnd.github+json" }
        $cInfo = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/commits/$Branch" -Headers $hdrs -TimeoutSec 15
        if ($cInfo -and $cInfo.sha) {
            $remoteSha = [string]$cInfo.sha
            $zipUrl = "https://github.com/$Repo/archive/$remoteSha.zip"
            & $report 45 ("Found latest commit: " + $remoteSha.Substring(0, 7))
        }
    } catch {
        & $report 45 "GitHub API rate-limited or unreachable; falling back to branch zipball..."
    }

    $dlZip = Join-Path $env:TEMP "ddo_offline_src.zip"
    & $report 50 "Downloading DDO Offline from GitHub..."
    Invoke-WebRequest -Uri $zipUrl -OutFile $dlZip -Headers @{ "User-Agent" = "ddo-offline-installer" } -UseBasicParsing

    & $report 65 "Extracting files (preserving any existing saves & config)..."
    $stage = Join-Path $env:TEMP ("ddo_offline_stage_" + [guid]::NewGuid().ToString("N"))
    [System.IO.Compression.ZipFile]::ExtractToDirectory($dlZip, $stage)
    Remove-Item $dlZip -Force -ErrorAction SilentlyContinue

    $topDirs = Get-ChildItem -Path $stage -Directory
    $srcRoot = if ($topDirs.Count -eq 1 -and (Test-Path (Join-Path $topDirs[0].FullName "ddo_offline"))) {
        $topDirs[0].FullName
    } else { $stage }

    $protected = @("config.json", "data\ddo_offline.db", "data\ddo_offline.db-wal", "data\ddo_offline.db-shm", "data\install_meta.json")
    Get-ChildItem -Path $srcRoot -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($srcRoot.Length).TrimStart("\")
        if ($protected -contains $rel.ToLowerInvariant()) { return }
        if ($rel -like "__pycache__\*" -or $rel -like "*\__pycache__\*") { return }
        $dst = Join-Path $TargetDir $rel
        $dstParent = Split-Path $dst -Parent
        if (-not (Test-Path $dstParent)) { New-Item -ItemType Directory -Force -Path $dstParent | Out-Null }
        Copy-Item -Path $_.FullName -Destination $dst -Force
    }
    Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue

    # 3. Write or update config.json cleanly without wiping custom user settings
    & $report 76 "Configuring DDO client path & local settings..."
    $cfgPath = Join-Path $TargetDir "config.json"
    if (Test-Path $cfgPath) {
        $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
        if ($DdoPath) { $cfg.ddo_install_dir = $DdoPath }
    } else {
        $cfg = [ordered]@{
            ddo_install_dir     = $DdoPath
            ddobuilder_data_dir = ""
            world_name          = "Offline Eberron"
            account_name        = "offline_hero"
            subscription_name   = "DDO_OFFLINE_SUB"
            language            = "EN"
            bind_host           = "127.0.0.1"
            gls_http_port       = 8080
            world_udp_port      = 9000
            zone_udp_port       = 9001
            chat_udp_port       = 2900
            database_path       = "data/ddo_offline.db"
            capture_dir         = "captures"
            community_url       = "https://discord.gg/ddo-offline"
            support_url         = "https://discord.com/channels/1577710697092092164/1578105367806615634"
        }
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($cfgPath, ($cfg | ConvertTo-Json -Depth 4), $utf8NoBom)

    # Record install_meta.json so built-in auto-updater knows installed commit
    $initPy = Join-Path $TargetDir "ddo_offline\__init__.py"
    if (Test-Path $initPy) {
        $m = Select-String -Path $initPy -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
        if ($m) { $remoteVer = $m.Matches[0].Groups[1].Value }
    }
    $meta = [ordered]@{
        repo       = $Repo
        branch     = $Branch
        channel    = "main"
        version    = $remoteVer
        commit_sha = $remoteSha
        python_exe = $pyExe
        updated_at = (Get-Date).ToUniversalTime().ToString("o")
    }
    [System.IO.File]::WriteAllText((Join-Path $TargetDir "data\install_meta.json"), ($meta | ConvertTo-Json -Depth 3), $utf8NoBom)

    # 4. Seed SQLite zone catalog (18 zones, 19 portals, 1,968 spawns) cleanly
    & $report 84 "Seeding 18 Stormreach & Korthos zones into local database..."
    Push-Location $TargetDir
    try {
        & $pyExe -c "from ddo_offline.zone_importer import seed_zone_catalog_if_empty; r=seed_zone_catalog_if_empty(force=True); print(r)" | Out-Null
    } finally {
        Pop-Location
    }

    # 5. Create Desktop & Start Menu shortcuts (using player's own DDO icon if installed!)
    & $report 92 "Creating shortcuts & registering uninstaller..."
    $iconPath = ""
    if ($DdoPath) {
        foreach ($cand in @("dndlauncher.exe", "x64\dndclient64.exe", "dndclient.exe")) {
            $cp = Join-Path $DdoPath $cand
            if (Test-Path $cp) { $iconPath = $cp; break }
        }
    }
    if (-not $iconPath) {
        $customIco = Join-Path $TargetDir "installer\ddo_offline.ico"
        if (Test-Path $customIco) { $iconPath = $customIco }
    }
    $psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $launchPs1 = Join-Path $TargetDir "installer\Launch-DDO-Offline.ps1"
    $uninstPs1 = Join-Path $TargetDir "installer\Uninstall-DDO-Offline.ps1"
    $launchArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$launchPs1`""
    $uninstArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$uninstPs1`""

    if ($CreateDesktop) {
        $desk = [Environment]::GetFolderPath("Desktop")
        Create-Shortcut -LnkPath (Join-Path $desk "Play DDO Offline.lnk") `
            -Target $psExe -Arguments $launchArgs -WorkDir $TargetDir `
            -IconPath $iconPath -Description "Launch Dungeons & Dragons Online — Offline Edition (with Auto-Updater)"
    }
    if ($CreateStartMenu) {
        $smDir = Join-Path ([Environment]::GetFolderPath("Programs")) "DDO Offline"
        New-Item -ItemType Directory -Force -Path $smDir | Out-Null
        Create-Shortcut -LnkPath (Join-Path $smDir "Play DDO Offline.lnk") `
            -Target $psExe -Arguments $launchArgs -WorkDir $TargetDir `
            -IconPath $iconPath -Description "Launch DDO Offline"
        Create-Shortcut -LnkPath (Join-Path $smDir "Update DDO Offline.lnk") `
            -Target (Join-Path $TargetDir "installer\Update-DDO-Offline.cmd") -Arguments "" -WorkDir $TargetDir `
            -IconPath $iconPath -Description "Check GitHub for DDO Offline Updates"
        Create-Shortcut -LnkPath (Join-Path $smDir "Uninstall DDO Offline.lnk") `
            -Target $psExe -Arguments $uninstArgs -WorkDir $TargetDir `
            -IconPath $iconPath -Description "Uninstall DDO Offline"
    }

    # Register in Windows Add/Remove Programs (HKCU — no admin required)
    $regKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\DDOOffline"
    New-Item -Path $regKey -Force | Out-Null
    Set-ItemProperty -Path $regKey -Name "DisplayName" -Value "Dungeons & Dragons Online - Offline Edition"
    Set-ItemProperty -Path $regKey -Name "DisplayVersion" -Value $remoteVer
    Set-ItemProperty -Path $regKey -Name "Publisher" -Value "DDO Offline Open-Source Contributors (GPL-3.0)"
    Set-ItemProperty -Path $regKey -Name "InstallLocation" -Value $TargetDir
    Set-ItemProperty -Path $regKey -Name "UninstallString" -Value "`"$psExe`" $uninstArgs"
    Set-ItemProperty -Path $regKey -Name "URLInfoAbout" -Value "https://github.com/$Repo"
    if ($iconPath) { Set-ItemProperty -Path $regKey -Name "DisplayIcon" -Value $iconPath }

    & $report 100 "Installation complete! DDO Offline v$remoteVer is ready to play."
    return @{ Version = $remoteVer; Commit = $remoteSha; Python = $pyExe; TargetDir = $TargetDir }
}

# --- Silent CLI Mode ---
if ($Silent) {
    $ddo = Find-DdoInstall
    Invoke-DdoInstall -TargetDir $InstallDir -DdoPath $ddo -CreateDesktop $true -CreateStartMenu $true -AllowEmbedPython $true `
        -OnProgress { param($p, $m) Write-Host "[$p%] $m" } | Out-Null
    exit 0
}

# ==============================================================================
# NATIVE DDO-STYLED WINDOWS INSTALLER WIZARD (WinForms + Custom Eberron Chrome)
# ==============================================================================
$form = New-Object System.Windows.Forms.Form
$form.Text = "Dungeons & Dragons Online - Offline Edition Setup"
$form.Size = New-Object System.Drawing.Size(780, 540)
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = "FixedDialog"
$form.MaximizeBox = $false
$form.BackColor = $C_BG
$form.ForeColor = $C_TEXT

$detectedDdo = Find-DdoInstall
if ($detectedDdo) {
    foreach ($ic in @("dndlauncher.exe", "x64\dndclient64.exe")) {
        $p = Join-Path $detectedDdo $ic
        if (Test-Path $p) {
            try { $form.Icon = [System.Drawing.Icon]::ExtractAssociatedIcon($p); break } catch {}
        }
    }
}

# --- Top Gothic Banner (matches DDO Native Installer Header) ---
$banner = New-Object System.Windows.Forms.Panel
$banner.Location = New-Object System.Drawing.Point(0, 0)
$banner.Size = New-Object System.Drawing.Size(780, 74)
$banner.Add_Paint({
    param($s, $e)
    $g = $e.Graphics
    $rect = New-Object System.Drawing.Rectangle(0, 0, $s.Width, $s.Height)
    $br = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $rect,
        [System.Drawing.Color]::FromArgb(38, 12, 16),
        [System.Drawing.Color]::FromArgb(14, 14, 22),
        [System.Drawing.Drawing2D.LinearGradientMode]::Horizontal
    )
    $g.FillRectangle($br, $rect)
    $penGold = New-Object System.Drawing.Pen($C_GOLD, 2)
    $g.DrawLine($penGold, 0, $s.Height - 2, $s.Width, $s.Height - 2)
    $penDim = New-Object System.Drawing.Pen($C_GOLD_DIM, 1)
    $g.DrawLine($penDim, 0, $s.Height - 5, $s.Width, $s.Height - 5)
    # Ornate Eberron shield emblem on top-left
    $shieldRect = New-Object System.Drawing.Rectangle(18, 13, 44, 46)
    $brShield = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $shieldRect, $C_CRIM_HI, [System.Drawing.Color]::FromArgb(72, 8, 10), 90
    )
    $pts = @(
        (New-Object System.Drawing.Point(40, 14)),
        (New-Object System.Drawing.Point(60, 22)),
        (New-Object System.Drawing.Point(56, 44)),
        (New-Object System.Drawing.Point(40, 58)),
        (New-Object System.Drawing.Point(24, 44)),
        (New-Object System.Drawing.Point(20, 22))
    )
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.FillPolygon($brShield, $pts)
    $g.DrawPolygon($penGold, $pts)
    $fEmblem = New-Object System.Drawing.Font("Georgia", 13, [System.Drawing.FontStyle]::Bold)
    $g.DrawString("D", $fEmblem, [System.Drawing.Brushes]::Gold, 31, 24)
    $g.DrawString("DUNGEONS & DRAGONS ONLINE", $F_TITLE, (New-Object System.Drawing.SolidBrush($C_GOLD)), 76, 14)
    $g.DrawString("Offline Edition Installer  |  Open Source (GPL-3.0)  |  github.com/$Repo", $F_SMALL, (New-Object System.Drawing.SolidBrush($C_MUTED)), 78, 43)
})
$form.Controls.Add($banner)

# --- Left Gothic Stepper Sidebar ---
$sidebar = New-Object System.Windows.Forms.Panel
$sidebar.Location = New-Object System.Drawing.Point(0, 74)
$sidebar.Size = New-Object System.Drawing.Size(205, 370)
$sidebar.BackColor = $C_SIDE
$sidebar.Add_Paint({
    param($s, $e)
    $pen = New-Object System.Drawing.Pen($C_GOLD_DIM, 1)
    $e.Graphics.DrawLine($pen, $s.Width - 1, 0, $s.Width - 1, $s.Height)
})
$form.Controls.Add($sidebar)

$stepNames = @("1.  Welcome", "2.  License (GPL-3.0)", "3.  Setup & Folders", "4.  Installing", "5.  Complete")
$stepLabels = @()
for ($i = 0; $i -lt $stepNames.Count; $i++) {
    $lbl = New-Object System.Windows.Forms.Label
    $lbl.Text = $stepNames[$i]
    $lbl.Location = New-Object System.Drawing.Point(14, (28 + $i * 46))
    $lbl.Size = New-Object System.Drawing.Size(178, 34)
    $lbl.TextAlign = "MiddleLeft"
    $lbl.Font = $F_BOLD
    $lbl.Padding = New-Object System.Windows.Forms.Padding(10, 0, 0, 0)
    $sidebar.Controls.Add($lbl)
    $stepLabels += $lbl
}

$sideNote = New-Object System.Windows.Forms.Label
$sideNote.Text = "Clean-Room Emulator`n127.0.0.1 Local Server`nNever modifies official`nDDO game files."
$sideNote.Location = New-Object System.Drawing.Point(18, 286)
$sideNote.Size = New-Object System.Drawing.Size(172, 72)
$sideNote.Font = $F_SMALL
$sideNote.ForeColor = $C_MUTED
$sidebar.Controls.Add($sideNote)

# --- Main Content Host ---
$contentHost = New-Object System.Windows.Forms.Panel
$contentHost.Location = New-Object System.Drawing.Point(205, 74)
$contentHost.Size = New-Object System.Drawing.Size(575, 370)
$contentHost.BackColor = $C_PANEL
$form.Controls.Add($contentHost)

# --- Bottom Action Bar ---
$footer = New-Object System.Windows.Forms.Panel
$footer.Location = New-Object System.Drawing.Point(0, 444)
$footer.Size = New-Object System.Drawing.Size(780, 62)
$footer.BackColor = $C_BG
$footer.Add_Paint({
    param($s, $e)
    $pen = New-Object System.Drawing.Pen($C_GOLD_DIM, 1)
    $e.Graphics.DrawLine($pen, 0, 0, $s.Width, 0)
})
$form.Controls.Add($footer)

$btnCancel = New-DdoButton -Text "Cancel" -X 20 -Y 13 -W 104
$btnBack   = New-DdoButton -Text "< Back" -X 496 -Y 13 -W 112
$btnNext   = New-DdoButton -Text "Next >" -X 620 -Y 13 -W 132 -Primary $true
$footer.Controls.AddRange(@($btnCancel, $btnBack, $btnNext))

# --- PAGE 0: WELCOME ---
$p0 = New-Object System.Windows.Forms.Panel; $p0.Dock = "Fill"; $p0.BackColor = $C_PANEL
$p0Title = New-Object System.Windows.Forms.Label
$p0Title.Text = "Welcome to DDO Offline Setup"
$p0Title.Font = $F_H2; $p0Title.ForeColor = $C_GOLD
$p0Title.Location = New-Object System.Drawing.Point(28, 24); $p0Title.Size = New-Object System.Drawing.Size(510, 28)

$p0Body = New-Object System.Windows.Forms.Label
$p0Body.Font = $F_BODY; $p0Body.ForeColor = $C_TEXT
$p0Body.Location = New-Object System.Drawing.Point(28, 64); $p0Body.Size = New-Object System.Drawing.Size(516, 260)
$p0Body.Text = @"
This wizard will install Dungeons & Dragons Online — Offline Edition on your computer.

What gets installed:
  •  Local 127.0.0.1 Turbine v2 Game Server & Web Dashboard
  •  18 playable Stormreach & Korthos zones with 19 live portals
  •  Offline DDO Store (0 DP) with official client artwork
  •  Built-in GitHub Auto-Updater (picks up new builds automatically)
  •  Standalone Python runtime if Python 3.10+ isn't already installed

Your official Dungeons & Dragons Online installation is NEVER modified — DDO Offline launches your unmodified client pointed at 127.0.0.1.

Click Next to review the GPL-3.0 open-source license.
"@
$p0.Controls.AddRange(@($p0Title, $p0Body))

# --- PAGE 1: LICENSE ---
$p1 = New-Object System.Windows.Forms.Panel; $p1.Dock = "Fill"; $p1.BackColor = $C_PANEL; $p1.Visible = $false
$p1Title = New-Object System.Windows.Forms.Label
$p1Title.Text = "GNU General Public License v3.0 (Open Source)"
$p1Title.Font = $F_H2; $p1Title.ForeColor = $C_GOLD
$p1Title.Location = New-Object System.Drawing.Point(28, 20); $p1Title.Size = New-Object System.Drawing.Size(510, 26)

$p1Box = New-Object System.Windows.Forms.TextBox
$p1Box.Multiline = $true; $p1Box.ReadOnly = $true; $p1Box.ScrollBars = "Vertical"
$p1Box.BackColor = $C_INPUT; $p1Box.ForeColor = $C_TEXT; $p1Box.Font = $F_MONO
$p1Box.BorderStyle = "FixedSingle"
$p1Box.Location = New-Object System.Drawing.Point(28, 56); $p1Box.Size = New-Object System.Drawing.Size(516, 244)
$p1Box.Text = @"
DDO Offline — Clean-Room Local Server Emulator for Dungeons & Dragons Online
Licensed under the GNU General Public License v3.0 (GPL-3.0-or-later)
Source Repository: https://github.com/$Repo

This program is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software Foundation,
either version 3 of the License, or (at your option) any later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE. See the full LICENSE file in the repository for details.

Clean-Room Notice:
- Requires your own legally installed copy of Dungeons & Dragons Online.
- Never modifies, patches, or redistributes proprietary game binaries or .dat assets.
- All icons and game assets are read locally at runtime from your own DDO folder.
"@

$chkAccept = New-Object System.Windows.Forms.CheckBox
$chkAccept.Text = "I accept the terms of the GNU General Public License v3.0"
$chkAccept.Font = $F_BOLD; $chkAccept.ForeColor = $C_GOLD
$chkAccept.Location = New-Object System.Drawing.Point(28, 314); $chkAccept.Size = New-Object System.Drawing.Size(480, 28)
$p1.Controls.AddRange(@($p1Title, $p1Box, $chkAccept))

# --- PAGE 2: FOLDERS & OPTIONS ---
$p2 = New-Object System.Windows.Forms.Panel; $p2.Dock = "Fill"; $p2.BackColor = $C_PANEL; $p2.Visible = $false
$p2Title = New-Object System.Windows.Forms.Label
$p2Title.Text = "Installation & DDO Client Folder"
$p2Title.Font = $F_H2; $p2Title.ForeColor = $C_GOLD
$p2Title.Location = New-Object System.Drawing.Point(28, 20); $p2Title.Size = New-Object System.Drawing.Size(510, 26)

$lblInst = New-Object System.Windows.Forms.Label
$lblInst.Text = "Install DDO Offline to (no Admin rights required):"
$lblInst.Font = $F_BOLD; $lblInst.ForeColor = $C_TEXT
$lblInst.Location = New-Object System.Drawing.Point(28, 58); $lblInst.Size = New-Object System.Drawing.Size(440, 20)

$txtInst = New-Object System.Windows.Forms.TextBox
$txtInst.Text = $InstallDir; $txtInst.BackColor = $C_INPUT; $txtInst.ForeColor = $C_TEXT; $txtInst.Font = $F_BODY
$txtInst.BorderStyle = "FixedSingle"
$txtInst.Location = New-Object System.Drawing.Point(28, 82); $txtInst.Size = New-Object System.Drawing.Size(420, 26)

$btnBrowseInst = New-DdoButton -Text "Browse..." -X 456 -Y 80 -W 88 -H 28

$lblDdo = New-Object System.Windows.Forms.Label
$lblDdo.Text = "Your existing Dungeons & Dragons Online folder:"
$lblDdo.Font = $F_BOLD; $lblDdo.ForeColor = $C_TEXT
$lblDdo.Location = New-Object System.Drawing.Point(28, 126); $lblDdo.Size = New-Object System.Drawing.Size(440, 20)

$txtDdo = New-Object System.Windows.Forms.TextBox
$txtDdo.Text = $detectedDdo; $txtDdo.BackColor = $C_INPUT; $txtDdo.ForeColor = $C_TEXT; $txtDdo.Font = $F_BODY
$txtDdo.BorderStyle = "FixedSingle"
$txtDdo.Location = New-Object System.Drawing.Point(28, 150); $txtDdo.Size = New-Object System.Drawing.Size(420, 26)

$btnBrowseDdo = New-DdoButton -Text "Browse..." -X 456 -Y 148 -W 88 -H 28

$lblDdoStatus = New-Object System.Windows.Forms.Label
$lblDdoStatus.Location = New-Object System.Drawing.Point(28, 180); $lblDdoStatus.Size = New-Object System.Drawing.Size(510, 20)
$lblDdoStatus.Font = $F_SMALL
$updateDdoStatus = {
    $p = $txtDdo.Text.Trim()
    if ($p -and ((Test-Path (Join-Path $p "x64\dndclient64.exe")) -or (Test-Path (Join-Path $p "dndclient.exe")))) {
        $lblDdoStatus.Text = "Verified: Found Dungeons & Dragons Online client executable."
        $lblDdoStatus.ForeColor = $C_OK
    } else {
        $lblDdoStatus.Text = "Optional now: You can also set your DDO folder later in config.json."
        $lblDdoStatus.ForeColor = $C_WARN
    }
}
& $updateDdoStatus
$txtDdo.Add_TextChanged($updateDdoStatus)

$chkDesk = New-Object System.Windows.Forms.CheckBox
$chkDesk.Text = "Create Desktop shortcut ('Play DDO Offline')"
$chkDesk.Checked = $true; $chkDesk.Font = $F_BODY; $chkDesk.ForeColor = $C_TEXT
$chkDesk.Location = New-Object System.Drawing.Point(28, 222); $chkDesk.Size = New-Object System.Drawing.Size(460, 24)

$chkStart = New-Object System.Windows.Forms.CheckBox
$chkStart.Text = "Create Start Menu shortcuts (Play, Update, Uninstall)"
$chkStart.Checked = $true; $chkStart.Font = $F_BODY; $chkStart.ForeColor = $C_TEXT
$chkStart.Location = New-Object System.Drawing.Point(28, 252); $chkStart.Size = New-Object System.Drawing.Size(460, 24)

$chkEmbed = New-Object System.Windows.Forms.CheckBox
$chkEmbed.Text = "Automatically download portable Python 3.12 if Python 3.10+ is missing"
$chkEmbed.Checked = $true; $chkEmbed.Font = $F_BODY; $chkEmbed.ForeColor = $C_TEXT
$chkEmbed.Location = New-Object System.Drawing.Point(28, 282); $chkEmbed.Size = New-Object System.Drawing.Size(500, 24)

$btnBrowseInst.Add_Click({
    $fbd = New-Object System.Windows.Forms.FolderBrowserDialog
    $fbd.SelectedPath = $txtInst.Text
    if ($fbd.ShowDialog() -eq "OK") { $txtInst.Text = $fbd.SelectedPath }
})
$btnBrowseDdo.Add_Click({
    $fbd = New-Object System.Windows.Forms.FolderBrowserDialog
    if ($txtDdo.Text) { $fbd.SelectedPath = $txtDdo.Text }
    if ($fbd.ShowDialog() -eq "OK") { $txtDdo.Text = $fbd.SelectedPath }
})

$p2.Controls.AddRange(@($p2Title, $lblInst, $txtInst, $btnBrowseInst, $lblDdo, $txtDdo, $btnBrowseDdo, $lblDdoStatus, $chkDesk, $chkStart, $chkEmbed))

# --- PAGE 3: INSTALLING (Authentic Gold/Crimson Patcher Progress Bar) ---
$p3 = New-Object System.Windows.Forms.Panel; $p3.Dock = "Fill"; $p3.BackColor = $C_PANEL; $p3.Visible = $false
$p3Title = New-Object System.Windows.Forms.Label
$p3Title.Text = "Installing Dungeons & Dragons Online — Offline Edition"
$p3Title.Font = $F_H2; $p3Title.ForeColor = $C_GOLD
$p3Title.Location = New-Object System.Drawing.Point(28, 22); $p3Title.Size = New-Object System.Drawing.Size(520, 26)

$lblProgStatus = New-Object System.Windows.Forms.Label
$lblProgStatus.Text = "Preparing installation..."
$lblProgStatus.Font = $F_BOLD; $lblProgStatus.ForeColor = $C_TEXT
$lblProgStatus.Location = New-Object System.Drawing.Point(28, 60); $lblProgStatus.Size = New-Object System.Drawing.Size(516, 22)

$script:progValue = 0
$progBar = New-Object System.Windows.Forms.Panel
$progBar.Location = New-Object System.Drawing.Point(28, 88); $progBar.Size = New-Object System.Drawing.Size(516, 26)
$progBar.BackColor = $C_INPUT
$progBar.Add_Paint({
    param($s, $e)
    $g = $e.Graphics
    $w = [int](($s.Width - 4) * ($script:progValue / 100.0))
    if ($w -gt 0) {
        $r = New-Object System.Drawing.Rectangle(2, 2, $w, ($s.Height - 4))
        $br = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
            $r, [System.Drawing.Color]::FromArgb(245, 200, 76), [System.Drawing.Color]::FromArgb(182, 118, 22), 90
        )
        $g.FillRectangle($br, $r)
    }
    $pen = New-Object System.Drawing.Pen($C_GOLD, 1)
    $g.DrawRectangle($pen, 0, 0, $s.Width - 1, $s.Height - 1)
    $txt = "$($script:progValue)%"
    $sz = $g.MeasureString($txt, $F_BOLD)
    $g.DrawString($txt, $F_BOLD, [System.Drawing.Brushes]::White, (($s.Width - $sz.Width) / 2), (($s.Height - $sz.Height) / 2))
})

$txtLog = New-Object System.Windows.Forms.TextBox
$txtLog.Multiline = $true; $txtLog.ReadOnly = $true; $txtLog.ScrollBars = "Vertical"
$txtLog.BackColor = $C_INPUT; $txtLog.ForeColor = $C_MUTED; $txtLog.Font = $F_MONO
$txtLog.BorderStyle = "FixedSingle"
$txtLog.Location = New-Object System.Drawing.Point(28, 126); $txtLog.Size = New-Object System.Drawing.Size(516, 214)

$p3.Controls.AddRange(@($p3Title, $lblProgStatus, $progBar, $txtLog))

# --- PAGE 4: COMPLETE ---
$p4 = New-Object System.Windows.Forms.Panel; $p4.Dock = "Fill"; $p4.BackColor = $C_PANEL; $p4.Visible = $false
$p4Title = New-Object System.Windows.Forms.Label
$p4Title.Text = "Installation Complete!"
$p4Title.Font = $F_H2; $p4Title.ForeColor = $C_GOLD
$p4Title.Location = New-Object System.Drawing.Point(28, 24); $p4Title.Size = New-Object System.Drawing.Size(510, 28)

$p4Body = New-Object System.Windows.Forms.Label
$p4Body.Font = $F_BODY; $p4Body.ForeColor = $C_TEXT
$p4Body.Location = New-Object System.Drawing.Point(28, 66); $p4Body.Size = New-Object System.Drawing.Size(516, 180)

$chkLaunchNow = New-Object System.Windows.Forms.CheckBox
$chkLaunchNow.Text = "Launch DDO Offline now"
$chkLaunchNow.Checked = $true; $chkLaunchNow.Font = $F_BOLD; $chkLaunchNow.ForeColor = $C_GOLD
$chkLaunchNow.Location = New-Object System.Drawing.Point(28, 268); $chkLaunchNow.Size = New-Object System.Drawing.Size(340, 28)
$p4.Controls.AddRange(@($p4Title, $p4Body, $chkLaunchNow))

$pages = @($p0, $p1, $p2, $p3, $p4)
$contentHost.Controls.AddRange($pages)
$script:currentPage = 0
$script:installedDir = $InstallDir

function Show-Page([int]$idx) {
    $script:currentPage = $idx
    for ($i = 0; $i -lt $pages.Count; $i++) {
        $pages[$i].Visible = ($i -eq $idx)
        if ($i -eq $idx) {
            $stepLabels[$i].BackColor = [System.Drawing.Color]::FromArgb(72, 16, 18)
            $stepLabels[$i].ForeColor = $C_GOLD
        } elseif ($i -lt $idx) {
            $stepLabels[$i].BackColor = $C_SIDE
            $stepLabels[$i].ForeColor = $C_OK
        } else {
            $stepLabels[$i].BackColor = $C_SIDE
            $stepLabels[$i].ForeColor = $C_MUTED
        }
    }
    $btnBack.Enabled = ($idx -in 1, 2)
    $btnCancel.Enabled = ($idx -lt 3)
    switch ($idx) {
        0 { $btnNext.Text = "Next >"; $btnNext.Enabled = $true }
        1 { $btnNext.Text = "Next >"; $btnNext.Enabled = $chkAccept.Checked }
        2 { $btnNext.Text = "Install"; $btnNext.Enabled = $true }
        3 { $btnNext.Text = "Installing..."; $btnNext.Enabled = $false }
        4 { $btnNext.Text = "Finish"; $btnNext.Enabled = $true; $btnCancel.Visible = $false; $btnBack.Visible = $false }
    }
}

$chkAccept.Add_CheckedChanged({
    if ($script:currentPage -eq 1) { $btnNext.Enabled = $chkAccept.Checked }
})

$btnCancel.Add_Click({ $form.Close() })
$btnBack.Add_Click({ if ($script:currentPage -gt 0 -and $script:currentPage -lt 3) { Show-Page ($script:currentPage - 1) } })

$btnNext.Add_Click({
    if ($script:currentPage -lt 2) {
        Show-Page ($script:currentPage + 1)
        return
    }
    if ($script:currentPage -eq 2) {
        $script:installedDir = $txtInst.Text.Trim()
        Show-Page 3
        $txtLog.Clear()
        [System.Windows.Forms.Application]::DoEvents()
        try {
            $res = Invoke-DdoInstall `
                -TargetDir $script:installedDir `
                -DdoPath $txtDdo.Text.Trim() `
                -CreateDesktop $chkDesk.Checked `
                -CreateStartMenu $chkStart.Checked `
                -AllowEmbedPython $chkEmbed.Checked `
                -OnProgress {
                    param($pct, $msg)
                    $script:progValue = $pct
                    $lblProgStatus.Text = $msg
                    $txtLog.AppendText("[$pct%] $msg`r`n")
                    $progBar.Invalidate()
                    [System.Windows.Forms.Application]::DoEvents()
                }
            $p4Body.Text = @"
Dungeons & Dragons Online — Offline Edition (v$($res.Version)) has been installed!

  Install Folder : $($res.TargetDir)
  Auto-Updater   : Enabled (tracks github.com/$Repo)
  Zones Ready    : 18 Stormreach & Korthos zones + 19 live portals

Every time you click 'Play DDO Offline', the launcher automatically checks GitHub for the latest fixes and updates itself while keeping your saved characters intact.
"@
            Show-Page 4
        } catch {
            $txtLog.AppendText("`r`nERROR: $($_.Exception.Message)`r`n")
            [System.Windows.Forms.MessageBox]::Show("Installation failed:`n$($_.Exception.Message)", "DDO Offline Setup", "OK", "Error") | Out-Null
            Show-Page 2
        }
        return
    }
    if ($script:currentPage -eq 4) {
        if ($chkLaunchNow.Checked) {
            $launcher = Join-Path $script:installedDir "installer\Launch-DDO-Offline.ps1"
            if (Test-Path $launcher) {
                Start-Process -FilePath (Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe") `
                    -ArgumentList "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`"" `
                    -WorkingDirectory $script:installedDir
            }
        }
        $form.Close()
    }
})

Show-Page 0
[void]$form.ShowDialog()
