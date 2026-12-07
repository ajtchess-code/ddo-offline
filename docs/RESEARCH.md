# DDO client research

Start here for the findings from the Antigravity REA/Ghidra passes, the saved Ghidra project, and the Frida startup trace. The [documentation index](README.md) links to the repo's detailed system notes. The [Research Workbench](research-workbench.md) covers capture comparison, quest validation, and headless scenarios.

## Reference build and evidence

The December 7, 2026 sessions analyzed the Windows x64 `dndclient64.exe` identified below. GhidraMCP reported this fingerprint for its loaded program, and ReversePort independently reported the same SHA-256 for the installed executable. Use the hash to validate the build before reusing addresses or comparing results from a later patch.

| Identifier | Observed value |
|---|---|
| Client build from the saved log | `8200.0054.6064.4007.RELEASE` |
| SHA-256 | `91d41f03cea1fbac801c646180e9d32081128ebcc71445a02b6aaa666f07c5c4` |
| Installed PE size | 28,044,368 bytes |
| Ghidra image base | `0x140000000` |
| Saved Ghidra program | `ddo_client64.gpr` → `/dndclient64.exe` |
| Loaded program analysis | 69,607 internal functions and 921 external functions |

The Antigravity reports describe offline static analysis with REA, Ghidra 12.2, ReVa, LLVM, and read-only Python inspectors. The later Frida session adds runtime evidence for renderer startup. Use **observed** for results recorded directly in a trace, disk check, or disassembly. Use **inferred** for interpretations of that evidence. Keep hypotheses open until there is an observation that distinguishes them.

## Findings by subsystem

