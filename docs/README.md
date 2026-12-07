# Documentation index

Start with the [research master document](RESEARCH.md) for findings, evidence, reproduction, and priorities. Use the guides below for subsystem details and day-to-day development.

| Topic | Documents |
|---|---|
| Project and releases | [Project overview and developer setup](../README.md), [release process](RELEASES.md) |
| Research and verification | [Research master document](RESEARCH.md), [Research Workbench](research-workbench.md), [capture plan](CAPTURE_PLAN.md), [live capture findings](LIVE_CAPTURE_FINDINGS.md), [decoded reference session](LIVE_SESSION_DECODED.md) |
| Client and protocol | [Client analysis](CLIENT_ANALYSIS.md), [message catalog](PROTOCOL_MESSAGES.md), [RPC interfaces](RPC.md), [related architecture comparison](AC2_COMPARISON.md) |
| Game systems | [Systems status](SYSTEMS_STATUS.md), [game logic](GAMELOGIC.md), [events](EVENTS.md), [templates](TEMPLATES.md) |
| World and quests | [Areas](AREAS.md), [rooms](ROOMS.md), [terrain](TERRAIN.md), [Grotto audit](GROTTO_AUDIT.md), [decoded Grotto quest](GROTTO_DECODED.md) |

## Where files belong

| Location | Purpose |
|---|---|
| [`ddo_offline/`](../ddo_offline/) | Runtime Python code for the local server, launcher integration, data decoders, and dashboard |
| [`installer/`](../installer/) | Windows installer, launcher, and capture helper |
| [`tools/`](../tools/) | Developer and research commands, including [WLIB disassembly](../tools/wlib_dump.py), [Ghidra signature extraction](../tools/ghidra_natives.py), and [renderer tracing](../tools/trace_ddo_renderer.py) |
| [`tests/`](../tests/) | Regression tests named for the code or behavior they cover. Start with [archive decoding](../tests/test_dat_reader.py), [WLIB disassembly](../tests/test_wlib_disasm.py), [research workflows](../tests/test_research.py), or [combat and collision](../tests/test_weapons_stances_collision.py). |
| [`data/`](../data/) | Assets and fixtures used by the local server, including zone and quest definitions |
| [`docs/research/evidence/`](research/evidence/) | Small, reviewable evidence fixtures that support a research finding |
| `captures/` and `refs/` | Ignored local capture output and external reference material |

Run the Python tests from the repository root with `python -m unittest discover -s tests -v`. The [GitHub workflow](../.github/workflows/tests.yml) also runs the tests on Windows and Linux and checks the Windows installer and launcher build.
