"""Summarize reviewed feedback locally. Raw signals and examples are never output."""
from collections import defaultdict
import re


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
