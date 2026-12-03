# Releases and code signing

## Building a release

Push a version tag (`git tag v0.3.0 && git push origin v0.3.0`), or run **Actions → Release → Run
workflow**. GitHub Actions compiles `DDO-Offline-Setup.exe` and `DDO-Offline-Launcher.exe` on Windows
with the same `installer/build_installer_exe.ps1` used locally. For tags, it publishes a GitHub release
with them attached.

Every push and PR also compiles both executables (the `Build installer + launcher` job in `tests.yml`),
so a C# error shows up before players see it.

## Turning on code signing (stops the Windows "unknown publisher" warning)

The release workflow signs automatically once SignPath is configured. Until then it publishes
unsigned builds and says so in the release notes.

1. Apply at **SignPath Foundation** (free for open-source projects): https://signpath.org.
   It requires a public repository (it is) and an **OSI-approved license**. The repository's license
   is currently not one GitHub recognizes (`NOASSERTION`), so choosing e.g. MIT or GPL-3.0 comes first.
   That is the owner's decision.
2. In SignPath, create the project (slug `ddo-offline`), a signing policy (`release-signing`) and an
   artifact configuration (`initial`) that signs the `.exe` files inside the GitHub artifact zip, and
   connect the GitHub repository as a trusted build system.
3. In GitHub, go to **Settings → Secrets and variables → Actions**:
   - secret `SIGNPATH_API_TOKEN`: a SignPath CI user's API token
   - variable `SIGNPATH_ORGANIZATION_ID`: your SignPath organization id
   - optional variables `SIGNPATH_PROJECT_SLUG`, `SIGNPATH_POLICY_SLUG`, `SIGNPATH_ARTIFACT_CONFIG_SLUG`
     if you chose different slugs

Paid alternative without the license requirement: Azure Artifact Signing (formerly Trusted Signing).

## Launcher updates

`Update-DDO-Offline` (and the launcher's update button) now rebuilds `DDO-Offline-Launcher.exe` when
`installer/LauncherApp.cs` changed (`ddo_offline/launcher_build.py`). Older launchers couldn't rebuild
themselves the first time.
