"""Exercise the actual inline workflow scripts without Azure or artifact service calls."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "swa.yml"
BASH = shutil.which("bash")


def step_script(name):
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"      - name: {name}")
    start = lines.index("        run: |", start) + 1
    script = []
    for line in lines[start:]:
        if line.strip() and not line.startswith("          "):
            break
        script.append(line)
    return textwrap.dedent("\n".join(script))


class PrebuiltTests(unittest.TestCase):
    def setUp(self):
        if not BASH:
            self.fail("Bash is required to exercise the Linux workflow scripts.")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.root = self.workspace / ".swa-artifact.ABC123"
        self.root.mkdir()
        self.workspace_posix = subprocess.check_output(
            [BASH, "--noprofile", "--norc", "-c", "pwd"],
            cwd=self.workspace, text=True,
        ).strip()
        self.env = {
            **os.environ,
            "GITHUB_WORKSPACE": self.workspace_posix,
            "GITHUB_OUTPUT": "outputs",
            "ARTIFACT_ROOT": self.root.name,
            "ARTIFACT_NAME": "swa-deployment",
            "APP_LOCATION": "app",
            "API_LOCATION": "api",
            "MARKER_FILE": "api/deployment-environment.json",
        }

    def write(self, name, content="{}"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def stage(self):
        self.write("app/index.html", "<html></html>")
        self.write("api/host.json")
        self.write("api/.azurefunctions/functions.metadata", "[]")

    def run_step(self, name, **env):
        output = self.workspace / "outputs"
        output.unlink(missing_ok=True)
        script = self.workspace / "step.sh"
        script.write_text(step_script(name), encoding="utf-8", newline="\n")
        result = subprocess.run(
            [BASH, "--noprofile", "--norc", script.name],
            cwd=self.workspace, env={**self.env, **env},
            text=True, capture_output=True,
        )
        values = {}
        if output.exists():
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        return result, values

    def assert_failure(self, **env):
        result, values = self.run_step("Validate prebuilt paths", **env)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("::error::", result.stdout + result.stderr)
        self.assertEqual(values, {})

    def test_isolated_directory_does_not_reuse_checkout_or_previous_download(self):
        (self.workspace / "app").mkdir()
        result, first = self.run_step("Create artifact directory")
        self.assertEqual(result.returncode, 0, result.stderr)
        result, second = self.run_step("Create artifact directory")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(first["path"], second["path"])
        self.assertTrue((self.workspace / first["path"]).is_dir())
        self.assertTrue((self.workspace / second["path"]).is_dir())
        self.assertEqual(list((self.workspace / first["path"]).iterdir()), [])

    def test_artifact_name_cannot_turn_into_an_all_artifacts_download(self):
        for name in ["", " ", "\t", " deploy", "deploy ", "deploy\nother", "\u00a0", "\ufeff", "\u2000deploy"]:
            with self.subTest(name=name):
                result, paths = self.run_step("Create artifact directory", ARTIFACT_NAME=name)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error::", result.stdout)
                self.assertEqual(paths, {})
        result, paths = self.run_step("Create artifact directory", ARTIFACT_NAME="deploy output")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.workspace / paths["path"]).is_dir())

    def test_prebuilt_paths_and_markers_for_production_and_preview(self):
        self.stage()
        source_marker = self.workspace / "api" / "deployment-environment.json"
        source_marker.parent.mkdir()
        source_marker.write_text('{"environment":"source"}')
        result, paths = self.run_step("Validate prebuilt paths")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(paths["app"], f"{self.root.name}/app")
        self.assertEqual(paths["api"], f"{self.root.name}/api")
        self.assertEqual(paths["marker"], f"{self.root.name}/api/deployment-environment.json")
        for event, ref, expected in [
            ("push", "refs/heads/main", "production"),
            ("push", "refs/heads/feature/example", "preview"),
            ("pull_request", "refs/pull/42/merge", "preview"),
        ]:
            with self.subTest(event=event, ref=ref):
                result, target = self.run_step(
                    "Choose deployment target",
                    MARKER_FILE=paths["marker"], PRODUCTION_BRANCH="main",
                    GITHUB_EVENT_NAME=event, GITHUB_REF=ref, SLOT="featureexample",
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(target["environment"], expected)
                self.assertEqual(target["slot"], "" if expected == "production" else "featureexample")
                marker = json.loads((self.workspace / paths["marker"]).read_text())
                self.assertEqual(marker, {"environment": expected})
        self.assertEqual(json.loads(source_marker.read_text()), {"environment": "source"})
        self.assertTrue((self.root / "api/.azurefunctions/functions.metadata").is_file())

    def test_frontend_only_root_and_nested_marker(self):
        self.write("index.html", "app")
        for app in ["/", ".", "./"]:
            with self.subTest(app=app):
                result, paths = self.run_step(
                    "Validate prebuilt paths", APP_LOCATION=app,
                    API_LOCATION="", MARKER_FILE="config/environment.json",
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(paths["app"], self.root.name)
                self.assertEqual(paths["api"], "")
                self.assertEqual(paths["marker"], f"{self.root.name}/config/environment.json")
        result, paths = self.run_step(
            "Validate prebuilt paths", APP_LOCATION=".", API_LOCATION="", MARKER_FILE="",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(paths["marker"], "")

    def test_missing_outputs_never_use_source_checkout(self):
        self.assert_failure(ARTIFACT_ROOT="missing-artifact")
        (self.workspace / "app").mkdir()
        (self.workspace / "app/index.html").write_text("source")
        self.assert_failure()
        (self.root / "app").mkdir()
        self.assert_failure()  # An empty frontend directory is not an output.
        self.write("app/index.html")
        self.assert_failure()
        self.write("api/README.txt")  # API directory without published host.json.
        self.assert_failure()

    def test_invalid_paths_fail_before_emitting_deployment_outputs(self):
        self.stage()
        for key in ["APP_LOCATION", "API_LOCATION", "MARKER_FILE"]:
            for value in ["../app", "/tmp/app", "app/../../api", "app\nother=value", "app\rname", r"app\other"]:
                with self.subTest(key=key, value=value):
                    self.assert_failure(**{key: value})
        self.assert_failure(APP_LOCATION="")
        self.assert_failure(MARKER_FILE="outside/environment.json")
        self.assert_failure(MARKER_FILE="api")

    def test_symlink_cannot_escape_artifact(self):
        self.stage()
        outside = self.workspace / "outside"
        outside.mkdir()
        (outside / "index.html").write_text("outside")
        try:
            (self.root / "escape").symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"Creating symlinks is unavailable: {error}")
        self.assert_failure(APP_LOCATION="escape")
        self.assert_failure(MARKER_FILE="escape/environment.json")

    def test_source_marker_behavior_remains_checkout_relative(self):
        result, outputs = self.run_step(
            "Choose deployment target",
            MARKER_FILE="api/source-environment.json", PRODUCTION_BRANCH="release",
            GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/release", SLOT="ignored",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(outputs, {"environment": "production", "slot": ""})
        self.assertEqual(
            json.loads((self.workspace / "api/source-environment.json").read_text()),
            {"environment": "production"},
        )

    def test_cleanup_removes_only_the_artifact(self):
        self.stage()
        (self.workspace / "source.txt").write_text("keep")
        result, _ = self.run_step("Remove artifact directory", ARTIFACT_ROOT="..")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::", result.stdout)
        self.assertTrue(self.root.exists())
        result, _ = self.run_step("Remove artifact directory", GITHUB_WORKSPACE="")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.root.exists())
        result, _ = self.run_step("Remove artifact directory")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.root.exists())
        self.assertTrue((self.workspace / "source.txt").is_file())


if __name__ == "__main__":
    unittest.main()
