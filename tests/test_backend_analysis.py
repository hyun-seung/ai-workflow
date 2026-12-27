"""Offline project discovery and subprocess contracts. No product builds or downloads."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backend_analysis as analysis
import backend_check


class ProjectChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project space"
        self.project.mkdir()

    def write(self, name, contents):
        path = self.project / name
        path.write_text(contents, encoding="utf-8")
        return path

    def tool(self, name, body):
        exe = self.write(name, "#!" + sys.executable + "\nimport os, sys\n" + body + "\n")
        exe.chmod(0o700)
        return exe

    def cli(self, *args, expected=0):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/backend_check.py"),
                                 "analyze", "--project", str(self.project), *args],
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, expected, result)
        self.assertNotIn(b"PRIVATE", result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_no_tools_does_not_claim_success(self):
        self.write("pyproject.toml", '[project]\nname = "demo"')
        self.write("build.gradle", "options.compilerArgs << '-Xlint:none'")
        self.assertEqual(self.cli()["status"], "not_detected")

    def test_prepare_discovery_has_no_execution(self):
        self.write("build.gradle.kts", """plugins {
            checkstyle
            pmd
            id("com.github.spotbugs") version "6"
            id("com.diffplug.spotless") version "7" apply false
        }""")
        self.tool("gradlew", "open('UNEXPECTED','w').close()")
        output = io.StringIO()
        with patch.object(backend_check, "prepare", return_value={"status":"available"}), \
                contextlib.redirect_stdout(output):
            code = backend_check.main(["prepare", "--role", "backend", "--project", str(self.project)])
        self.assertEqual(code, 0)
        info = json.loads(output.getvalue())["analysis"]
        self.assertEqual(info["status"], "detected")
        self.assertEqual(set(info["candidates"]), {"gradle:"+tool+scope
                         for tool in ("checkstyle", "spotbugs", "pmd") for scope in ("Main", "Test")})
        self.assertFalse((self.project / "UNEXPECTED").exists())

    def test_gradle_literal_scope_and_no_arbitrary_tasks(self):
        self.write("build.gradle", """// id 'pmd'
            /* apply plugin: 'com.github.spotbugs' */
            apply plugin: 'checkstyle'
            plugins { id 'com.diffplug.spotless' }
            options.compilerArgs += ['-Xlint:rawtypes', '-Werror']
        """)
        self.assertEqual(set(self.cli()["candidates"]), {"gradle:checkstyleMain", "gradle:checkstyleTest",
                                                      "gradle:spotlessCheck", "gradle:compileJava"})
        exe = self.tool("gradle", "open('UNEXPECTED','w').close()")
        for key in ("gradle:clean", "gradle:spotlessApply", "gradle:checkstyleMain;echo", "gradle:pmdMain"):
            self.assertEqual(self.cli("--run", key, "--executable", str(exe), expected=2)["reason"],
                             "not_configured")
        self.assertFalse((self.project / "UNEXPECTED").exists())

    def test_maven_active_plugins_only(self):
        self.write("pom.xml", """<project xmlns="http://maven.apache.org/POM/4.0.0"><build>
          <pluginManagement><plugins><plugin><artifactId>maven-pmd-plugin</artifactId></plugin></plugins></pluginManagement>
          <plugins><plugin><artifactId>maven-checkstyle-plugin</artifactId></plugin>
          <plugin><artifactId>maven-compiler-plugin</artifactId><configuration>
          <compilerArgs><arg>-Xlint:all</arg></compilerArgs></configuration></plugin>
          </plugins></build></project>""")
        exe = self.tool("mvn", """assert sys.argv[1:] == ['--offline','--batch-mode','--non-recursive','checkstyle:check']
print('[INFO] --- checkstyle:3.0:check (default-cli) @ demo ---')""")
        report = self.cli("--run", "maven:checkstyle:check", "--executable", str(exe))
        self.assertEqual(set(report["candidates"]), {"maven:checkstyle:check", "maven:compiler:compile"})
        self.assertEqual(report["status"], "command_succeeded")

    def test_gradle_process_checks_flags_and_hides_logs(self):
        self.write("build.gradle", "plugins { id 'checkstyle' }")
        exe = self.tool("gradle", """assert sys.argv[1:] == ['--offline','--console=plain','--no-daemon','checkstyleMain']
