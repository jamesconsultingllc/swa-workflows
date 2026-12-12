"""Settings promotion wiring in the shared workflow: only develop -> production, only on production pushes."""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import textwrap
import unittest

from workflow_support import BASH, WORKFLOWS, run_step, step_condition, step_lines, step_with, workflow_steps

PROMOTE = "Promote approved develop settings to production"
PREREQUISITES = "Check settings promotion prerequisites"
SYNC_ACTION = "jamesconsultingllc/sync-swa-settings-action"
SYNC_ACTION_PIN = re.compile(rf"uses: {SYNC_ACTION}@([0-9a-f]{{40}}) # v\d+\.\d+\.\d+")


class ScriptCase(unittest.TestCase):
    def setUp(self):
        if not BASH:
            self.fail("Bash is required to exercise the Linux workflow scripts.")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)

    def run_script(self, name, **env):
        return run_step(self.workspace, name, {**os.environ, "GITHUB_OUTPUT": "outputs", **env})


class PromotionConfigurationTests(ScriptCase):
    DEFAULTS = {
        "PLAN": "free", "LIMIT": "0", "POLICY": "fail", "PRODUCTION_BACKEND": "", "PREVIEW_BACKEND": "",
        "BACKEND_REGION": "", "KEY_VAULT": "", "KEY_VAULT_SETTINGS": "", "SWA_NAME": "", "RESOURCE_GROUP": "",
        "STORAGE_ACCOUNT": "", "PRODUCTION_BRANCH": "main", "PROMOTE_SETTINGS": "false", "PROMOTE_KEYS": "",
        "AZURE_CLIENT_ID": "", "AZURE_TENANT_ID": "", "AZURE_SUBSCRIPTION_ID": "",
    }

    def validate(self, **env):
        return self.run_script("Validate inputs", **{**self.DEFAULTS, **env})

    def assert_refused(self, **env):
        result, outputs = self.validate(**env)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("::error::", result.stdout)
        self.assertEqual(outputs, {})
        return result.stdout + result.stderr

    def test_promotion_is_off_by_default(self):
        result, outputs = self.validate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["promote-keys"], "")

    def test_approved_names_are_normalized_to_one_exact_list(self):
        result, outputs = self.validate(
            PROMOTE_SETTINGS="true",
            PROMOTE_KEYS="  API_BASE_URL \r\n\nFEATURE.FLAG-1, THEME\r\n,NESTED:KEY",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["promote-keys"], "API_BASE_URL,FEATURE.FLAG-1,THEME,NESTED:KEY")

    def test_an_empty_allowlist_never_means_all_settings(self):
        for keys in ["", "   ", "\n\n", ",", " , \r\n"]:
            with self.subTest(keys=keys):
                self.assertIn("requires promote-setting-keys", self.assert_refused(PROMOTE_SETTINGS="true", PROMOTE_KEYS=keys))

    def test_only_exact_names_are_accepted_and_the_bad_entry_is_not_echoed(self):
        for bad in ["*", "PUBLIC_*", "A?", "[AB]", "!A", "A=value", "A B", "-A", ".A", "A;B", "$HOME", "a/b", "A'B", "A\tB", "é"]:
            with self.subTest(bad=bad):
                output = self.assert_refused(PROMOTE_SETTINGS="true", PROMOTE_KEYS=f"GOOD\n{bad}")
                self.assertIn("entry 2", output)
                self.assertNotIn(bad, output)

    def test_duplicates_are_ambiguous_even_when_case_differs(self):
        self.assertIn("more than once", self.assert_refused(PROMOTE_SETTINGS="true", PROMOTE_KEYS="API_URL\napi_url"))

    def test_keys_without_the_switch_are_refused_instead_of_silently_ignored(self):
        self.assertIn("without promote-settings: true", self.assert_refused(PROMOTE_KEYS="API_URL"))
        result, outputs = self.validate(PROMOTE_KEYS=" \n, ")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(outputs["promote-keys"], "")

    def test_develop_cannot_be_both_source_and_production_branch(self):
        self.assertIn("can't be 'develop'", self.assert_refused(
            PROMOTE_SETTINGS="true", PROMOTE_KEYS="API_URL", PRODUCTION_BRANCH="develop"))


