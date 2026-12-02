<#
.SYNOPSIS
    Dungeons & Dragons Online — Offline Edition Native Launcher & Auto-Updater.
    Styled after DDO's native DndLauncher.exe: checks GitHub for updates, lets you
    pick a starting zone, starts the local 127.0.0.1 server, and launches DDO!
#>
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$AppRoot = Split-Path -Parent $PSScriptRoot
Set-Location $AppRoot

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
        if ($f) { return $f.Source }
    }
    return "python"
}

$PyExe = Resolve-PythonExe

# Palette matching DDO's native DndLauncher
$C_BG      = [System.Drawing.Color]::FromArgb(12, 12, 18)
$C_PANEL   = [System.Drawing.Color]::FromArgb(20, 20, 30)
$C_GOLD    = [System.Drawing.Color]::FromArgb(217, 164, 65)
$C_GDIM    = [System.Drawing.Color]::FromArgb(138, 104, 42)
$C_CRIM    = [System.Drawing.Color]::FromArgb(156, 22, 22)
$C_CRIM_HI = [System.Drawing.Color]::FromArgb(204, 32, 32)
$C_TEXT    = [System.Drawing.Color]::FromArgb(236, 234, 244)
$C_MUTED   = [System.Drawing.Color]::FromArgb(168, 162, 184)

$F_TITLE = New-Object System.Drawing.Font("Georgia", 15, [System.Drawing.FontStyle]::Bold)
$F_BOLD  = New-Object System.Drawing.Font("Segoe UI", 9.5, [System.Drawing.FontStyle]::Bold)
$F_BODY  = New-Object System.Drawing.Font("Segoe UI", 9, [System.Drawing.FontStyle]::Regular)

$form = New-Object System.Windows.Forms.Form
$form.Text = "Dungeons & Dragons Online - Offline Launcher"
$form.Size = New-Object System.Drawing.Size(600, 340)
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = "FixedDialog"
$form.MaximizeBox = $false
$form.BackColor = $C_BG
$form.ForeColor = $C_TEXT

# Banner
$hdr = New-Object System.Windows.Forms.Panel
$hdr.Location = New-Object System.Drawing.Point(0, 0)
$hdr.Size = New-Object System.Drawing.Size(600, 74)
$hdr.Add_Paint({
    param($s, $e)
    $g = $e.Graphics
    $r = New-Object System.Drawing.Rectangle(0, 0, $s.Width, $s.Height)
    $br = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $r, [System.Drawing.Color]::FromArgb(44, 12, 16), [System.Drawing.Color]::FromArgb(14, 14, 22), 0
    )
    $g.FillRectangle($br, $r)
    $g.DrawLine((New-Object System.Drawing.Pen($C_GOLD, 2)), 0, $s.Height - 2, $s.Width, $s.Height - 2)
    $g.DrawString("DUNGEONS & DRAGONS ONLINE", $F_TITLE, (New-Object System.Drawing.SolidBrush($C_GOLD)), 22, 14)
    $g.DrawString("Offline Edition Launcher  |  127.0.0.1 Local World Server", $F_BODY, (New-Object System.Drawing.SolidBrush($C_MUTED)), 24, 44)
})
$form.Controls.Add($hdr)

$lblStatus = New-Object System.Windows.Forms.Label
$lblStatus.Text = "Checking GitHub for updates..."
$lblStatus.Font = $F_BOLD; $lblStatus.ForeColor = $C_GOLD
$lblStatus.Location = New-Object System.Drawing.Point(24, 92); $lblStatus.Size = New-Object System.Drawing.Size(540, 24)

$lblZone = New-Object System.Windows.Forms.Label
$lblZone.Text = "Starting Zone:"
$lblZone.Font = $F_BOLD; $lblZone.ForeColor = $C_TEXT
$lblZone.Location = New-Object System.Drawing.Point(24, 134); $lblZone.Size = New-Object System.Drawing.Size(110, 24)

$cmbZone = New-Object System.Windows.Forms.ComboBox
$cmbZone.DropDownStyle = "DropDownList"
$cmbZone.BackColor = $C_PANEL; $cmbZone.ForeColor = $C_TEXT; $cmbZone.Font = $F_BODY
$cmbZone.Location = New-Object System.Drawing.Point(140, 131); $cmbZone.Size = New-Object System.Drawing.Size(260, 26)
$zones = @(
    @{ Name = "The Grotto (Starter Quest)"; Slug = "the_grotto" },
    @{ Name = "Korthos Village"; Slug = "korthos_village" },
    @{ Name = "The Harbor (Stormreach)"; Slug = "the_harbor" },
    @{ Name = "The Marketplace"; Slug = "the_marketplace" },
    @{ Name = "Hall of Heroes (Eberron)"; Slug = "hall_of_heroes_eberron" },
    @{ Name = "House Jorasco Enclave"; Slug = "house_jorasco_enclave" },
    @{ Name = "House Cannith Enclave"; Slug = "house_cannith_enclave" },
    @{ Name = "House Kundarak Enclave"; Slug = "house_kundarak_enclave" },
    @{ Name = "Shipwreck Shore"; Slug = "shipwreck_shore" }
)
foreach ($z in $zones) { [void]$cmbZone.Items.Add($z.Name) }
$cmbZone.SelectedIndex = 0