assert 'SECRET_INPUT' not in os.environ
assert os.path.isfile('build.gradle')
print('PRIVATE')
print('> Task :app:checkstyleMain')""")
        with patch.dict(os.environ, SECRET_INPUT="PRIVATE"):
            report = self.cli("--run", "gradle:checkstyleMain", "--executable", str(exe))
        self.assertEqual(report["returncode"], 0)
        self.assertEqual(report["status"], "command_succeeded")

    def test_skipped_cached_or_unknown_output_not_verified(self):
        for ending in (" UP-TO-DATE", " NO-SOURCE", " FROM-CACHE", " SKIPPED"):
            self.assertEqual(analysis.outcome("gradle:pmdMain", 0, "> Task :pmdMain" + ending),
                             "execution_unverified")
        for text in ("", "BUILD SUCCESS", "--- compiler:3.0:compile (run) ---\nNothing to compile",
                     "--- compiler:3.0:compile (run) ---\nSkipping compilation"):
            self.assertEqual(analysis.outcome("maven:compiler:compile", 0, text), "execution_unverified")

    def test_ruff_no_fix_and_nonzero_exit(self):
        self.write("pyproject.toml", "[tool.ruff.lint]\n")
        exe = self.tool("ruff", """assert sys.argv[1:] == ['check','--no-cache','--no-fix','--no-fix-only','--config','pyproject.toml','.']
print('PRIVATE', file=sys.stderr)
sys.exit(1)""")
        result = self.cli("--run", "ruff:check", "--executable", str(exe), expected=1)
        self.assertEqual((result["status"], result["returncode"]), ("command_failed", 1))

    def test_no_files_is_not_a_fresh_ruff_check(self):
        self.write(".ruff.toml", "")
        exe = self.tool("ruff", "print('warning: No Python files found', file=sys.stderr)")
        result = self.cli("--run", "ruff:check", "--executable", str(exe), expected=2)
        self.assertEqual(result["status"], "execution_unverified")

    def test_configuration_drift(self):
        self.write("ruff.toml", "")
        exe = self.tool("ruff", "open('ruff.toml', 'w').write('changed')")
        result = self.cli("--run", "ruff:check", "--executable", str(exe), expected=2)
        self.assertEqual(result["status"], "configuration_changed")

    def test_malformed_or_linked_config(self):
        pom = self.write("pom.xml", "<project>")
        self.assertEqual(self.cli(expected=2)["status"], "unverified")
        pom.unlink()
        pom.symlink_to(self.write("other.xml", "<project/>"))
        self.assertEqual(self.cli(expected=2)["reason"], "linked_configuration")

    def test_missing_tool_timeout_and_output_limit(self):
        self.write(".ruff.toml", "")
        missing = self.project / "ruff"
        result = self.cli("--run", "ruff:check", "--executable", str(missing), expected=2)
        self.assertEqual(result["reason"], "invalid_executable")
        exe = self.tool("ruff", "import time; time.sleep(3)")
        result = analysis.analyze(self.project, "ruff:check", exe, timeout=0.2)
        self.assertEqual(result["reason"], "process_timeout")
        exe = self.tool("ruff", "print('x' * (2**21+1))")
        result = analysis.analyze(self.project, "ruff:check", exe)
        self.assertEqual(result["reason"], "process_output_limit")

    def test_maven_modules_require_matching_local_parent(self):
        identity = "<groupId>example</groupId><artifactId>root</artifactId><version>1</version>"
        self.write("pom.xml", f"""<project>{identity}<modules>
          <module>service</module><module>independent</module><module>other</module></modules>
          <build><plugins>
            <plugin><artifactId>maven-checkstyle-plugin</artifactId></plugin>
            <plugin><artifactId>maven-pmd-plugin</artifactId><inherited>false</inherited></plugin>
          </plugins></build></project>""")
        for name, parent in (("service", identity), ("independent", identity + "<relativePath/>"),
                             ("other", identity.replace("example", "different"))):
            (self.project / name).mkdir()
            self.write(name + "/pom.xml", f"<project><parent>{parent}</parent></project>")
        report = self.cli()
        self.assertEqual(report["modules"], {
            "service": {"maven:checkstyle:check": "pom.xml"}, "independent": {}, "other": {}})
        self.assertIn("maven:pmd:check", report["candidates"])
        self.assertEqual(len(report["configuration_sha256"]), 4)
        exe = self.tool("mvn", """assert os.path.basename(os.getcwd()) == 'service'
