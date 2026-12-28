"""Verify one explicit Git artifact pair without exporting its content."""
import hashlib
import os
from pathlib import Path
import re
import subprocess

from skill_catalog import safe

MAX_BYTES = 1024 * 1024


def verify(project, base, name, before_sha256, after_sha256):
    project = Path(project)
    if not project.is_absolute() or project.resolve(strict=True) != project:
        raise ValueError("exact project root required")
    if any(p.is_symlink() for p in (project, *project.parents)):
        raise ValueError("symlink project")
    if not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base):
        raise ValueError("exact base commit required")
    if any(not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v)
           for v in (before_sha256, after_sha256)) or before_sha256 == after_sha256:
        raise ValueError("two distinct artifact hashes required")
    path = safe(project, name)
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("bounded existing artifact required")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON"))}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        return subprocess.run(["git", "--literal-pathspecs", *args], cwd=project, env=env,
                              capture_output=True, check=True, timeout=15).stdout

    commit = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
    if commit != base:
        raise ValueError("base mismatch")
    entry = git("ls-tree", "-z", commit, "--", name)
    header, separator, returned = entry.partition(b"\t")
    if not separator or returned != os.fsencode(name) + b"\0":
        raise ValueError("one existing base artifact required")
    mode, kind, oid = header.decode("ascii").split()
    if mode not in ("100644", "100755") or kind != "blob" or int(git("cat-file", "-s", oid)) > MAX_BYTES:
        raise ValueError("bounded regular base artifact required")
    before = git("cat-file", "blob", oid)
    with path.open("rb") as handle:
        current = handle.read(MAX_BYTES + 1)
    if len(current) > MAX_BYTES or hashlib.sha256(before).hexdigest() != before_sha256 or hashlib.sha256(current).hexdigest() != after_sha256:
        raise ValueError("artifact changed")
    return dict(change_sha256=hashlib.sha256((before_sha256 + after_sha256).encode()).hexdigest(),
                base_sha256=before_sha256, observed_sha256=after_sha256)