$chkAutoUpd = New-Object System.Windows.Forms.CheckBox
$chkAutoUpd.Text = "Automatically install updates from GitHub before launching"
$chkAutoUpd.Checked = $true; $chkAutoUpd.Font = $F_BODY; $chkAutoUpd.ForeColor = $C_MUTED
$chkAutoUpd.Location = New-Object System.Drawing.Point(24, 174); $chkAutoUpd.Size = New-Object System.Drawing.Size(440, 24)

$btnDash = New-Object System.Windows.Forms.Button
$btnDash.Text = "Web Dashboard"; $btnDash.Location = New-Object System.Drawing.Point(24, 232); $btnDash.Size = New-Object System.Drawing.Size(134, 38)
$btnDash.FlatStyle = "Flat"; $btnDash.BackColor = $C_PANEL; $btnDash.ForeColor = $C_TEXT; $btnDash.Font = $F_BOLD
$btnDash.FlatAppearance.BorderColor = $C_GDIM
$btnDash.Add_Click({ Start-Process "http://127.0.0.1:8080/ui" })

$btnUpd = New-Object System.Windows.Forms.Button
$btnUpd.Text = "Check Updates"; $btnUpd.Location = New-Object System.Drawing.Point(170, 232); $btnUpd.Size = New-Object System.Drawing.Size(134, 38)
$btnUpd.FlatStyle = "Flat"; $btnUpd.BackColor = $C_PANEL; $btnUpd.ForeColor = $C_TEXT; $btnUpd.Font = $F_BOLD
$btnUpd.FlatAppearance.BorderColor = $C_GDIM

$btnPlay = New-Object System.Windows.Forms.Button
$btnPlay.Text = "PLAY"; $btnPlay.Location = New-Object System.Drawing.Point(416, 228); $btnPlay.Size = New-Object System.Drawing.Size(152, 44)
$btnPlay.FlatStyle = "Flat"; $btnPlay.BackColor = $C_CRIM; $btnPlay.ForeColor = [System.Drawing.Color]::White
$btnPlay.Font = New-Object System.Drawing.Font("Georgia", 13, [System.Drawing.FontStyle]::Bold)
$btnPlay.FlatAppearance.BorderColor = $C_GOLD; $btnPlay.FlatAppearance.MouseOverBackColor = $C_CRIM_HI

$form.Controls.AddRange(@($lblStatus, $lblZone, $cmbZone, $chkAutoUpd, $btnDash, $btnUpd, $btnPlay))

$runCheck = {
    $lblStatus.Text = "Checking GitHub for updates..."
    [System.Windows.Forms.Application]::DoEvents()
    try {
        $out = & $PyExe -m ddo_offline update --check 2>&1 | Out-String
        if ($out -match "UPDATE AVAILABLE") {
            $lblStatus.Text = "New update available on GitHub! Click PLAY or Check Updates to install."
            $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(92, 214, 133)
        } elseif ($out -match "Up to date") {
            $lblStatus.Text = "DDO Offline is up to date. Ready to play!"
            $lblStatus.ForeColor = $C_GOLD
        } else {
            $lblStatus.Text = "Ready to play (offline mode)."
            $lblStatus.ForeColor = $C_MUTED
        }
    } catch {
        $lblStatus.Text = "Ready to play (offline mode)."
        $lblStatus.ForeColor = $C_MUTED
    }
}

$btnUpd.Add_Click({
    $lblStatus.Text = "Downloading & installing latest update from GitHub..."
    [System.Windows.Forms.Application]::DoEvents()
    $out = & $PyExe -m ddo_offline update 2>&1 | Out-String
    $lblStatus.Text = ($out.Trim().Split("`n") | Select-Object -Last 1)
})

$btnPlay.Add_Click({
    $slug = $zones[$cmbZone.SelectedIndex].Slug
    $args = @("-m", "ddo_offline", "play", "--start-zone", $slug)
    if (-not $chkAutoUpd.Checked) { $args += "--no-update" }
    Start-Process -FilePath $PyExe -ArgumentList $args -WorkingDirectory $AppRoot
    $form.Close()
})

$form.Add_Shown($runCheck)
[void]$form.ShowDialog()
