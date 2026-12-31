"""Summarize reviewed feedback locally and select project-scoped preparation notes."""
from collections import defaultdict
import re

CORRECTIONS = ("defect", "omission", "recurrence")
OUTCOMES = ("accepted", *CORRECTIONS)


def record_outcome(rule, data, *, version):
    """Attach an explicit decision to one reviewed artifact, never to the entire work."""
    fields = {"version", "change_sha256", "observed_sha256", "source_sha256", "outcome", "user_confirmed"}
    if (not isinstance(data, dict) or set(data) != fields or data["user_confirmed"] is not True
            or data["version"] != version or data["outcome"] not in OUTCOMES
            or rule["project"] == "*" or not rule.get("refs")):
        raise ValueError("explicit scoped decision required")
    for key in ("change_sha256", "observed_sha256", "source_sha256"):
        if not isinstance(data[key], str) or not re.fullmatch("[a-f0-9]{64}", data[key]):
            raise ValueError("missing evidence digest")
    items = [rule, *rule.get("prior_examples", [])]
    matches = [item["evidence"] for item in items if item.get("example")
               and item.get("evidence", {}).get("change_sha256") == data["change_sha256"]]
    if len(matches) != 1 or matches[0].get("observed_sha256") != data["observed_sha256"]:
        raise ValueError("unknown or ambiguous artifact")
    evidence = matches[0]
    if "decision" in evidence:
        raise ValueError("decision already recorded")
    evidence["decision"] = dict(outcome=data["outcome"], source_sha256=data["source_sha256"])


def preparation_note(rule):
    """Expose only the current example, withholding a revision returned for correction."""
    note = dict(role=rule["role"], note=rule["note"])
    if rule["project"] == "*":
        return note
    if repeated(rule):
        note["repeated"] = True
    decision = rule.get("evidence", {}).get("decision")
    if decision is not None:
        if decision["outcome"] not in OUTCOMES:
            raise ValueError("invalid decision")
        note["outcome"] = decision["outcome"]
        if decision["outcome"] in CORRECTIONS:
            return note
    case = rule.get("example")
    fields = ("before", "after", "check")
    if isinstance(case, dict) and all(isinstance(case.get(k), str) and 0 < len(case[k]) <= 150 for k in fields):
        note["example"] = {k: case[k] for k in fields}
    return note


def evidence_counts(rule):
    """One request and its resulting source change are different evidence, not two requests."""
    refs = {ref for ref in rule.get("refs", []) if isinstance(ref, str) and ref}
    changes = set()
    for item in [rule, *rule.get("prior_examples", [])]:
        change = item.get("evidence", {}).get("change_sha256")
        if isinstance(change, str) and re.fullmatch("[0-9a-f]{64}", change):
            changes.add(change)
    return len(refs), len(changes)


def repeated(rule):
    requests, changes = evidence_counts(rule)
    return requests > 1 or changes > 1


def patterns(rules):
    """Return review candidates by role and topic. Never change a rule's scope."""
    groups = defaultdict(list)
    for rule in rules:
        if rule["project"] == "*" or not rule.get("refs") or not rule["note"].strip():
            continue
        groups[rule["role"], rule["key"]].append(rule)

    findings = []
    for (role, key), group in sorted(groups.items()):
        scopes = {r["project"] for r in group}
        requests = {ref for r in group for ref in r["refs"] if ref}
        local_repeats = sum(repeated(r) for r in group)
        if len({r["note"] for r in group}) > 1:
            decision = "check_difference"
        elif len(scopes) > 1 and len(requests) > 1:
            decision = "review_shared"
        elif local_repeats:
            decision = "repeat"
        else:
            continue
        findings.append(dict(role=role, key=key, projects=len(scopes), references=len(requests),
                             repeated_rules=local_repeats, decision=decision))
    return findings
