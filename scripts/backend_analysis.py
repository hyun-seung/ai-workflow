"""Discover project check candidates without evaluating the build. Execution is opt-in."""
import hashlib
import os
import re
import subprocess
import sys
from xml.etree import ElementTree

import check_process

GRADLE_TASKS = {
    "checkstyle": ("checkstyleMain", "checkstyleTest"),
    "pmd": ("pmdMain", "pmdTest"),
    "com.github.spotbugs": ("spotbugsMain", "spotbugsTest"),
    "com.diffplug.spotless": ("spotlessCheck",),
}
MAVEN_GOALS = {
    "maven-checkstyle-plugin": "checkstyle:check",
    "maven-pmd-plugin": "pmd:check",
    "spotbugs-maven-plugin": "spotbugs:check",
    "spotless-maven-plugin": "spotless:check",
}
EXECUTABLES = {"gradle": "gradle", "maven": "mvn", "ruff": "ruff"}
MAX_BYTES = 2 * 1024 * 1024


def enables_lint(option):
    return option == "-Xlint" or (option.startswith("-Xlint:") and option != "-Xlint:none")


def gradle_tasks(text):
    # Common literal declarations only. No Gradle evaluation during discovery.
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    for part in re.split(r"[;{}\n]", text):
        statement = part.strip()
        if re.search(r"\bapply\s+false\b", statement):
            continue
        match = re.match(r"""(?:id\s*\(?|apply\s*\(?\s*plugin\s*[:=])\s*['"]([^'"]+)['"]""", statement)
        if match:
            yield from GRADLE_TASKS.get(match[1], ())
        elif statement in ("checkstyle", "pmd"):
            yield from GRADLE_TASKS[statement]
    flags = re.findall(r"""['"](-Xlint[^'"]*)['"]""", text)
    if "compilerArgs" in text and any(map(enables_lint, flags)):
        yield "compileJava"


def maven_goals(text):
    if "<!DOCTYPE" in text:
        raise ValueError("unsupported_pom")
    pom = ElementTree.fromstring(text)
    for plugin in pom.findall("./{*}build/{*}plugins/{*}plugin"):
        name = plugin.findtext("{*}artifactId", "").strip()
        if name in MAVEN_GOALS:
            yield MAVEN_GOALS[name]
        if name == "maven-compiler-plugin" and any(
                enables_lint((arg.text or "").strip()) for arg in plugin.findall(".//{*}arg")):
            yield "compiler:compile"


def discover(project):
    if not project.is_dir():
        raise ValueError("invalid_project")
    candidates = {}
    settings = {}
    for name in ("build.gradle", "build.gradle.kts", "pom.xml", ".ruff.toml", "ruff.toml", "pyproject.toml"):
        path = project / name
        if path.is_symlink():
            raise ValueError("linked_configuration")
        if not path.exists():
            continue
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError("invalid_configuration")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("invalid_configuration")
        text = raw.decode("utf-8-sig")
        settings[name] = hashlib.sha256(raw).hexdigest()
        if name.startswith("build.gradle"):
            for task in gradle_tasks(text):
                candidates["gradle:" + task] = name
        elif name == "pom.xml":
            for goal in maven_goals(text):
                candidates["maven:" + goal] = name
        elif name != "pyproject.toml" or re.search(r"(?m)^\s*\[tool\.ruff(?:\.|\])", text):
            candidates.setdefault("ruff:check", name)
    return {"candidates": candidates, "configuration_sha256": settings}


def invocation(selected, config, executable):
    tool, action = selected.split(":", 1)
    if (executable is None or not executable.is_absolute() or executable.name != EXECUTABLES[tool]
            or not executable.is_file() or not os.access(executable, os.X_OK)):
        raise ValueError("invalid_executable")
    if tool == "gradle":
        return [str(executable), "--offline", "--console=plain", "--no-daemon", action]
    if tool == "maven":
        return [str(executable), "--offline", "--batch-mode", "--non-recursive", action]
    return [str(executable), "check", "--no-cache", "--no-fix", "--no-fix-only", "--config", config, "."]


def outcome(selected, code, output):
    if code != 0:
        return "command_failed"
    tool, action = selected.split(":", 1)
    if tool == "gradle":
        tasks = re.findall(rf"(?m)^> Task [^\s]*:{action}\b(.*)$", output)
        if not tasks or any(t.strip() for t in tasks):
            return "execution_unverified"
    if tool == "maven":
        plugin, goal = action.split(":")
        if (not re.search(rf"--- \S*{plugin}\S*:{goal} ", output)
                or re.search(r"(?i)\bskip(?:ped|ping)?\b|nothing to compile|no sources? to compile", output)):
            return "execution_unverified"
    if tool == "ruff" and re.search(r"(?i)no python files found", output):
        return "execution_unverified"
    return "command_succeeded"


def analyze(project, selected=None, executable=None, show_output=False, timeout=120):
    try:
        plan = discover(project)
        if selected is None:
            return dict(plan, status="detected" if plan["candidates"] else "not_detected")
        if selected not in plan["candidates"]:
            return {"status": "unverified", "reason": "not_configured"}
        argv = invocation(selected, plan["candidates"][selected], executable)
        env = {k: os.environ[k] for k in ("HOME", "PATH", "JAVA_HOME", "GRADLE_USER_HOME",
                                         "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
        code, out, err = check_process.run(argv, project, env=env, timeout=timeout, max_bytes=MAX_BYTES)
        if show_output:
            sys.stderr.buffer.write(out + err)
        status = outcome(selected, code, (out + b"\n" + err).decode("utf-8", "replace"))
        if discover(project) != plan:
            status = "configuration_changed"
        return dict(plan, status=status, selected=selected, returncode=code)
    except (OSError, ValueError, ElementTree.ParseError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError else "check_unavailable"
        if isinstance(exc, subprocess.TimeoutExpired):
            reason = "process_timeout"
        return {"status": "unverified", "reason": reason}