| Area | What was observed | Repo connection and limits |
|---|---|---|
| Launcher and patching | `DNDLauncher.exe` reads `ddo.launcherconfig`, queries the GLS data-center service, coordinates the patching DLLs, and launches the client with a constructed argument list. `clientlauncher.exe` is the crash/debug wrapper. Starting the client directly without its normal arguments produced Game Error 205 before renderer initialization. | [Client analysis](CLIENT_ANALYSIS.md) documents startup options. Normal launch is required to reproduce the runtime trace. |
| Install integrity | The static pass decoded the local `patchcache.bin` record layout and matched all **244** paths, sizes, and MD5 values against that installation. The 20-byte trailer includes the word `0x436f7265`. | A read-only preflight can reuse this layout. The trailer fields' semantics remain open. |
| Data archives | The independent inspector walked the B-tree directory and block chains for four archives and decoded sample zlib-compressed DXT textures and UTF-16LE strings. The four reported entry counts were 137,032 (English), 121,512 (general), 240,618 (surface), and 19,362 (high resolution). The sample archives contain 518,524 indexed entries in total. | The repo already has its own [archive reader](../ddo_offline/dat_reader.py) and [tests](../tests/test_dat_reader.py). Use the independent results to check a concrete decoder discrepancy. |
| GraphicsCore | Ghidra mapped the version-12 exchange, singleton factory, and custom reference-counted device interface. The later vtable pass classified 67 primary and 35 tertiary D3D11 slots. Frida confirmed a successful exchange and device creation in both D3D10 and D3D11 during one normal startup. | See [runtime evidence below](#renderer-startup-runtime-evidence). Device layout details are static findings. |
| Browser, UI, and audio | The analysis traced CEF API-hash checking in the client and helper, browser-helper startup, the XML skin loader, and Vorbis streaming through OpenAL. | [Client analysis](CLIENT_ANALYSIS.md) inventories middleware. The [README](../README.md) describes the repo's local CEF store flow. |
| Navigation and patch comparison | RTTI and registrars identified Kaim and Havok navigation components. ReVa compared backup and installed D3D11 builds and found changes alongside the compiler dependency update. | [Terrain and collision](TERRAIN.md) documents the repo implementation. Static comparison coverage is limited by stripped symbols and applies to the compared builds. |
| WLIB and client UI | The later Ghidra pass logged **3,208 extracted native registrations** and **2,632 distinct handler addresses** selected for decompilation. A separate export contains the native ID-to-address map. These counts refer to registrations and handler addresses. | The repo catalogs [520 client requests and 915 candidate server-to-client methods](RPC.md). The registration export still needs a signature import and validation pass. |
| Map metadata and wire-log callbacks | Antigravity saved map-word samples and wire-log loader/call-site traces, plus a list of 35 unresolved structure addresses. | [Client analysis](CLIENT_ANALYSIS.md) describes the four map words and the optional wire-log DLL hooks. The meanings of the four words and final callback prototypes remain unverified. |

Ghidra cold analysis of the large client initially ran out of heap in the format-string analyzer. The successful headless pass used an 8 GiB heap and disabled **Variadic Function Signature Override** and **Decompiler Parameter ID**. Prefer reopening the existing project and matching the executable hash before repeating a full import.

## Renderer startup runtime evidence

The [normalized capture](research/evidence/renderer-startup.json) preserves the order of all six renderer events. Frida 17.31.0 attached before the launcher resumed the child. A separate Frida attachment at character selection also observed the installed x64 `D3D11GraphicsCore.dll`, `d3d11.dll`, `dxgi.dll`, and `D3DCOMPILER_47.dll` among the loaded modules.

| Order | Renderer | Exchange version | Exchange accepted | Factory returned | Creation result | Device returned |
|---|---|---:|---|---|---|---|
| 1 | `D3D10GraphicsCore.dll` | 12 | Yes | Yes | `0x00000000` (`S_OK`) | Yes |
| 2 | `D3D11GraphicsCore.dll` | 12 | Yes | Yes | `0x00000000` (`S_OK`) | Yes |

The recovered call chain is `GraphicsCoreDLLInterface_ExchangeData` → factory slot 0 → `CreateDevice`. The trace confirms the reported arguments and outputs for these two calls. It leaves the reason for creating both devices and the identity of the device that presents frames open. A replacement or headless renderer has yet to be validated against this startup path.

To reproduce in an authorized test session, leave `DNDLauncher.exe` at **Play** and use the same Windows account and elevation level for the launcher and PowerShell. The optional [renderer tracer](../tools/trace_ddo_renderer.py) uses a host-side queue to attach to the gated child before resuming it. Frida is a dependency of this research tool only. The recorder logs renderer startup events and child process IDs.

```powershell
py -m pip install frida==17.31.0
New-Item -ItemType Directory -Path captures -Force | Out-Null
$launcher = Get-Process DNDLauncher | Select-Object -First 1
py -u tools/trace_ddo_renderer.py $launcher.Id |
    Tee-Object -FilePath captures/renderer-startup.jsonl
```

Wait for `Click Play now`, click **Play**, and press **Ctrl+C** at character selection. Check for `hooks_installed` before `resuming_client`, then compare the exchange and device events with the reference fixture. Keep full-session traces under the ignored `captures/` directory.

## Antigravity artifact catalog

These names identify the original local research files. The Antigravity session holds the three reports at its root and the listed exports in its `scratch/` folder. The derived exports and Ghidra project are retained with the local research.

| Research pass | Local reports and evidence |
|---|---|
| Initial inventory, launcher, patching and native binary overview | `ddo_analysis_report.md`, `mcp_evidence_bundle.json`, `launcher_patchers_ghidra.json`, `launcher_patchers_evidence.json` |
| Archive format, graphics, backup diff, and x64 analysis | `ddo_deep_dive_report.md`, `graphics_cores_evidence.json`, `dat_format_evidence.json`, `patch_diff_evidence.json`, `client64_lite_evidence.json`, `pe_raw_diff.json` |
| Vtable classification, archive walker, config and subsystem evidence | `ddo_wave2_analysis_report.md`, `ddo_graphicscore_abi.h`, `dat_inspector.py`, `dat_inspector_summary.json`, `client64_subsystems_evidence.json`, `configs_and_trailer.json` |
| Follow-up for the offline repo | `pass_t1_t5.json`, `pass_t1_callsites.json`, `wlib_natives_decomp.json`, `wlib_native_map_raw.json`, `target3_todo_list.json`, and `ddo_offline_data/client_map1_words.json` |
| Runtime verification | Local `renderer-startup.jsonl` and the repo's [normalized renderer fixture](research/evidence/renderer-startup.json) |

For new findings, record the client fingerprint, tool and input, the directly observed result, and any inference or remaining question. Publish a small normalized or synthetic fixture where it makes the finding reproducible. Keep game binaries, archive extracts, raw decompilation, private captures, and local project databases with the local research.

## Next work in the repo

1. **Make the WLIB export usable.** Extend [`ghidra_natives.py`](../tools/ghidra_natives.py) to read the Antigravity registration/decompilation export alongside its current named C export. Produce the existing signature format consumed by [`wlib_dump.py --natives`](../tools/wlib_dump.py). Verify zero-, one-, and two-cell returns on a small sample and surface unknowns and conflicts explicitly. Add synthetic fixtures to [the WLIB tests](../tests/test_wlib_disasm.py).
2. **Complete shared-bank item rendering.** The [bank handler](../ddo_offline/bank_rpc.py) opens the native window and persists deposits. Its item-query path currently emits a refresh acknowledgment, and [system status](SYSTEMS_STATUS.md) lists shared-tab rendering as unfinished. Trace one receive handler and verify an offline deposit, reopen, relog, and withdrawal with one item. Reuse the existing persistence and packet-building code.
3. **Keep the renderer trace for client startup regressions.** Repeat it when a new client build changes renderer behavior or when a client-driven test needs graphics automation. The Workbench's existing headless quest scenarios already cover server-side quest logic.
4. **Revisit map words and wire-log callbacks when a concrete test calls for them.** Use the saved map samples and call-site traces as starting points. Final callback signatures and map-word semantics still need evidence.
