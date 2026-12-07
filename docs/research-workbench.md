# DDO Offline Research Workbench

See the [research master document](RESEARCH.md) for verified findings, archived evidence, and open questions. The [documentation index](README.md) lists the related guides and tools.

## Check what loads on zone entry

Record separately for The Harbor. Enter and stand still in the first recording. Enter and visit the docks, vendors, and portals in the second. Mark the moment of entry in each run.

```powershell
python -m ddo_offline research coverage ENTRY_SESSION --zone the_harbor --start 12.4 --entry-seconds 10 --output harbor-entry.json
python -m ddo_offline research compare-zone ENTRY_SESSION WALKTHROUGH_SESSION --zone the_harbor --entry-start 12.4 --walkthrough-start 8.1 --output harbor-coverage.json
```

Use your own marker times. Zone name hints may arrive after the first packets. An explicit start includes the entry burst. The comparison matches template IDs and compares counts within each capture. Count changes can reflect moving spawns, different loading ranges, or missing packets.

The coverage report includes the first observed position when available. Supply a manually curated CSV via `--reference` to check external observations. The fields are `name,source,did,kind`. Name and source are required. Prefer a game data ID when the names differ. An unmatched entry identifies what to check on another pass.

## Compare quest behavior

Use the same scenario, difficulty, and marker in both runs. Existing decoded sessions still work. Marker alignment uses the current capture manifest.

```powershell
python -m ddo_offline research compare REFERENCE_SESSION LOCAL_SESSION --marker "start test" --output comparison.json
python -m ddo_offline research draft REFERENCE_SESSION --zone the_grotto --output grotto-draft.json
```

Open **Research** in the dashboard and select a generated JSON file. Reports compare event types and show differing blocks, loss estimates, and client log highlights. Use the source evidence to determine which quest condition changed. An empty comparison can also mean neither session contained comparable events.

A draft lists observations and notes. Add a condition and outcome, an evidence reference, and a confidence level. Download it for the person updating the runtime quest definition.

## Verify a quest without starting the client

```powershell
python -m ddo_offline research validate-quest data/quests/the_grotto.json.gz
python -m ddo_offline research test-quest QUEST_DEFINITION SCENARIO_JSON --output scenario-report.json
python -m ddo_offline research content-version data --output world-content.json
```

A scenario specifies actions, optional timestamps, and expected changes. Replace the sample IDs with IDs from the actual quest.

```json
{
  "actions": [
    {"at": 0, "action": "use", "id": "lever-id", "expect": {"completed": ["lever"]}},
    {"at": 3, "action": "poll", "expect": {"xp": 0}}
  ]
}
```

The runner accepts `use`, `kill`, `position` with an `xyz` array, `dialogue`, and `poll`. Expectations can check completed beat IDs, XP, and the number of updates. The command exits with a failure status when an expectation fails.

A beat can declare `requires` and `blocked_by` lists of beat IDs. They consider steps that actually fired. Existing unordered steps can still use `after`. A kill beat can specify `min_kills` to require a minimum number of distinct matching targets. The default requires every listed target.

Add `--minimize smaller-scenario.json` to a failing test to find a shorter action sequence that reproduces the same failed expectation. Use `research checkpoint SOURCE_DB NEW_DB` to make a consistent local save copy for a disposable profile. This copies persisted SQLite data. In-memory instance state remains outside the snapshot.

Use `research plan-tests CONDITIONS_JSON` when several conditions interact. The input can be shaped like
`{"dimensions":{"difficulty":["normal","elite"],"party":["solo","duo"],"reentry":["fresh","repeat"]}}`.
An optional `exclude` array lists partial combinations that should never run. The output covers every pair of values that can occur in a valid case.

## Reference tools

- [DDO Nexus](https://ddonexus.com/) and [Mapster](https://beta.dungeonhelper.com/plugins/mapster/) help plan routes and check which objects each recording saw. Community observations can be incomplete.
- [DDO DAT Reader API](https://github.com/morrikan/ddo-dat-api) cross-checks properties and IDs against an independent reader. [Dungeon Helper game data](https://dungeonhelper.com/ai/) covers quest XP, favor, recipes, and items.
- [DDOBuilderV2](https://github.com/Maetrim/DDOBuilderV2), [Fred and Trove](https://dungeonhelper.com/), [DDO Gear Planner](https://github.com/illusionistpm/ddo-gear-planner), and [DDO Lite Tools](https://github.com/ChristopherGLewis/ddo-lite-tools) supply reference builds, equipment and crafting checks.
- [DDO Quest Tracker](https://github.com/Kiytan/DDOQT-DHPlugin) exports completion history. [DDO Puzzles](https://grimorde.com/ddo-puzzles/) documents quest-specific puzzles. [DDO Audit](https://www.ddoaudit.com/about) supplies activity context. [dclog](https://github.com/n0la/dclog) is a historical reference for classifying combat events.

## Share a capture

Current exports include a schema version, decoder fingerprint, available local client fingerprints, packet statistics, markers, and SHA-256 checks for exported artifacts. Client fingerprints describe the local installation used to decode the recording. An older capture may have been recorded with a different version.

Review the preview, including free-text notes and log files, before sharing. Use `--no-upload` to save locally or explicitly publish a reviewed directory later with `capture --upload SESSION`. Research reports and unrelated files in the same directory stay local.
