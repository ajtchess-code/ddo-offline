<#
.SYNOPSIS
    Compiles dist\DDO-Capture-Helper.exe directly from installer\CaptureHelperApp.cs using
    Windows' built-in .NET C# compiler (csc.exe) with an embedded requireAdministrator manifest
    so the app always launches elevated for Windows pktmon live packet capture.
#>
param(
    [string]$OutExe = ""
)
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DistDir  = Join-Path $RepoRoot "dist"
$SrcDir   = $PSScriptRoot
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

if (-not $OutExe) {
    $OutExe = Join-Path $DistDir "DDO-Capture-Helper.exe"
}
$CsPath  = Join-Path $SrcDir "CaptureHelperApp.cs"
$IcoPath = Join-Path $SrcDir "ddo_offline.ico"
$ManPath = Join-Path $DistDir "CaptureHelperApp.manifest"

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
  <assemblyIdentity version="1.0.0.0" processorArchitecture="*" name="DDOCaptureHelper" type="win32"/>
  <description>DDO Capture Helper - Missing Captures &amp; Auto-Uploader</description>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="requireAdministrator" uiAccess="false"/>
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
    "/reference:System.IO.Compression.dll",
    "/reference:System.IO.Compression.FileSystem.dll",
    "/reference:System.Web.Extensions.dll",
    "/reference:Microsoft.CSharp.dll"
)
if (Test-Path $IcoPath) {
    $cscArgs += "/win32icon:$IcoPath"
}
$cscArgs += $CsPath

Write-Host "Compiling native admin C# app $OutExe ..."
& $csc @cscArgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OutExe)) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}
Remove-Item $ManPath -Force -ErrorAction SilentlyContinue
$sz = (Get-Item $OutExe).Length
Write-Host "Built $OutExe ($sz bytes) successfully (manifest: requireAdministrator)!"
