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
        if re.search(r"\bapply(?:\s+|\s*\(\s*)false\b", statement):
            continue
        match = re.match(r"""(?:id\s*\(?|apply\s*\(?\s*plugin\s*[:=])\s*['"]([^'"]+)['"]""", statement)
        if match:
            yield from GRADLE_TASKS.get(match[1], ())
        elif statement in ("checkstyle", "pmd"):
            yield from GRADLE_TASKS[statement]
    flags = re.findall(r"""['"](-Xlint[^'"]*)['"]""", text)
    if "compilerArgs" in text and any(map(enables_lint, flags)):
        yield "compileJava"


def maven_goals(pom, inherited=False):
    for plugin in pom.findall("./{*}build/{*}plugins/{*}plugin"):
        if inherited and plugin.findtext("{*}inherited", "true").strip() != "true":
            continue
        name = plugin.findtext("{*}artifactId", "").strip()
        if name in MAVEN_GOALS:
            yield MAVEN_GOALS[name]
        if name == "maven-compiler-plugin" and any(
                enables_lint((arg.text or "").strip()) for arg in plugin.findall(".//{*}arg")):
            yield "compiler:compile"


class BuildFiles:
    """Read only named build files, with a shared limit across all declared modules."""

    def __init__(self, project):
        self.project = project
        self.hashes = {}
        self.bytes = 0

    def read(self, name):
        path = self.project / name
        if path.is_symlink():
            raise ValueError("linked_configuration")
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError("invalid_configuration")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        self.bytes += len(raw)
        if len(raw) > MAX_BYTES or self.bytes > 8 * 1024 * 1024:
            raise ValueError("invalid_configuration")
        self.hashes[name] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8-sig")

    def module(self, name, modules):
        parts = name.split("/")
        if len(parts) > 12 or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) for part in parts):
            raise ValueError("unsupported_module_path")
        if name not in modules and len(modules) >= 64:
            raise ValueError("module_limit")
        path = self.project
        for part in parts:
            path = path / part
            if path.is_symlink() or not path.is_dir():
                raise ValueError("invalid_module_directory")
        return modules.setdefault(name, {})


def local_parent(name, pom, poms):
    parent = pom.find("{*}parent")
    if parent is None:
        return None
    relative = parent.findtext("{*}relativePath", "../pom.xml").strip()
    if not relative:
        return None
    # Resolve against the declared graph, never open a path supplied by <parent>.
    path = os.path.normpath(os.path.join(os.path.dirname(name), relative))
    if path not in poms:
        path = os.path.join(path, "pom.xml")
    if path not in poms:
        return None
    for field in ("groupId", "artifactId", "version"):
        value = parent.findtext("{*}" + field, "").strip()
        actual = poms[path].findtext("{*}" + field, "").strip()
        if not actual and field != "artifactId":
            actual = poms[path].findtext("{*}parent/{*}" + field, "").strip()
        if not value or "$" in value or value != actual:
            return None
    return path


def discover_maven(files, modules, root):
    poms = {}
    pending = ["pom.xml"]
    while pending:
        name = pending.pop()
        if name in poms:
            continue
        text = files.read(name)
        if text is None:
            if name == "pom.xml":
                return
            raise ValueError("missing_module_pom")
        if "<!DOCTYPE" in text:
            raise ValueError("unsupported_pom")
        pom = poms[name] = ElementTree.fromstring(text)
        for child in pom.findall("./{*}modules/{*}module"):
            literal = (child.text or "").strip().removeprefix("./").removesuffix("/")
            module = os.path.join(os.path.dirname(name), literal)
            files.module(module, modules)
            pending.append(module + "/pom.xml")

    for name in poms:
        target = root if name == "pom.xml" else modules[os.path.dirname(name)]
        visited = set()
        source = name
        while source:
            if source in visited:
                raise ValueError("parent_cycle")
            visited.add(source)
            for goal in maven_goals(poms[source], inherited=source != name):
                target.setdefault("maven:" + goal, source)
            source = local_parent(source, poms[source], poms)


def gradle_modules(text):
    # Only literal include declarations using Gradle's default project directories.
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    if re.search(r"\b(projectDir|buildFileName)\b", text):
        raise ValueError("custom_gradle_layout")
    for match in re.finditer(r"(?m)(?:^|;)[ \t]*include\b[ \t]*(?:\(([^)]*)\)|([^;\n]*))", text):
        args = match[1] if match[1] is not None else match[2]
        for arg in args.strip().rstrip(",").split(","):
            literal = re.fullmatch(r"""(['"]):?([^'"]+)\1""", arg.strip())
            if not literal or "/" in literal[2]:
                raise ValueError("unsupported_gradle_include")
            yield literal[2].replace(":", "/")