class PromotionPrerequisiteTests(ScriptCase):
    def test_missing_azure_access_is_an_error_not_a_skip(self):
        for ready in ["false", ""]:
            with self.subTest(azure=ready):
                result, _ = self.run_script(PREREQUISITES, AZURE_READY=ready)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error::promote-settings needs", result.stdout)
        result, _ = self.run_script(PREREQUISITES, AZURE_READY="true")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class PromotionSourceProtectionTests(ScriptCase):
    """The develop environment is the promotion source; automatic cleanup must not remove it when promotion is on."""

    FAKE_AZ = textwrap.dedent('''\
        #!/usr/bin/env bash
        printf '%s\\n' "$*" >> "$AZ_LOG"
        case "$1 $2 $3" in
          "staticwebapp environment list")
            if [[ "$*" == *"--query"* ]]; then jq -r '.[].name' "$AZ_ENVIRONMENTS"; else cat "$AZ_ENVIRONMENTS"; fi ;;
          "staticwebapp environment delete" | "staticwebapp backends unlink") ;;
          *) echo "unexpected az $*" >&2; exit 2 ;;
        esac
    ''')
    MAKE_ROOM = "Make room for the preview"
    CLEANUP = "Delete the merged branch preview"

    def setUp(self):
        super().setUp()
        if not shutil.which("jq"):
            self.skipTest("jq is required to exercise the environment cleanup scripts.")
        bin_dir = self.workspace / "bin"
        bin_dir.mkdir()
        az = bin_dir / "az"
        az.write_text(self.FAKE_AZ, encoding="utf-8", newline="\n")
        az.chmod(az.stat().st_mode | stat.S_IEXEC)
        self.log = self.workspace / "az.log"
        self.env = {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"], "AZ_LOG": str(self.log),
                    "AZ_ENVIRONMENTS": str(self.workspace / "environments.json"),
                    "SWA_NAME": "swa-test", "RESOURCE_GROUP": "rg-test"}

    def run_cleanup(self, step, environments, **env):
        listed = [{"name": "default", "lastUpdatedOn": "2026-01-01T00:00:00Z"}] + [
            {"name": name, "lastUpdatedOn": updated} for name, updated in environments]
        (self.workspace / "environments.json").write_text(json.dumps(listed), encoding="utf-8")
        self.log.unlink(missing_ok=True)
        result, _ = self.run_script(step, **{**self.env, **env})
        deleted = []
        if self.log.exists():
            for line in self.log.read_text(encoding="utf-8").splitlines():
                if line.startswith("staticwebapp environment delete"):
                    deleted.append(line.split("--environment-name ")[1].split()[0])
        return result, deleted

    def make_room(self, environments, promote, **env):
        settings = {"LIMIT": "3", "POLICY": "delete-oldest", "PROTECTED": "", "SLOT": "newslot", "PR_NUMBER": "",
                    "PROMOTE_SETTINGS": promote, **env}
        return self.run_cleanup(self.MAKE_ROOM, environments, **settings)

    def merged_pull_request(self, environments, promote, branch, branch_env):
        return self.run_cleanup(
            self.CLEANUP, environments, BRANCH_ENV=branch_env, HEAD_REF=branch, PRODUCTION_BRANCH="main",
            PROMOTE_SETTINGS=promote, PLAN="free", PREVIEW_BACKEND="")

    ENVIRONMENTS = [("develop", "2020-01-01T00:00:00Z"), ("feat1", "2021-01-01T00:00:00Z"), ("feat2", "2022-01-01T00:00:00Z")]

    def test_delete_oldest_never_deletes_develop_for_any_caller(self):
        for promote in ["true", "false"]:
            with self.subTest(promote=promote):
                result, deleted = self.make_room(self.ENVIRONMENTS, promote)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(deleted, ["feat1"])

    def test_delete_oldest_fails_instead_of_deleting_develop_when_no_other_preview_is_deletable(self):
        result, deleted = self.make_room(self.ENVIRONMENTS[:2], "false", LIMIT="2", PROTECTED="feat1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("are protected", result.stdout)
        self.assertEqual(deleted, [])

    def test_a_merged_develop_branch_keeps_its_environment_for_any_caller(self):
        for promote in ["true", "false"]:
            with self.subTest(promote=promote):
                result, deleted = self.merged_pull_request(self.ENVIRONMENTS, promote, "develop", "develop")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(deleted, [])
                self.assertIn("settings promotion source", result.stdout)

    def test_merged_branch_cleanup_remains_enabled_for_other_branches(self):
        result, deleted = self.merged_pull_request(self.ENVIRONMENTS, "false", "feature/one", "feat1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((result.returncode, deleted), (0, ["feat1"]))


class PromotionWiringTests(ScriptCase):
    def swa(self):
        return (WORKFLOWS / "swa.yml").read_text(encoding="utf-8")

    def test_removed_inputs_and_reverse_or_preview_copies_are_gone_everywhere(self):
        for name in ["swa.yml", "free.yml", "standard.yml"]:
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                for removed in ["sync-settings", "sync-exclude-keys", "SYNC_SETTINGS", "two-way", "source-environment: production",
                                "overwrite: 'true'", "target-environment: ${{ steps.envname"]:
                    self.assertNotIn(removed, text)
                self.assertIn("promote-settings:", text)
                self.assertIn("promote-setting-keys:", text)

    def test_one_shared_strict_add_only_develop_to_production_action_call(self):
        self.assertEqual(self.swa().count(f"uses: {SYNC_ACTION}@"), 1)
        self.assertRegex(self.swa(), SYNC_ACTION_PIN)
        self.assertEqual(step_with(PROMOTE), {
            "swa-name": "${{ inputs.static-web-app-name }}",
            "resource-group": "${{ inputs.resource-group }}",
            "source-environment": "develop",
            "target-environment": "production",
            "direction": "one-way",
            "overwrite": "false",
            "strict": "true",
            "include-keys": "${{ steps.config.outputs.promote-keys }}",
        })

    def test_dependency_is_pinned_to_a_released_commit(self):
        match = SYNC_ACTION_PIN.search(self.swa())
        self.assertNotEqual(set(match.group(1)), {"0"}, "Pin the released sync-swa-settings-action commit before pushing.")
        self.assertNotIn("placeholder", self.swa().lower())

    def test_only_preview_key_vault_settings_are_written_outside_promotion(self):
        writers = [name for name, lines in workflow_steps() if "appsettings set" in "\n".join(lines)]
        self.assertEqual(writers, ["Set preview settings from Key Vault"])
        condition = step_condition(writers[0])
        self.assertIn("steps.target.outputs.environment == 'preview'", condition)
        self.assertIn('--environment-name "$ENV_NAME"', "\n".join(step_lines(writers[0])))

    def test_promotion_is_after_target_selection_and_login_and_before_the_production_deploy(self):
        order = [name for name, _ in workflow_steps()]
        positions = [order.index(name) for name in
                     ["Choose deployment target", PREREQUISITES, "Azure Login with OIDC", PROMOTE, "Build And Deploy"]]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(len(set(positions)), len(positions))

    def test_promotion_runs_only_for_a_production_push_never_for_previews_or_other_events(self):
        events = [
            ("push", "refs/heads/main", "production", True),
            ("push", "refs/heads/develop", "preview", False),
            ("push", "refs/heads/feature/example", "preview", False),
            ("pull_request", "refs/pull/42/merge", "preview", False),
            ("workflow_dispatch", "refs/heads/main", "preview", False),
            ("schedule", "refs/heads/main", "preview", False),
        ]
        for step in (PROMOTE, PREREQUISITES):
            condition = step_condition(step)
            self.assertRegex(condition, r"^steps\.target\.outputs\.environment == 'production' && inputs\.promote-settings$")
            for event, ref, environment, runs in events:
                with self.subTest(step=step, event=event, ref=ref):
                    result, outputs = self.run_script(
                        "Choose deployment target", PRODUCTION_BRANCH="main", MARKER_FILE="",
                        GITHUB_EVENT_NAME=event, GITHUB_REF=ref, SLOT="slot",
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(outputs["environment"], environment)
                    self.assertEqual(outputs["environment"] == "production", runs)

    def test_entry_points_forward_the_promotion_inputs_to_the_shared_workflow(self):
        for name in ["free.yml", "standard.yml"]:
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                self.assertIn("      promote-settings: ${{ inputs.promote-settings }}\n", text)
                self.assertIn("      promote-setting-keys: ${{ inputs.promote-setting-keys }}\n", text)


if __name__ == "__main__":
    unittest.main()
