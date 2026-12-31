"""Opt-in, project-local measurement of user-requested changes after first submission."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import statistics
import sys

from comparison_metrics import utc
from feedback_patterns import CORRECTIONS
import lifecycle_io as io
from request_router import identifier
from run_records import validate_records_dir

OTHER = ("new_requirement", "criteria_change", "preference")
HASH = re.compile(r"[0-9a-f]{64}")
ALLOWED = {
    "new": {"submit"},
    "pending": {"start", "note", "accept"},
    "active": {"pause", "resubmit"},
    "paused": {"resume", "resubmit"},
    "accepted": set(),
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def replay(events):
    """Derive all counts from ordered boundaries, never from time since submission."""
    require(isinstance(events, list) and events, "missing_submission")
    phase = "new"
    previous = snapshot = None
    counts = Counter()
    active = paused = 0.0
    complete = True
    for event in events:
        action = event["action"]
        require(action in ALLOWED[phase], "invalid_transition")
        at = utc(event["at"])
        if previous is not None:
            elapsed = (at - previous).total_seconds()
            require(elapsed >= 0, "clock_moved_backwards")
            if phase == "active":
                active += elapsed
            elif phase == "paused":
                paused += elapsed
        previous = at
        fields = {"action", "at"}
        if action in ("submit", "resubmit"):
            fields.add("snapshot")
            require(HASH.fullmatch(event["snapshot"]), "invalid_snapshot")
            require(event["snapshot"] != snapshot, "unchanged_submission")
            snapshot = event["snapshot"]
            if action == "resubmit":
                fields.add("time_missing")
                require(type(event["time_missing"]) is bool, "invalid_coverage")
                complete = complete and not event["time_missing"]
            phase = "pending"
        elif action in ("start", "note"):
            fields.add("reason")
            require(event["reason"] in (CORRECTIONS if action == "start" else OTHER), "invalid_reason")
            counts[event["reason"]] += 1
            if action == "start":
                phase = "active"
        else:
            phase = {"pause": "paused", "resume": "active", "accept": "accepted"}[action]
        require(set(event) == fields, "invalid_fields")

    rounds = sum(counts[k] for k in CORRECTIONS)
    timed = rounds and complete and phase not in ("active", "paused")
    return dict(phase=phase, rounds=rounds, reasons=dict(counts),
                correction_seconds=round(active, 6) if timed else None,
                paused_seconds=round(paused, 6) if timed else None)


def summarize(rows):
    confirmed = [row for row in rows if row["phase"] == "accepted"]
    corrected = [row for row in confirmed if row["rounds"]]
    durations = [row["correction_seconds"] for row in corrected if row["correction_seconds"] is not None]
    reasons = Counter()
    for row in confirmed:
        reasons.update(row["reasons"])
    return dict(submitted=len(rows), confirmed=len(confirmed), awaiting_confirmation=len(rows) - len(confirmed),
                open_with_corrections=sum(bool(r["rounds"]) for r in rows if r["phase"] != "accepted"),
                reworked=len(corrected), correction_rounds=sum(r["rounds"] for r in corrected),
                rework_percent=round(100 * len(corrected) / len(confirmed), 2) if confirmed else None,
                confirmed_reasons=dict(reasons), timed_reworked=len(durations),
                missing_time=len(corrected) - len(durations),
                mean_correction_seconds=round(statistics.mean(durations), 6) if durations else None,
                median_correction_seconds=statistics.median(durations) if durations else None)


def load(path, project):
    require(not path.is_symlink(), "linked_record")
    if not path.exists():
        return {}
    io.private_file(path, project)
    require(path.stat().st_nlink == 1, "linked_record")
    data = io.read_json(path)
    require(set(data) == {"version", "project", "tasks"} and type(data["version"]) is int
            and data["version"] == 1 and data["project"] == io.digest(str(project)), "wrong_project")
    tasks = data["tasks"]
    require(isinstance(tasks, dict) and all(HASH.fullmatch(key) and isinstance(history, list) and history
                                            for key, history in tasks.items()), "invalid_tasks")
    return tasks


def latest_submission(history):
    for event in reversed(history):
        if event["action"] in ("submit", "resubmit"):
            return event
    raise ValueError("missing_submission")


def check_event(history, event):
    """Choose the transition while holding the same lock that persists it."""
    if event["action"] == "start":
        require(history, "unknown_work")
        if history[-1]["action"] == "start" and history[-1]["reason"] == event["reason"]:
            return None
        return event

    require(event["action"] == "present", "invalid_transition")
    snapshot, time_missing = event["snapshot"], event["time_missing"]
    if not history:
        require(not time_missing, "no_correction_started")
        return dict(action="submit", snapshot=snapshot)
    state = replay(history)
    if state["phase"] == "pending":
        last = latest_submission(history)
        require(snapshot == last["snapshot"], "no_correction_started")
        require(time_missing == last.get("time_missing", False), "different_time_coverage")
        return None
    require(state["phase"] in ("active", "paused"), "work_closed")
    return dict(action="resubmit", snapshot=snapshot, time_missing=time_missing)


def measure(project, directory, work=None, event=None, *, from_check=False):
    project = project.resolve(strict=True)
    require(project.is_dir(), "invalid_project")
    directory = directory.expanduser().absolute()
    require(not any(p.is_symlink() for p in (directory, *directory.parents)), "linked_directory")
    directory = validate_records_dir(directory, [Path(__file__).resolve().parents[1], project])
    project_key = io.digest(str(project))
    path = directory / (project_key + ".json")
    key = io.digest(identifier(work)) if work is not None else None
    if event is None:
        tasks = load(path, project)
        if key is None:
            return summarize([replay(history) for history in tasks.values()])
        if from_check and key not in tasks:
            return {"phase": "new"}
        require(key in tasks, "unknown_work")
        history = tasks[key]
        result = replay(history)
        if not from_check:
            result["first_snapshot"] = history[0]["snapshot"]
            result["latest_snapshot"] = latest_submission(history)["snapshot"]
        return result

    require(key is not None, "missing_work")
    with io.locked(path.with_suffix(".lock"), project):
        tasks = load(path, project)
        for other, history in tasks.items():
            if other != key:
                replay(history)
        history = tasks.setdefault(key, [])
        if from_check:
            event = check_event(history, event)
            if event is None:
                return dict(replay(history), recorded=False)
        elif event["action"] == "accept" and "snapshot" in event:
            # Check under the write lock. The existing journal already binds acceptance by order.
            require(latest_submission(history)["snapshot"] == event["snapshot"], "submission_changed")
            event = {k: v for k, v in event.items() if k != "snapshot"}
        history.append(dict(event, at=io.now()))
        result = replay(history)
        data = {"version": 1, "project": project_key, "tasks": tasks}
        require(len(json.dumps(data, indent=2)) + 1 <= 16 * 1024 * 1024, "record_full")
        io.save(path, data, project)
        if from_check:
            result.update(recorded=True, action=event["action"])
        return result


def failure(exc):
    code = str(exc) if type(exc) is ValueError and re.fullmatch("[a-z_]+", str(exc)) else "invalid_record_or_location"
    return {"status": "unverified", "reason": code}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--records-dir", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("summary")
    for action in ("submit", "start", "pause", "resume", "resubmit", "note", "accept", "status"):
        command = commands.add_parser(action)
        command.add_argument("work", help="stable local task key, never a message or path")
        if action in ("submit", "resubmit"):
            command.add_argument("--snapshot", required=True, help="snapshot from backend_check.py review")
        if action == "accept":
            command.add_argument("--snapshot", default=argparse.SUPPRESS,
                                 help="only accept if this is still the latest submitted snapshot")
        if action == "resubmit":
            command.add_argument("--time-missing", action="store_true")
        if action in ("start", "note"):
            command.add_argument("--reason", choices=CORRECTIONS if action == "start" else OTHER, required=True)
    args = vars(parser.parse_args(argv))
    project, directory, work = args.pop("project"), args.pop("records_dir"), args.pop("work", None)
    event = None if args["action"] in ("status", "summary") else args
    try:
        result = measure(project, directory, work, event)
    except (ValueError, KeyError, OSError, TypeError, RecursionError) as exc:
        print(json.dumps(failure(exc)))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