def gradle_scopes(text):
    """Keep literal allprojects/subprojects blocks separate from root-only tasks."""
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    root, shared = [], []
    start = depth = 0
    for token in re.finditer(r"""'[^'\n]*'|"[^"\n]*"|\b(allprojects|subprojects)\s*\{|[{}]""", text):
        if token[1] and depth == 0:
            root.append(text[start:token.start()])
            scope = token[1]
            start = token.end()
            depth = 1
        elif depth and token[0].endswith("{"):
            depth += 1
        elif depth and token[0] == "}":
            depth -= 1
            if not depth:
                block = text[start:token.start()]
                shared.append(block)
                if scope == "allprojects":
                    root.append(block)
                start = token.end()
    if depth:
        raise ValueError("invalid_gradle_block")
    root.append(text[start:])
    return "\n".join(root), "\n".join(shared)


def discover_gradle(files, modules, root):
    names = set()
    for name in ("settings.gradle", "settings.gradle.kts"):
        for module in gradle_modules(files.read(name) or ""):
            files.module(module, modules)
            names.add(module)
    for build in ("build.gradle", "build.gradle.kts"):
        direct, shared = gradle_scopes(files.read(build) or "")
        root.update({"gradle:" + task: build for task in gradle_tasks(direct)})
        inherited = {"gradle:" + task: build for task in gradle_tasks(shared)}
        for module in sorted(names):
            config = module + "/" + build
            target = modules[module]
            for key, source in inherited.items():
                target.setdefault(key, source)
            target.update({"gradle:" + task: config for task in gradle_tasks(files.read(config) or "")})


def discover(project):
    if not project.is_dir():
        raise ValueError("invalid_project")
    files = BuildFiles(project)
    candidates, modules = {}, {}
    discover_maven(files, modules, candidates)
    discover_gradle(files, modules, candidates)
    for name in (".ruff.toml", "ruff.toml", "pyproject.toml"):
        text = files.read(name)
        if text is not None and (name != "pyproject.toml" or re.search(r"(?m)^\s*\[tool\.ruff(?:\.|\])", text)):
            candidates.setdefault("ruff:check", name)
    return {"candidates": candidates, "modules": modules, "configuration_sha256": files.hashes}


def invocation(selected, config, executable, module=None):
    tool, action = selected.split(":", 1)
    if (executable is None or not executable.is_absolute() or executable.name != EXECUTABLES[tool]
            or not executable.is_file() or not os.access(executable, os.X_OK)):
        raise ValueError("invalid_executable")
    if tool == "gradle":
        if module:
            action = ":" + module.replace("/", ":") + ":" + action
        return [str(executable), "--offline", "--console=plain", "--no-daemon", action]
    if tool == "maven":
        return [str(executable), "--offline", "--batch-mode", "--non-recursive", action]
    return [str(executable), "check", "--no-cache", "--no-fix", "--no-fix-only", "--config", config, "."]


def outcome(selected, code, output, module=None):
    if code != 0:
        return "command_failed"
    tool, action = selected.split(":", 1)
    if tool == "gradle":
        scope = re.escape(":" + module.replace("/", ":")) if module else r"\S*"
        tasks = re.findall(rf"(?m)^> Task {scope}:{action}\b(.*)$", output)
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


def analyze(project, selected=None, executable=None, show_output=False, timeout=120, *, module=None):
    try:
        plan = discover(project)
        if selected is None:
            found = plan["candidates"] or any(plan["modules"].values())
            return dict(plan, status="detected" if found else "not_detected")
        targets = plan["candidates"] if module is None else plan["modules"].get(module, {})
        if selected not in targets:
            return {"status": "unverified", "reason": "not_configured"}
        argv = invocation(selected, targets[selected], executable, module)
        cwd = project / module if module and selected.startswith("maven:") else project
        env = {k: os.environ[k] for k in ("HOME", "PATH", "JAVA_HOME", "GRADLE_USER_HOME",
                                         "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
        code, out, err = check_process.run(argv, cwd, env=env, timeout=timeout, max_bytes=MAX_BYTES)
        if show_output:
            sys.stderr.buffer.write(out + err)
        status = outcome(selected, code, (out + b"\n" + err).decode("utf-8", "replace"), module)
        if discover(project) != plan:
            status = "configuration_changed"
        return dict(plan, status=status, selected=selected, module=module, returncode=code)
    except (OSError, ValueError, ElementTree.ParseError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError else "check_unavailable"
        if isinstance(exc, subprocess.TimeoutExpired):
            reason = "process_timeout"
        return {"status": "unverified", "reason": reason}
