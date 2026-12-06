<#
.SYNOPSIS
    Compiles dist\DDO-Offline-Setup.exe directly from installer\SetupApp.cs using Windows'
    built-in .NET C# compiler (csc.exe). Pure native WinForms binary — zero PowerShell
    dropping, zero temp script execution, zero UAC prompt, custom crimson-and-gold shield icon.
#>
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DistDir  = Join-Path $RepoRoot "dist"
$SrcDir   = Join-Path $RepoRoot "installer"
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

$OutExe   = Join-Path $DistDir "DDO-Offline-Setup.exe"
$CsPath   = Join-Path $SrcDir  "SetupApp.cs"
$IcoPath  = Join-Path $SrcDir  "ddo_offline.ico"
$ManPath  = Join-Path $DistDir "SetupApp.manifest"

$csc = Join-Path $env:SystemRoot "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) {
    $csc = Join-Path $env:SystemRoot "Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
if (-not (Test-Path $csc)) {
    throw "Could not find Windows .NET Framework csc.exe."
}

$manifest = @"
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity version="0.3.0.0" processorArchitecture="*" name="DDOOfflineSetup" type="win32"/>
  <description>Dungeons &amp; Dragons Online - Offline Edition Setup</description>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
</assembly>
"@
Set-Content -Path $ManPath -Value $manifest -Encoding UTF8

$cscArgs = @(
    "/nologo",
    "/target:winexe",
    "/optimize+",
    "/out:$OutExe",
    "/win32manifest:$ManPath",
    "/reference:System.Windows.Forms.dll",
    "/reference:System.Drawing.dll",
    "/reference:System.IO.Compression.FileSystem.dll",
    "/reference:Microsoft.CSharp.dll"
)
if (Test-Path $IcoPath) {
    $cscArgs += "/win32icon:$IcoPath"
}
$cscArgs += $CsPath

Write-Host "Compiling pure native C# installer $OutExe ..."
& $csc @cscArgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OutExe)) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}
Remove-Item $ManPath -Force -ErrorAction SilentlyContinue
$sz = (Get-Item $OutExe).Length
Write-Host "Built $OutExe ($sz bytes) successfully!"

# Also compile DDO-Offline-Launcher.exe for verification / standalone use
$LauncherCs  = Join-Path $SrcDir "LauncherApp.cs"
$LauncherExe = Join-Path $DistDir "DDO-Offline-Launcher.exe"
if (Test-Path $LauncherCs) {
    $lArgs = @(
        "/nologo",
        "/target:winexe",
        "/optimize+",
        "/out:$LauncherExe",
        "/reference:System.Windows.Forms.dll",
        "/reference:System.Drawing.dll"
    )
    if (Test-Path $IcoPath) { $lArgs += "/win32icon:$IcoPath" }
    $lArgs += $LauncherCs
    Write-Host "Compiling pure native C# launcher $LauncherExe ..."
    & $csc @lArgs
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $LauncherExe)) {
        throw "csc.exe failed building LauncherApp.cs with exit code $LASTEXITCODE"
    }
    Write-Host "Built $LauncherExe ($((Get-Item $LauncherExe).Length) bytes) successfully!"
}