assert '--non-recursive' in sys.argv
print('--- checkstyle:3.0:check (default-cli) @ service ---')""")
        run = ("--run", "maven:checkstyle:check", "--executable", str(exe))
        self.assertEqual(self.cli(*run, "--module", "service")["status"], "command_succeeded")
        self.assertEqual(self.cli(*run, "--module", "other", expected=2)["reason"], "not_configured")

    def test_nested_modules_and_child_only_configuration(self):
        self.write("pom.xml", "<project><modules><module>./apps/</module></modules></project>")
        (self.project / "apps/one").mkdir(parents=True)
        self.write("apps/pom.xml", "<project><modules><module>one</module></modules></project>")
        self.write("apps/one/pom.xml", """<project><build><plugins>
          <plugin><artifactId>spotbugs-maven-plugin</artifactId></plugin>
          </plugins></build></project>""")
        report = self.cli()
        self.assertEqual(report["candidates"], {})
        self.assertEqual(report["status"], "detected")
        self.assertEqual(report["modules"]["apps/one"], {"maven:spotbugs:check": "apps/one/pom.xml"})

    def test_gradle_scopes_and_exact_execution(self):
        self.write("settings.gradle.kts", 'rootProject.name = "fixture"; include(\n ":apps:one", "two",\n)')
        self.write("build.gradle.kts", """plugins { checkstyle }
            subprojects { plugins.apply("java"); apply(plugin = "pmd") }
            allprojects { apply(plugin = "com.github.spotbugs") }""")
        (self.project / "apps/one").mkdir(parents=True)
        (self.project / "two").mkdir()
        self.write("two/build.gradle", "apply plugin: 'com.diffplug.spotless'")
        report = self.cli()
        self.assertNotIn("gradle:pmdMain", report["candidates"])
        self.assertIn("gradle:spotbugsMain", report["candidates"])
        self.assertNotIn("gradle:checkstyleMain", report["modules"]["two"])
        self.assertEqual(report["modules"]["two"]["gradle:spotlessCheck"], "two/build.gradle")
        self.assertIn("gradle:spotbugsTest", report["modules"]["apps/one"])
        exe = self.tool("gradle", """assert sys.argv[-1] == ':apps:one:pmdMain'
print('> Task :apps:one:pmdMain')""")
        run = ("--module", "apps/one", "--run", "gradle:pmdMain", "--executable", str(exe))
        self.assertEqual(self.cli(*run)["status"], "command_succeeded")
        self.tool("gradle", "print('> Task :two:pmdMain')")
        self.assertEqual(self.cli(*run, expected=2)["status"], "execution_unverified")
        self.tool("gradle", """print('> Task :apps:one:pmdMain')
open('settings.gradle.kts','a').write('\\n//changed')""")
        self.assertEqual(self.cli(*run, expected=2)["status"], "configuration_changed")

    def test_modules_reject_escape_links_missing_and_overflow(self):
        (self.project / "linked").symlink_to(self.project.parent)
        for name in ("../PRIVATE", "linked", "unknown", "/outside", "${dynamic}"):
            with self.subTest(name=name):
                self.write("pom.xml", f"<project><modules><module>{name}</module></modules></project>")
                self.assertEqual(self.cli(expected=2)["status"], "unverified")
        self.write("pom.xml", "<project/>")
        for item in range(65):
            (self.project / str(item)).mkdir()
        self.write("settings.gradle", "include " + ",".join(f"'{i}'" for i in range(65)))
        self.assertEqual(self.cli(expected=2)["reason"], "module_limit")
        self.write("settings.gradle", "include 'linked'")
        self.assertEqual(self.cli(expected=2)["reason"], "invalid_module_directory")
