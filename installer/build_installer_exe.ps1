<#
.SYNOPSIS
    Builds a single double-clickable dist\DDO-Offline-Setup.exe using Windows' built-in
    .NET C# compiler (csc.exe) — zero console window, zero UAC prompt, custom shield icon,
    and the full DDO-styled GUI setup wizard embedded inside!
#>
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DistDir  = Join-Path $RepoRoot "dist"
$SrcDir   = Join-Path $RepoRoot "installer"
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

$OutExe   = Join-Path $DistDir "DDO-Offline-Setup.exe"
$Ps1Path  = Join-Path $SrcDir "Install-DDO-Offline.ps1"
$IcoPath  = Join-Path $SrcDir "ddo_offline.ico"
$CsPath   = Join-Path $DistDir "SetupBootstrap.cs"
$ManPath  = Join-Path $DistDir "SetupBootstrap.manifest"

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
  <assemblyIdentity version="0.2.0.0" processorArchitecture="*" name="DDOOfflineSetup" type="win32"/>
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

$cs = @"
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;

internal static class SetupBootstrap
{
    [STAThread]
    private static int Main(string[] args)
    {
        string tempScript = Path.Combine(
            Path.GetTempPath(),
            "Install-DDO-Offline-" + Guid.NewGuid().ToString("N") + ".ps1"
        );
        try
        {
            var asm = Assembly.GetExecutingAssembly();
            using (Stream src = asm.GetManifestResourceStream("Install-DDO-Offline.ps1"))
            {
                if (src == null)
                {
                    throw new InvalidOperationException("Embedded installer script resource not found.");
                }
                using (FileStream dst = File.Create(tempScript))
                {
                    src.CopyTo(dst);
                }
            }

            string psExe = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.System),
                @"WindowsPowerShell\v1.0\powershell.exe"
            );
            string extraArgs = args.Length > 0 ? " " + string.Join(" ", args) : "";
            var psi = new ProcessStartInfo
            {
                FileName = psExe,
                Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"" + tempScript + "\"" + extraArgs,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            using (Process p = Process.Start(psi))
            {
                if (p != null)
                {
                    p.WaitForExit();
                    return p.ExitCode;
                }
            }
            return 0;
        }
        finally
        {
            try { if (File.Exists(tempScript)) File.Delete(tempScript); } catch { }
        }
    }
}
"@

Set-Content -Path $ManPath -Value $manifest -Encoding UTF8
Set-Content -Path $CsPath -Value $cs -Encoding UTF8

$cscArgs = @(
    "/nologo",
    "/target:winexe",
    "/optimize+",
    "/out:$OutExe",
    "/win32manifest:$ManPath",
    "/resource:$Ps1Path,Install-DDO-Offline.ps1"
)
if (Test-Path $IcoPath) {
    $cscArgs += "/win32icon:$IcoPath"
}
$cscArgs += $CsPath

Write-Host "Compiling $OutExe with .NET csc.exe..."
& $csc @cscArgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OutExe)) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}
Remove-Item $CsPath, $ManPath -Force -ErrorAction SilentlyContinue
$sz = (Get-Item $OutExe).Length
Write-Host "Built $OutExe ($sz bytes) successfully!"
