"""Validate quest definitions and exercise the existing quest runner without a client."""

from __future__ import annotations

from contextlib import closing
import gzip
import itertools
import json
import math
import sqlite3
from pathlib import Path

from .quest_script import QuestScriptRunner


def load_document(path: Path) -> dict:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected a JSON object.")
    return data


def validate_quest(script: dict) -> list[str]:
    beats = script.get("beats")
    if not isinstance(beats, list) or not beats:
        return ["A runtime quest definition needs a nonempty beats list."]
    if any(not isinstance(beat, dict) or not isinstance(beat.get("id"), str) or not beat["id"] for beat in beats):
        return ["Every beat needs a string ID."]
    ids = [beat["id"] for beat in beats]
    errors = []
    if len(ids) != len(set(ids)):
        errors.append("Beat IDs must be unique.")
    known = set(ids)
    supported = {"area", "conversation", "kills", "use", "request"}
    dependencies = {}
    for beat in beats:
        name = beat["id"]
        if beat.get("kind") not in supported:
            errors.append(f"{name}: unknown trigger {beat.get('kind')!r}.")
        dependencies[name] = set()
        for field in ("requires", "blocked_by", "after"):
            values = [beat["after"]] if field == "after" and beat.get("after") else beat.get(field, []) or []
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                errors.append(f"{name}: {field} must reference beat IDs.")
                continue
            for value in values:
                if value not in known or value == name:
                    errors.append(f"{name}: invalid {field} reference {value!r}.")
                elif field != "blocked_by":
                    dependencies[name].add(value)
        if "min_kills" in beat:
            minimum = beat["min_kills"]
            if beat.get("kind") != "kills" or type(minimum) is not int or not 1 <= minimum <= len(set(beat.get("iids", []))):
                errors.append(f"{name}: min_kills must be between 1 and the number of distinct targets.")
    resolved: set[str] = set()
    while dependencies:
        ready = {name for name, required in dependencies.items() if required <= resolved}
        if not ready:
            errors.append("Cyclic beat dependencies: " + ", ".join(sorted(dependencies)))
            break
        resolved.update(ready)
        for name in ready:
            del dependencies[name]
    return errors


def run_scenario(script: dict, scenario: dict) -> dict:
    errors = validate_quest(script)
    if errors:
        raise ValueError("; ".join(errors))
    actions = scenario.get("actions")
    if not isinstance(actions, list) or not actions:
        raise ValueError("Scenario needs a nonempty actions array.")
    runner = QuestScriptRunner(script)
    steps = []
    last = 0.0
    for item in actions:
        if not isinstance(item, dict):
            raise ValueError("Every action must be an object.")
        timestamp = float(item.get("at", last))
        if not math.isfinite(timestamp) or timestamp < last:
            raise ValueError("Action timestamps must be finite and nondecreasing.")
        action = item.get("action")
        if action == "use":
            event = runner.on_use(str(item["id"]), timestamp)
        elif action == "kill":
            event = runner.on_kill(str(item["id"]), timestamp)
        elif action == "position":
            x, y, z = map(float, item["xyz"])
            if not all(math.isfinite(value) for value in (x, y, z)):
                raise ValueError("Position must have three finite coordinates.")
            event = runner.on_position(x, y, z, timestamp)
        elif action == "dialogue":
            event = runner.on_dialogue_click(timestamp)
        elif action == "poll":
            event = runner.poll(timestamp)
        else:
            raise ValueError(f"Unknown scenario action {action!r}.")
        actual = {"completed": event.completed, "xp": event.xp, "updates": len(event.entries)}
        expected = item.get("expect", {})
        if not isinstance(expected, dict) or not set(expected).issubset(actual):
            raise ValueError("Action expectations may contain completed, xp and updates.")
        differences = {key: {"expected": value, "actual": actual[key]} for key, value in expected.items() if actual[key] != value}
        steps.append({"time": timestamp, "action": action, **actual, "differences": differences})
        last = timestamp
    failures = [index + 1 for index, step in enumerate(steps) if step["differences"]]
    return {"schema_version": 1, "kind": "quest_scenario", "passed": not failures,
            "first_failed_step": failures[0] if failures else None, "steps": steps}


def minimize_scenario(script: dict, scenario: dict) -> dict:
    """Find a shorter sequence that fails the same authored expectation."""
    original = run_scenario(script, scenario)
    failing = original["first_failed_step"]
    if failing is None:
        raise ValueError("The scenario passes. Add an expectation that reproduces the failure.")
    index = failing - 1
    wanted = original["steps"][index]["differences"]
    normalized = [{**action, "at": step["time"]} for action, step in zip(scenario["actions"], original["steps"])]
    prefix, final = normalized[:index], normalized[index]
    granularity = 2
    while prefix:
        size = math.ceil(len(prefix) / granularity)
        for start in range(0, len(prefix), size):
            trial = prefix[:start] + prefix[start + size:]
            outcome = run_scenario(script, {"actions": [*trial, final]})
            if outcome["first_failed_step"] == len(trial) + 1 and outcome["steps"][-1]["differences"] == wanted:
                prefix = trial
                granularity = max(2, granularity - 1)
                break
        else:
            if granularity >= len(prefix):
                break
            granularity = min(len(prefix), granularity * 2)
    return {**scenario, "actions": [*prefix, final]}


def save_checkpoint(source: Path, target: Path) -> dict:
    """Make a consistent SQLite snapshot available for a disposable test profile."""
    if not source.is_file():
        raise ValueError("The source SQLite database does not exist.")
    with target.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(target)) as copy:
                original.backup(copy)
                if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("SQLite could not validate the snapshot.")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return {"kind": "save_checkpoint", "path": str(target), "bytes": target.stat().st_size}


def pairwise_plan(spec: dict) -> dict:
    dimensions = spec.get("dimensions")
    if not isinstance(dimensions, dict) or not 2 <= len(dimensions) <= 12:
        raise ValueError("Provide between two and twelve dimensions with arrays of distinct string values.")
    names = list(dimensions)
    values = list(dimensions.values())
    if any(not isinstance(options, list) or not options or
           any(not isinstance(value, str) for value in options) or len(options) != len(set(options))
           for options in values):
        raise ValueError("Each dimension needs distinct string values.")
    if math.prod(map(len, values)) > 10_000:
        raise ValueError("This plan supports at most 10,000 possible combinations.")
    excluded = spec.get("exclude", [])
    if not isinstance(excluded, list) or any(
        not isinstance(rule, dict) or not rule or
        any(name not in dimensions or value not in dimensions[name] for name, value in rule.items())
        for rule in excluded
    ):
        raise ValueError("Exclusions must name valid dimension values.")
    positions = list(itertools.combinations(range(len(names)), 2))
    valid = []
    for row in itertools.product(*values):
        assignment = dict(zip(names, row))
        if any(all(assignment[name] == value for name, value in rule.items()) for rule in excluded):
            continue
        pairs = {(i, j, row[i], row[j]) for i, j in positions}
        valid.append((assignment, pairs))
    if not valid:
        raise ValueError("Exclusions leave no valid combinations.")
    remaining = set().union(*(pairs for _assignment, pairs in valid))
    pair_count = len(remaining)
    cases = []
    while remaining:
        assignment, pairs = max(valid, key=lambda case: len(case[1] & remaining))
        cases.append(assignment)
        remaining.difference_update(pairs)
    return {"schema_version": 1, "kind": "quest_test_plan", "valid_combinations": len(valid),
            "covered_pairs": pair_count, "scenarios": cases}

