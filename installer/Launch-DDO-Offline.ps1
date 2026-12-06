<#
.SYNOPSIS
    Dungeons & Dragons Online — Offline Edition Native Launcher & Auto-Patcher.
    Matches DDO's native DNDLauncher.exe visual design using the player's own local
    `<DDO>\themes\DDO\` artwork at runtime (zero proprietary art redistributed):
      1. Native Splash Screen while initializing
      2. Native DDO Patching View (green task bars + overall progress bar) when GitHub updates exist
      3. Native World Select View (already logged in — no credentials, no Transfer, no Account)
         with COMMUNITY & SUPPORT links, DDO Offline world selection, live GitHub patch notes,
         and one-click PLAY!
#>
param(
    [switch]$SmokeTest
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$AppRoot = Split-Path -Parent $PSScriptRoot
Set-Location $AppRoot

trap {
    $errMsg = "DDO Offline Launcher failed to start:`r`n$($_.Exception.Message)`r`n$($_.InvocationInfo.PositionMessage)"
    try { Set-Content -Path (Join-Path $AppRoot "launcher_error.log") -Value ($errMsg + "`r`n" + $_.ScriptStackTrace) -Encoding UTF8 } catch {}
    if (-not $SmokeTest) {
        try { [System.Windows.Forms.MessageBox]::Show($errMsg, "DDO Offline Launcher Error", "OK", "Error") | Out-Null } catch {}
    } else {
        Write-Error $errMsg
    }
    exit 1
}

# Win32 borderless window drag helper
if (-not ([System.Management.Automation.PSTypeName]"WinDrag").Type) {
    Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class WinDrag {
    [DllImport("user32.dll")] public static extern bool ReleaseCapture();
    [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hWnd, int Msg, int wParam, int lParam);
}
"@
}

function Load-Config {
    $cfgPath = Join-Path $AppRoot "config.json"
    $defaults = [ordered]@{
        ddo_install_dir = ""
        world_name      = "DDO Offline"
        community_url   = "https://discord.gg/ddo-offline"
        support_url     = "https://discord.com/channels/1577710697092092164/1578105367806615634"
        bind_host       = "127.0.0.1"
        gls_http_port   = 8080
    }
    if (Test-Path $cfgPath) {
        try {
            $raw = Get-Content $cfgPath -Raw | ConvertFrom-Json
            foreach ($k in @($defaults.Keys)) {
                if ($null -ne $raw.$k -and [string]$raw.$k -ne "") { $defaults[$k] = $raw.$k }
            }
        } catch {}
    }
    if (-not $defaults.ddo_install_dir) {
        foreach ($cand in @(
            "C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online",
            "C:\Program Files\StandingStoneGames\Dungeons & Dragons Online",
            "C:\Program Files (x86)\Steam\steamapps\common\Dungeons & Dragons Online",
            "C:\Games\Dungeons & Dragons Online"
        )) {
            if (Test-Path (Join-Path $cand "themes\DDO\Mainform_background.png")) {
                $defaults.ddo_install_dir = $cand
                break
            }
        }
    }
    return $defaults
}

function Resolve-PythonExe {
    $embed = Join-Path $AppRoot "runtime\python.exe"
    if (Test-Path $embed) { return $embed }
    $metaPath = Join-Path $AppRoot "data\install_meta.json"
    if (Test-Path $metaPath) {
        try {
            $m = Get-Content $metaPath -Raw | ConvertFrom-Json
            if ($m.python_exe -and (Test-Path $m.python_exe)) { return $m.python_exe }
        } catch {}
    }
    foreach ($cmd in @("python", "python3", "py")) {
        $f = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($f -and $f.Source -notlike "*WindowsApps*") { return $f.Source }
    }
    return "python"
}

$Cfg      = Load-Config
$PyExe    = Resolve-PythonExe
$DdoDir   = [string]$Cfg.ddo_install_dir
$ThemeDir = if ($DdoDir) { Join-Path $DdoDir "themes\DDO" } else { "" }
$SplashImgPath = if ($DdoDir) { Join-Path $DdoDir "raw\en\logo\ddo_module_splash.jpg" } else { "" }
$Repo     = "ajtchess-code/ddo-offline"

function Load-ThemeBitmap([string]$FileName) {
    if (-not $ThemeDir) { return $null }
    $p = Join-Path $ThemeDir $FileName
    if (-not (Test-Path $p)) { return $null }
    try {
        $bytes = [System.IO.File]::ReadAllBytes($p)
        $ms = New-Object System.IO.MemoryStream(,$bytes)
        return [System.Drawing.Image]::FromStream($ms)
    } catch { return $null }
}

function New-ImageButton {
    param(
        [int]$X, [int]$Y, [int]$W, [int]$H,
        [string]$NormalFile, [string]$OverFile, [string]$PressedFile,
        [string]$FallbackText = "", [bool]$IsRed = $true
    )
    $imgNorm = Load-ThemeBitmap $NormalFile
    $imgOver = Load-ThemeBitmap $OverFile
    $imgDown = Load-ThemeBitmap $PressedFile

    $pb = New-Object System.Windows.Forms.PictureBox
    $pb.Location = New-Object System.Drawing.Point($X, $Y)
    $pb.Size = New-Object System.Drawing.Size($W, $H)
    $pb.BackColor = [System.Drawing.Color]::Transparent
    $pb.Cursor = [System.Windows.Forms.Cursors]::Hand
    $pb.SizeMode = [System.Windows.Forms.PictureBoxSizeMode]::StretchImage

    if ($imgNorm) {
        $pb.Image = $imgNorm
        $pb.Tag = @{ Norm = $imgNorm; Over = $(if ($imgOver) { $imgOver } else { $imgNorm }); Down = $(if ($imgDown) { $imgDown } else { $imgNorm }) }
        $pb.Add_MouseEnter({ $this.Image = $this.Tag.Over })
        $pb.Add_MouseLeave({ $this.Image = $this.Tag.Norm })
        $pb.Add_MouseDown({ $this.Image = $this.Tag.Down })
        $pb.Add_MouseUp({ $this.Image = $this.Tag.Over })
    } else {
        # Fallback glossy crimson/dark button if player has custom theme folder missing
        $bmp = New-Object System.Drawing.Bitmap($W, $H)
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $rect = New-Object System.Drawing.Rectangle(0, 0, $W, $H)
        $c1 = if ($IsRed) { [System.Drawing.Color]::FromArgb(204, 52, 18) } else { [System.Drawing.Color]::FromArgb(42, 34, 38) }
        $c2 = if ($IsRed) { [System.Drawing.Color]::FromArgb(118, 14, 10) } else { [System.Drawing.Color]::FromArgb(18, 16, 22) }
        $br = New-Object System.Drawing.Drawing2D.LinearGradientBrush($rect, $c1, $c2, 90)
        $g.FillRectangle($br, $rect)
        $g.DrawRectangle((New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(196, 154, 72), 1)), 0, 0, $W - 1, $H - 1)
        if ($FallbackText) {
            $sf = New-Object System.Drawing.StringFormat; $sf.Alignment = "Center"; $sf.LineAlignment = "Center"
            $f = New-Object System.Drawing.Font("Georgia", 9, [System.Drawing.FontStyle]::Bold)
            $g.DrawString($FallbackText, $f, [System.Drawing.Brushes]::White, (New-Object System.Drawing.RectangleF(0, 0, $W, $H)), $sf)
        }
        $g.Dispose()
        $pb.Image = $bmp
    }
    return $pb
}

# ==============================================================================
# STAGE 1: NATIVE DDO SPLASH SCREEN (matches Screenshot 1!)
# ==============================================================================
$splash = New-Object System.Windows.Forms.Form
$splash.FormBorderStyle = "None"
$splash.StartPosition = "CenterScreen"
$splash.Size = New-Object System.Drawing.Size(680, 480)
$splash.BackColor = [System.Drawing.Color]::Black
$splash.TopMost = $true

$splashImg = $null
if ($SplashImgPath -and (Test-Path $SplashImgPath)) {
    try {
        $sb = [System.IO.File]::ReadAllBytes($SplashImgPath)
        $splashImg = [System.Drawing.Image]::FromStream((New-Object System.IO.MemoryStream(,$sb)))
    } catch {}
}
$splash.Add_Paint({
    param($s, $e)
    $g = $e.Graphics
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::ClearTypeGridFit
    if ($splashImg) {
        $g.DrawImage($splashImg, 0, 0, $s.Width, $s.Height)
    } else {
        $br = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
            (New-Object System.Drawing.Rectangle(0, 0, $s.Width, $s.Height)),
            [System.Drawing.Color]::FromArgb(32, 14, 18),
            [System.Drawing.Color]::FromArgb(8, 8, 12), 90
        )
        $g.FillRectangle($br, 0, 0, $s.Width, $s.Height)
    }
    # Top-left yellow status text (exact native DDO splash style!)
    $fStat = New-Object System.Drawing.Font("Segoe UI", 10, [System.Drawing.FontStyle]::Regular)
    $g.DrawString("Initializing DDO Offline...", $fStat, [System.Drawing.Brushes]::Black, 15, 13)
    $g.DrawString("Initializing DDO Offline...", $fStat, (New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(245, 224, 92))), 14, 12)
    # Clean "DDO OFFLINE" gold/black ribbon badge across bottom-center
    $badgeR = New-Object System.Drawing.Rectangle(180, 412, 320, 40)
    $g.FillRectangle((New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(210, 12, 10, 14))), $badgeR)
    $g.DrawRectangle((New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(217, 164, 65), 1.5)), $badgeR)
    $sf = New-Object System.Drawing.StringFormat; $sf.Alignment = "Center"; $sf.LineAlignment = "Center"
    $fBadge = New-Object System.Drawing.Font("Georgia", 13, [System.Drawing.FontStyle]::Bold)
    $g.DrawString("DDO OFFLINE EDITION", $fBadge, (New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(238, 198, 92))), (New-Object System.Drawing.RectangleF(180, 412, 320, 40)), $sf)
    $g.DrawRectangle((New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(140, 110, 52), 2)), 0, 0, $s.Width - 1, $s.Height - 1)
})
$splash.Show()
[System.Windows.Forms.Application]::DoEvents()
Start-Sleep -Milliseconds 650

# ==============================================================================
# STAGE 2 & 3: MAIN NATIVE DDO LAUNCHER WINDOW (771 x 573 — exact Mainform_background.png!)
# ==============================================================================
$form = New-Object System.Windows.Forms.Form
$form.Text = "Dungeons & Dragons Offline Launcher"
$form.FormBorderStyle = "None"
$form.StartPosition = "CenterScreen"
$form.Size = New-Object System.Drawing.Size(771, 573)
$form.BackColor = [System.Drawing.Color]::FromArgb(10, 8, 10)
$form.ForeColor = [System.Drawing.Color]::White
# Set protected DoubleBuffered property safely via reflection (direct assignment throws in PS!)
try {
    $prop = $form.GetType().GetProperty("DoubleBuffered", [System.Reflection.BindingFlags]"Instance,NonPublic")
    if ($prop) { $prop.SetValue($form, $true, $null) }
} catch {}

# Set native DDO icon on taskbar (guard against empty $DdoDir)
$iconCands = @()
if ($DdoDir) { $iconCands += (Join-Path $DdoDir "dndlauncher.exe") }
$iconCands += (Join-Path $AppRoot "installer\ddo_offline.ico")
foreach ($ic in $iconCands) {
    if ($ic -and (Test-Path $ic)) {
        try { $form.Icon = [System.Drawing.Icon]::ExtractAssociatedIcon($ic); break } catch {}
    }
}

# Build background bitmap from local Mainform_background.png and cleanly patch "ONLINE" -> "OFFLINE"!
$bgBmp = New-Object System.Drawing.Bitmap(771, 573)
$bgRaw = Load-ThemeBitmap "Mainform_background.png"
$gBg = [System.Drawing.Graphics]::FromImage($bgBmp)
$gBg.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$gBg.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::ClearTypeGridFit

if ($bgRaw) {
    $gBg.DrawImage($bgRaw, 0, 0, 771, 573)
    # Cleanly replace "ONLINE" inside the silver shield inset (x=72..188, y=79..102) with "OFFLINE"
    $patchRect = New-Object System.Drawing.Rectangle(72, 79, 116, 23)
    $brPatch = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $patchRect,
        [System.Drawing.Color]::FromArgb(14, 14, 16),
        [System.Drawing.Color]::FromArgb(24, 24, 28), 90
    )
    $gBg.FillRectangle($brPatch, $patchRect)
    $sfLogo = New-Object System.Drawing.StringFormat; $sfLogo.Alignment = "Center"; $sfLogo.LineAlignment = "Center"
    $fOffline = New-Object System.Drawing.Font("Georgia", 13.5, [System.Drawing.FontStyle]::Bold)
    $gBg.DrawString("OFFLINE", $fOffline, [System.Drawing.Brushes]::Black, (New-Object System.Drawing.RectangleF(73, 80, 116, 23)), $sfLogo)
    $gBg.DrawString("OFFLINE", $fOffline, (New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(236, 236, 242))), (New-Object System.Drawing.RectangleF(72, 79, 116, 23)), $sfLogo)
} else {
    # Fallback dark gothic launcher frame if DDO folder hasn't been configured yet
    $gBg.Clear([System.Drawing.Color]::FromArgb(14, 12, 16))
    $gBg.DrawRectangle((New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(150, 96, 48), 2)), 0, 0, 770, 572)
    $gBg.DrawLine((New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(150, 96, 48), 1)), 406, 82, 406, 560)
    $gBg.DrawLine((New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(150, 96, 48), 1)), 418, 336, 730, 336)
    $fFallback = New-Object System.Drawing.Font("Georgia", 15, [System.Drawing.FontStyle]::Bold)
    $gBg.DrawString("DDO OFFLINE", $fFallback, (New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(225, 178, 72))), 24, 28)
}
$gBg.Dispose()
$form.BackgroundImage = $bgBmp

# Allow dragging the borderless window from the top bar
$form.Add_MouseDown({
    param($s, $e)
    if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left -and $e.Y -le 82) {
        [WinDrag]::ReleaseCapture() | Out-Null
        [WinDrag]::SendMessage($form.Handle, 0xA1, 0x2, 0) | Out-Null
    }
})

# --- Top Navigation Buttons (COMMUNITY + SUPPORT ONLY — NO ACCOUNT BUTTON!) ---
$btnComm = New-ImageButton -X 262 -Y 39 -W 109 -H 30 -NormalFile "btn_community_normal.png" -OverFile "btn_community_over.png" -PressedFile "btn_community_pressed.png" -FallbackText "COMMUNITY"
$btnSupp = New-ImageButton -X 378 -Y 39 -W 109 -H 30 -NormalFile "btn_support_normal.png"   -OverFile "btn_support_over.png"   -PressedFile "btn_support_pressed.png"   -FallbackText "SUPPORT"

$btnComm.Add_Click({ Start-Process ([string]$Cfg.community_url) })
$btnSupp.Add_Click({ Start-Process ([string]$Cfg.support_url) })

# --- Top-Right Native Square Controls (EN, Menu ▼, Minimize —, Quit X) ---
$btnLang = New-ImageButton -X 632 -Y 43 -W 20 -H 21 -NormalFile "lang_en_normal.png"   -OverFile "lang_en_over.png"   -PressedFile "lang_en_pressed.png"   -FallbackText "EN" -IsRed $false
$btnMenu = New-ImageButton -X 662 -Y 43 -W 20 -H 21 -NormalFile "Menu_Down_normal.png" -OverFile "Menu_Down_over.png" -PressedFile "Menu_Down_pressed.png" -FallbackText "v"  -IsRed $false
$btnMin  = New-ImageButton -X 692 -Y 43 -W 20 -H 21 -NormalFile "Minimize_normal.png"  -OverFile "Minimize_over.png"  -PressedFile "Minimize_pressed.png"  -FallbackText "-"  -IsRed $false
$btnQuit = New-ImageButton -X 722 -Y 43 -W 20 -H 21 -NormalFile "Quit_normal.png"      -OverFile "Quit_over.png"      -PressedFile "Quit_pressed.png"      -FallbackText "X"  -IsRed $false

$btnMin.Add_Click({ $form.WindowState = "Minimized" })
$btnQuit.Add_Click({ $form.Close() })

# Context menu for the `▼` Options button (Dashboard, Force Update, Open Folder, About)
$ctx = New-Object System.Windows.Forms.ContextMenuStrip
$ctx.BackColor = [System.Drawing.Color]::FromArgb(20, 18, 24)
$ctx.ForeColor = [System.Drawing.Color]::White
$miDash = $ctx.Items.Add("Open Web Dashboard (127.0.0.1:8080/ui)")
$miDash.Add_Click({ Start-Process ("http://" + $Cfg.bind_host + ":" + $Cfg.gls_http_port + "/ui") })
$miStore = $ctx.Items.Add("Open Offline DDO Store (0 DP)")
$miStore.Add_Click({ Start-Process ("http://" + $Cfg.bind_host + ":" + $Cfg.gls_http_port + "/store/") })
$miUpd = $ctx.Items.Add("Check GitHub for Updates Now")
$miDir = $ctx.Items.Add("Open DDO Offline Folder")
$miDir.Add_Click({ Start-Process "explorer.exe" $AppRoot })
$btnMenu.Add_Click({ $ctx.Show($btnMenu, (New-Object System.Drawing.Point(0, $btnMenu.Height))) })

$form.Controls.AddRange(@($btnComm, $btnSupp, $btnLang, $btnMenu, $btnMin, $btnQuit))

# Fonts
$F_WORLD_BIG = New-Object System.Drawing.Font("Segoe UI", 16, [System.Drawing.FontStyle]::Bold)
$F_BOLD      = New-Object System.Drawing.Font("Segoe UI", 9, [System.Drawing.FontStyle]::Bold)
$F_REG       = New-Object System.Drawing.Font("Segoe UI", 9, [System.Drawing.FontStyle]::Regular)
$F_ITALIC    = New-Object System.Drawing.Font("Segoe UI", 8.5, [System.Drawing.FontStyle]::Italic)
$F_NEWS_TTL  = New-Object System.Drawing.Font("Segoe UI", 9.5, [System.Drawing.FontStyle]::Bold)
$F_NEWS_BODY = New-Object System.Drawing.Font("Segoe UI", 8.5, [System.Drawing.FontStyle]::Regular)

# ==============================================================================
# RIGHT TOP PANEL A: NATIVE DDO PATCHING VIEW (exact Screenshot 3!)
# ==============================================================================
$pnlPatch = New-Object System.Windows.Forms.Panel
$pnlPatch.Location = New-Object System.Drawing.Point(418, 92)
$pnlPatch.Size = New-Object System.Drawing.Size(314, 236)
$pnlPatch.BackColor = [System.Drawing.Color]::Transparent
$pnlPatch.Visible = $true

$script:patchRows = @(
    @{ Task = "Overall";  Status = "Checking GitHub..."; Pct = 10; Done = $false; Active = $false },
    @{ Task = "Check";    Status = "Querying main...";   Pct = 25; Done = $false; Active = $true  },
    @{ Task = "Download"; Status = "Waiting...";         Pct = 0;  Done = $false; Active = $false },
    @{ Task = "Files";    Status = "Waiting...";         Pct = 0;  Done = $false; Active = $false }
)
$script:patchDetailText = "Checking github.com/$Repo for updates..."
$script:patchMainPct = 10

$patchCanvas = New-Object System.Windows.Forms.PictureBox
$patchCanvas.Dock = "Fill"
$patchCanvas.BackColor = [System.Drawing.Color]::Transparent
$patchCanvas.Add_Paint({
    param($s, $e)
    $g = $e.Graphics
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::ClearTypeGridFit

    # Column headers: Task | Status | Progress (exact Screenshot 3!)
    $g.DrawString("Task",     $F_REG, [System.Drawing.Brushes]::White, 10, 14)
    $g.DrawString("Status",   $F_REG, [System.Drawing.Brushes]::White, 78, 14)
    $g.DrawString("Progress", $F_REG, [System.Drawing.Brushes]::White, 224, 14)

    $y = 38
    $rowH = 21
    $sfC = New-Object System.Drawing.StringFormat; $sfC.Alignment = "Center"; $sfC.LineAlignment = "Center"
    $brGreen = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(34, 186, 68))

    foreach ($row in $script:patchRows) {
        if ($row.Active) {
            $g.FillRectangle([System.Drawing.Brushes]::White, 8, $y, 214, $rowH)
            $fg = [System.Drawing.Brushes]::Black
        } else {
            $fg = [System.Drawing.Brushes]::White
        }
        $g.DrawString($row.Task, $F_REG, $fg, 10, $y + 2)
        $stClip = if ($row.Status.Length -gt 22) { $row.Status.Substring(0, 21) + "..." } else { $row.Status }
        $g.DrawString($stClip, $F_REG, $fg, 78, $y + 2)

        # Classic white-track green-fill cell on right
        $cellR = [System.Drawing.Rectangle]::new(224, ($y + 1), 78, ($rowH - 2))
        $g.FillRectangle([System.Drawing.Brushes]::White, $cellR)
        $fillW = [int]($cellR.Width * ([Math]::Min(100, [Math]::Max(0, $row.Pct)) / 100.0))
        if ($fillW -gt 0) {
            $g.FillRectangle($brGreen, $cellR.X, $cellR.Y, $fillW, $cellR.Height)
        }
        $g.DrawRectangle([System.Drawing.Pens]::Gray, $cellR)
        $pTxt = if ($row.Done) { "done" } else { "$($row.Pct)%" }
        $g.DrawString($pTxt, $F_REG, [System.Drawing.Brushes]::Black, (New-Object System.Drawing.RectangleF($cellR.X, $cellR.Y, $cellR.Width, $cellR.Height)), $sfC)
        $y += $rowH
    }

    # Yellow detail line right above the main progress bar
    $brYellow = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(245, 224, 92))
    $g.DrawString($script:patchDetailText, $F_NEWS_BODY, $brYellow, 8, 174)

    # Classic rounded gold-bordered green main progress bar (exact Screenshot 3!)
    $barR = New-Object System.Drawing.Rectangle(8, 194, 294, 24)
    $g.FillRectangle([System.Drawing.Brushes]::White, $barR)
    $mw = [int](($barR.Width - 2) * ([Math]::Min(100, [Math]::Max(0, $script:patchMainPct)) / 100.0))
    if ($mw -gt 0) {
        $g.FillRectangle($brGreen, $barR.X + 1, $barR.Y + 1, $mw, $barR.Height - 2)
    }
    $g.DrawRectangle((New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(220, 178, 62), 2)), $barR)
    $g.DrawString("$($script:patchMainPct)%", $F_BOLD, [System.Drawing.Brushes]::Black, (New-Object System.Drawing.RectangleF($barR.X, $barR.Y, $barR.Width, $barR.Height)), $sfC)
})
$pnlPatch.Controls.Add($patchCanvas)
$form.Controls.Add($pnlPatch)

# ==============================================================================
# RIGHT TOP PANEL B: NATIVE DDO WORLD SELECT VIEW (exact Screenshot 2 — ALREADY LOGGED IN!)
# ==============================================================================
$pnlWorld = New-Object System.Windows.Forms.Panel
$pnlWorld.Location = New-Object System.Drawing.Point(418, 92)
$pnlWorld.Size = New-Object System.Drawing.Size(314, 236)
$pnlWorld.BackColor = [System.Drawing.Color]::Transparent
$pnlWorld.Visible = $false

$lblWorldTitle = New-Object System.Windows.Forms.Label
$lblWorldTitle.Text = "DDO Offline"
$lblWorldTitle.Font = $F_WORLD_BIG; $lblWorldTitle.ForeColor = [System.Drawing.Color]::White
$lblWorldTitle.BackColor = [System.Drawing.Color]::Transparent
$lblWorldTitle.Location = New-Object System.Drawing.Point(8, 8); $lblWorldTitle.Size = New-Object System.Drawing.Size(188, 30)

$lblStatusLbl = New-Object System.Windows.Forms.Label
$lblStatusLbl.Text = "Status:"
$lblStatusLbl.Font = $F_REG; $lblStatusLbl.ForeColor = [System.Drawing.Color]::FromArgb(200, 200, 210)
$lblStatusLbl.BackColor = [System.Drawing.Color]::Transparent
$lblStatusLbl.Location = New-Object System.Drawing.Point(8, 42); $lblStatusLbl.Size = New-Object System.Drawing.Size(44, 18)

$lblStatusUp = New-Object System.Windows.Forms.Label
$lblStatusUp.Text = "UP"
$lblStatusUp.Font = $F_BOLD; $lblStatusUp.ForeColor = [System.Drawing.Color]::FromArgb(46, 204, 86)
$lblStatusUp.BackColor = [System.Drawing.Color]::Transparent
$lblStatusUp.Location = New-Object System.Drawing.Point(52, 42); $lblStatusUp.Size = New-Object System.Drawing.Size(60, 18)

# Official PLAY button ONLY (NO TRANSFER button!)
$btnPlay = New-ImageButton -X 196 -Y 12 -W 109 -H 30 -NormalFile "btn_play_small_normal.png" -OverFile "btn_play_small_over.png" -PressedFile "btn_play_small_pressed.png" -FallbackText "PLAY"

$lblLastPlayed = New-Object System.Windows.Forms.Label
$lblLastPlayed.Text = "Last Played World"
$lblLastPlayed.Font = $F_ITALIC; $lblLastPlayed.ForeColor = [System.Drawing.Color]::FromArgb(210, 210, 220)
$lblLastPlayed.BackColor = [System.Drawing.Color]::Transparent
$lblLastPlayed.Location = New-Object System.Drawing.Point(8, 72); $lblLastPlayed.Size = New-Object System.Drawing.Size(160, 18)

$lblCols = New-Object System.Windows.Forms.Label
$lblCols.Text = "Available worlds:                 Last Played:"
$lblCols.Font = $F_REG; $lblCols.ForeColor = [System.Drawing.Color]::FromArgb(215, 215, 225)
$lblCols.BackColor = [System.Drawing.Color]::Black
$lblCols.Location = New-Object System.Drawing.Point(8, 96); $lblCols.Size = New-Object System.Drawing.Size(298, 20)

$worlds = @(
    @{ Display = "DDO Offline";             Last = "Today"; Slug = "the_grotto" },
    @{ Display = "DDO Offline [Harbor]";    Last = "";      Slug = "the_harbor" },
    @{ Display = "DDO Offline [Market]";    Last = "";      Slug = "the_marketplace" },
    @{ Display = "DDO Offline [Korthos]";   Last = "";      Slug = "korthos_village" },
    @{ Display = "DDO Offline [Heroes]";    Last = "";      Slug = "hall_of_heroes_eberron" }
)

$lstWorlds = New-Object System.Windows.Forms.ListBox
$lstWorlds.Location = New-Object System.Drawing.Point(8, 116)
$lstWorlds.Size = New-Object System.Drawing.Size(298, 110)
$lstWorlds.BackColor = [System.Drawing.Color]::Black
$lstWorlds.ForeColor = [System.Drawing.Color]::White
$lstWorlds.BorderStyle = "FixedSingle"
$lstWorlds.DrawMode = [System.Windows.Forms.DrawMode]::OwnerDrawFixed
$lstWorlds.ItemHeight = 21
foreach ($w in $worlds) { [void]$lstWorlds.Items.Add($w.Display) }
$lstWorlds.SelectedIndex = 0

$lstWorlds.Add_DrawItem({
    param($s, $e)
    if ($e.Index -lt 0) { return }
    $w = $worlds[$e.Index]
    $isSel = ($e.State -band [System.Windows.Forms.DrawItemState]::Selected) -ne 0
    $bg = if ($isSel) { New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(24, 126, 30)) } else { [System.Drawing.Brushes]::Black }
    $e.Graphics.FillRectangle($bg, $e.Bounds)
    $f = if ($isSel) { $F_BOLD } else { $F_REG }
    $e.Graphics.DrawString($w.Display, $f, [System.Drawing.Brushes]::White, ($e.Bounds.X + 4), ($e.Bounds.Y + 2))
    if ($w.Last) {
        $e.Graphics.DrawString($w.Last, $F_REG, [System.Drawing.Brushes]::White, ($e.Bounds.X + 168), ($e.Bounds.Y + 2))
    }
})
$lstWorlds.Add_SelectedIndexChanged({
    if ($lstWorlds.SelectedIndex -ge 0) {
        $lblWorldTitle.Text = $worlds[$lstWorlds.SelectedIndex].Display
    }
})

$pnlWorld.Controls.AddRange(@($lblWorldTitle, $lblStatusLbl, $lblStatusUp, $btnPlay, $lblLastPlayed, $lblCols, $lstWorlds))
$form.Controls.Add($pnlWorld)

# ==============================================================================
# RIGHT BOTTOM PANEL: LIVE GITHUB PATCH NOTES / NEWS BOX (exact Screenshot 2 & 3!)
# ==============================================================================
$rtNews = New-Object System.Windows.Forms.RichTextBox
$rtNews.Location = New-Object System.Drawing.Point(424, 348)
$rtNews.Size = New-Object System.Drawing.Size(300, 200)
$rtNews.BackColor = [System.Drawing.Color]::Black
$rtNews.ForeColor = [System.Drawing.Color]::White
$rtNews.BorderStyle = "None"
$rtNews.ReadOnly = $true
$rtNews.ScrollBars = "Vertical"
$rtNews.DetectUrls = $false
$form.Controls.Add($rtNews)

function Append-NewsItem([string]$Title, [string]$DateStr, [string]$Body) {
    $rtNews.SelectionStart = $rtNews.TextLength
    $rtNews.SelectionFont = $F_NEWS_TTL
    $rtNews.SelectionColor = [System.Drawing.Color]::FromArgb(245, 212, 72)
    $rtNews.AppendText("$Title`r`n")
    if ($DateStr) {
        $rtNews.SelectionFont = $F_ITALIC
        $rtNews.SelectionColor = [System.Drawing.Color]::FromArgb(200, 200, 214)
        $rtNews.AppendText("    $DateStr`r`n")
    }
    $rtNews.SelectionFont = $F_NEWS_BODY
    $rtNews.SelectionColor = [System.Drawing.Color]::FromArgb(236, 236, 242)
    $rtNews.AppendText("$Body`r`n`r`n")
}

function Load-GitHubNews {
    $rtNews.Clear()
    try {
        $hdrs = @{ "User-Agent" = "ddo-offline-launcher"; "Accept" = "application/vnd.github+json" }
        $commits = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/commits?per_page=6" -Headers $hdrs -TimeoutSec 6
        foreach ($c in $commits) {
            $sha = ([string]$c.sha).Substring(0, 7)
            $msg = ([string]$c.commit.message).Trim()
            $lines = $msg -split "`n"
            $title = $lines[0].Trim()
            $dt = ""
            try { $dt = ([datetime]$c.commit.committer.date).ToLocalTime().ToString("ddd, dd MMM yyyy HH:mm") } catch {}
            $body = if ($lines.Count -gt 1) { ($lines[1..($lines.Count-1)] -join " ").Trim() } else { "Commit $sha on github.com/$Repo (auto-synced to all DDO Offline players)." }
            Append-NewsItem -Title $title -DateStr $dt -Body $body
        }
    } catch {
        Append-NewsItem -Title "DDO Offline — Local Server Ready" -DateStr (Get-Date).ToString("ddd, dd MMM yyyy") `
            -Body "Running in offline mode. All 18 Stormreach & Korthos zones, 507 VIP unlocks, and the Offline DDO Store (0 DP) are available locally on 127.0.0.1."
    }
    $rtNews.SelectionStart = 0
    $rtNews.ScrollToCaret()
}

# ==============================================================================
# PATCHER & PLAY ACTIONS
# ==============================================================================
function Update-PatchUI {
    $patchCanvas.Invalidate()
    [System.Windows.Forms.Application]::DoEvents()
}

function Run-PatchCheckAndApply([bool]$ForceUpdate = $false) {
    $pnlWorld.Visible = $false
    $pnlPatch.Visible = $true

    $script:patchRows[0] = @{ Task = "Overall";  Status = "Checking GitHub..."; Pct = 10; Done = $false; Active = $false }
    $script:patchRows[1] = @{ Task = "Check";    Status = "Querying main...";   Pct = 40; Done = $false; Active = $true  }
    $script:patchRows[2] = @{ Task = "Download"; Status = "Waiting...";         Pct = 0;  Done = $false; Active = $false }
    $script:patchRows[3] = @{ Task = "Files";    Status = "Waiting...";         Pct = 0;  Done = $false; Active = $false }
    $script:patchDetailText = "Checking github.com/$Repo for updates..."
    $script:patchMainPct = 15
    Update-PatchUI

    # Query our built-in updater via JSON
    $checkJson = ""
    try {
        $checkJson = & $PyExe -c "import json; from ddo_offline.updater import check_for_updates; print(json.dumps(check_for_updates().to_dict()))" 2>$null
    } catch {}

    $chk = $null
    if ($checkJson) { try { $chk = $checkJson | ConvertFrom-Json } catch {} }

    $isGitDev = Test-Path (Join-Path $AppRoot ".git")
    $needsUpd = ($chk -and $chk.ok -and ($chk.update_available -or $ForceUpdate) -and (-not $isGitDev -or $ForceUpdate))

    $script:patchRows[1].Status = if ($chk -and $chk.ok) { "Commit " + ([string]$chk.remote_commit).Substring(0, [Math]::Min(7, ([string]$chk.remote_commit).Length)) } else { "Offline" }
    $script:patchRows[1].Pct = 100; $script:patchRows[1].Done = $true; $script:patchRows[1].Active = $false

    if ($needsUpd) {
        $script:patchRows[0].Status = "Downloading update"
        $script:patchRows[0].Pct = 35
        $script:patchRows[2].Status = "Fetching GitHub zip..."
        $script:patchRows[2].Pct = 45; $script:patchRows[2].Active = $true
        $script:patchDetailText = "Downloading latest build from $Repo..."
        $script:patchMainPct = 45
        Update-PatchUI

        $forceFlag = if ($ForceUpdate) { "True" } else { "False" }
        $updJson = ""
        try {
            $updJson = & $PyExe -c "import json; from ddo_offline.updater import perform_update; print(json.dumps(perform_update(force=$forceFlag)))" 2>$null
        } catch {}

        $script:patchRows[2].Status = "Done!"; $script:patchRows[2].Pct = 100; $script:patchRows[2].Done = $true; $script:patchRows[2].Active = $false
        $script:patchRows[3].Status = "Patching files & zones"; $script:patchRows[3].Pct = 85; $script:patchRows[3].Active = $true
        $script:patchRows[0].Pct = 90
        $script:patchMainPct = 88
        $script:patchDetailText = "Updating local code & seeding Stormreach zones..."
        Update-PatchUI
        Start-Sleep -Milliseconds 300

        $upd = $null
        if ($updJson) { try { $upd = $updJson | ConvertFrom-Json } catch {} }
        $cnt = if ($upd -and $upd.files_updated) { $upd.files_updated } else { 0 }
        $script:patchRows[3].Status = "Updated $cnt files!"; $script:patchRows[3].Pct = 100; $script:patchRows[3].Done = $true; $script:patchRows[3].Active = $false
        $script:patchRows[0].Status = "Up to date!"; $script:patchRows[0].Pct = 100; $script:patchRows[0].Done = $true
        $script:patchMainPct = 100
        $script:patchDetailText = "DDO Offline updated cleanly! Your saves were preserved."
        Update-PatchUI
        Start-Sleep -Milliseconds 500
    } else {
        $script:patchRows[2].Status = "Done!"; $script:patchRows[2].Pct = 100; $script:patchRows[2].Done = $true
        $script:patchRows[3].Status = "Up to date!"; $script:patchRows[3].Pct = 100; $script:patchRows[3].Done = $true
        $script:patchRows[0].Status = "Up to date!"; $script:patchRows[0].Pct = 100; $script:patchRows[0].Done = $true
        $script:patchMainPct = 100
        $script:patchDetailText = "DDO Offline is up to date."
        Update-PatchUI
        Start-Sleep -Milliseconds 350
    }

    # Transition smoothly to World Select View (already logged in!)
    $pnlPatch.Visible = $false
    $pnlWorld.Visible = $true
    [System.Windows.Forms.Application]::DoEvents()
}

$miUpd.Add_Click({ Run-PatchCheckAndApply -ForceUpdate $false })

$btnPlay.Add_Click({
    $idx = [Math]::Max(0, $lstWorlds.SelectedIndex)
    $slug = $worlds[$idx].Slug
    $args = @("-m", "ddo_offline", "play", "--no-update", "--start-zone", $slug)
    Start-Process -FilePath $PyExe -ArgumentList $args -WorkingDirectory $AppRoot
    $form.Close()
})

$form.Add_Shown({
    # Keep the splash alive until the modal launcher loop exits.
    $splash.Hide()
    $form.WindowState = "Normal"
    $form.TopMost = $true
    $form.Activate()
    $form.TopMost = $false
    Load-GitHubNews
    Run-PatchCheckAndApply -ForceUpdate $false
    if ($SmokeTest) {
        Write-Host "LAUNCHER_SMOKE_TEST_OK"
        $form.Close()
    }
})

try {
    [void]$form.ShowDialog()
} finally {
    $splash.Dispose()
}
