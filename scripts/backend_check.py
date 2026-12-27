"""Backend preparation, changed-line review and explicit project checks."""
from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import backend_analysis
import skill_catalog as catalog

REQUIRED = {"code-quality": "clean-code", "spring-boot": "spring-boot"}
MAX_BYTES = 1024 * 1024


def feedback(root, role, stream, excluded):
    if excluded:
        return {"status": "excluded"}
    guide = root / ".ai-role-feedback.local.md"
    if stream is None:
        return {"status": "unverified" if guide.exists() or guide.is_symlink() else "not_connected"}
    # Only an explicitly supplied local brief can enter this private output.
    # Never discover or execute a feedback program in the target checkout.
    data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError("oversized brief")
    notes = json.loads(data)
    if not isinstance(notes, list):
        raise ValueError("invalid brief")
    for item in notes:
        if (not isinstance(item, dict) or item.get("role") not in ("backend", role, "all")
                or set(item) - {"role", "note", "example"}
                or not isinstance(item.get("note"), str) or not item["note"].strip()):
            raise ValueError("invalid role or note")
        if "example" in item:
            example = item["example"]
            if (not isinstance(example, dict) or set(example) != {"before", "after", "check"}
                    or not all(isinstance(v, str) and v.strip() for v in example.values())):
                raise ValueError("invalid example")
    return {"status": "selected" if notes else "empty", "private_brief": notes}


def prepare(root, role, tags, stream=None, excluded=False):
    tags = {"code-quality", *tags}
    preferences = feedback(root, role, stream, excluded)
    with catalog.locked(root, write=False):
        _, state = catalog.load(root)
        rows = catalog.selected_skills(root, state, role, tags)
    missing = sorted(name for tag, name in REQUIRED.items() if tag in tags and not any(
        row["id"] == name and row["mode"] == "skill" and tag in row["tags"] for row in rows))
    unmatched = sorted(tags - {tag for row in rows for tag in row["tags"]})
    incomplete = missing or unmatched or preferences["status"] == "unverified"
    return {"status": "incomplete" if incomplete else "available", "role": role,
            "skills": rows, "missing_required": missing, "unmatched_tags": unmatched,
            "feedback": preferences}


def git(project, *args):
    return subprocess.run(["git", "--literal-pathspecs", *args], cwd=project, check=True,
                          capture_output=True, timeout=15).stdout


def baseline(project, commit, name):
    entry = git(project, "ls-tree", "-z", commit, "--", name)
    if not entry:
        return None
    mode, kind, oid = entry.split(b"\t", 1)[0].decode("ascii").split()
    if kind != "blob" or mode not in ("100644", "100755"):
        raise ValueError("unsupported base file")
    if int(git(project, "cat-file", "-s", oid)) > MAX_BYTES:
        raise ValueError("base file too large")
    return git(project, "cat-file", "blob", oid)


def changed_lines(before, after):
    diff = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines())
    return {n for op, _, _, start, end in diff.get_opcodes() if op != "equal"
            for n in range(start + 1, end + 1)}


def python_candidates(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
            yield (node.body[0].lineno, node.lineno), "ignored_exception"
        if isinstance(node, ast.If) and node.orelse and isinstance(
                node.body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break)):
            # AST represents elif as an If in orelse. Keep symmetric chains intact.
            if not isinstance(node.orelse[0], ast.If):
                yield (node.orelse[0].lineno, node.body[-1].lineno), "else_after_exit"


def java_candidates(sources):
    # Parse a single bounded batch with the installed JDK, without building the project.
    scanner = Path(__file__).resolve().with_name("BackendReview.java")
    result = subprocess.run(["java", "--class-path", str(scanner.parent), str(scanner)],
                            input="\0".join(sources).encode(), capture_output=True, check=True,
                            cwd=scanner.parent, timeout=30)
    for line in result.stdout.decode("ascii").splitlines():
        index, rule, *numbers = line.split()
        yield int(index), tuple(map(int, numbers)), rule


def failure_reason(error, command):
    if isinstance(error, (subprocess.SubprocessError, FileNotFoundError)):
        process = getattr(error, "cmd", None)
        program = process[0] if process else getattr(error, "filename", None)
        if program == "java":
            return "jdk_or_java_parse_failed"
        if program == "git":
            return "git_baseline_unavailable"
    if isinstance(error, SyntaxError):
        return "python_parse_failed"
    if command == "prepare":
        return "check_feedback_and_skill_integrity"
    return "check_file_scope_and_encoding"


def record(findings, name, added, lines, rule):
    for line in lines:
        if line in added:
            findings.append({"file": name, "line": line, "rule": rule})
            return


def review(project, base, files):
    if len(files) > 64:
        raise ValueError("split the review into batches")
    commit = git(project, "rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
    checked, omitted, findings, java = [], [], [], []
    for name in dict.fromkeys(files):
        path = catalog.safe(project, name)
        if not path.exists():
            if not git(project, "ls-tree", "-z", commit, "--", name):
                raise ValueError("unknown file")
            omitted.append({"file": name, "reason": "deleted"})
            continue
        if path.suffix not in (".java", ".py"):
            omitted.append({"file": name, "reason": "unsupported"})
            continue
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError("invalid file")
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("file too large")
        if b"\0" in data:
            raise ValueError("binary file")
        before = baseline(project, commit, name)
        source = data.decode("utf-8-sig")
        added = changed_lines(before.decode("utf-8-sig") if before is not None else "", source)
        checked.append({"file": name, "sha256": hashlib.sha256(data).hexdigest(),
                        "base_sha256": hashlib.sha256(before).hexdigest() if before is not None else None,
                        "added_lines": len(added)})
        if not added:
            continue
        if path.suffix == ".java":
            java.append((name, source, added))
        else:
            for lines, rule in python_candidates(source):
                record(findings, name, added, lines, rule)
    if java:
        for index, lines, rule in java_candidates([source for _, source, _ in java]):
            name, _, added = java[index]
            record(findings, name, added, lines, rule)
    # Bind a submission to the reviewed file set, independently of order and Git base.
    snapshot = None
    if checked and not omitted:
        fileset = sorted((row["file"], row["sha256"]) for row in checked)
        snapshot = hashlib.sha256(json.dumps(fileset, separators=(",", ":")).encode()).hexdigest()
    return {"status": "partial" if omitted else "scanned", "base": commit, "snapshot": snapshot,
            "files": checked, "omitted": omitted, "candidates": findings}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("prepare")
    start.add_argument("--role", choices=("backend", "verifier"), required=True)
    start.add_argument("--project", type=Path, help="also discover project checks without running them")
    start.add_argument("--tag", action="append", default=[],
                       choices=("code-quality", "spring-boot", "api", "debugging", "architecture"))
    prefs = start.add_mutually_exclusive_group()
    prefs.add_argument("--feedback-stdin", action="store_true", help="include the supplied private brief in local output")
    prefs.add_argument("--feedback-excluded", action="store_true")
    end = commands.add_parser("review")
    end.add_argument("--project", type=Path, default=Path.cwd())
    end.add_argument("--base", default="HEAD")
    end.add_argument("files", nargs="+")
    analysis = commands.add_parser("analyze", help="discover configured checks or run one trusted project task")
    analysis.add_argument("--project", type=Path, default=Path.cwd())
    analysis.add_argument("--run", help="exact candidate ID from discovery")
    analysis.add_argument("--executable", type=Path, help="absolute path to an installed gradle, mvn or ruff")
    analysis.add_argument("--show-output", action="store_true", help="send private tool output to stderr")
    args = parser.parse_args(argv)
    if args.command == "analyze":
        if bool(args.run) != bool(args.executable) or (args.show_output and not args.run):
            parser.error("use --run and --executable together, optionally with --show-output")
        result = backend_analysis.analyze(args.project, args.run, args.executable, args.show_output)
        print(json.dumps(result))
        if result["status"] == "command_failed":
            return 1
        return 0 if result["status"] in ("detected", "not_detected", "command_succeeded") else 2
    try:
        if args.command == "prepare":
            result = prepare(catalog.ROOT, args.role, args.tag,
                             sys.stdin.buffer if args.feedback_stdin else None, args.feedback_excluded)
            if args.project is not None:
                result["analysis"] = backend_analysis.analyze(args.project)
                if result["analysis"]["status"] == "unverified":
                    result["status"] = "incomplete"
        else:
            result = review(args.project.resolve(strict=True), args.base, args.files)
    except (ValueError, TypeError, KeyError, OSError, RecursionError, SyntaxError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "unverified", "step": args.command, "reason": failure_reason(error, args.command)}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] in ("incomplete", "partial"))


if __name__ == "__main__":
    sys.exit(main())
