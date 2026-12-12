"""Execute the pinned sync-swa-settings-action offline, against a fake `az`, with this workflow's inputs.

Set SYNC_SWA_SETTINGS_ACTION_DIR to a checkout of the commit pinned in swa.yml (CI does; see ci.yml). The tests
read the workflow's own `with:` values, so a wiring change is exercised against the real action script.
"""

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

from workflow_support import BASH, WORKFLOWS, step_with

ACTION_DIR = os.environ.get("SYNC_SWA_SETTINGS_ACTION_DIR")
PROMOTE = "Promote approved develop settings to production"

AZ_SHIM = textwrap.dedent('''\
    import json, os, sys
    from pathlib import Path

    state_path = Path(os.environ["AZ_SHIM_STATE"])
    state = json.loads(state_path.read_text())
    args = sys.argv[1:]

    def option(name):
        return args[args.index(name) + 1] if name in args else None

    state["calls"].append(args)
    state_path.write_text(json.dumps(state))
    environments = state["environments"]
    target = option("--environment-name") or "production"

    def fail(message, code=1):
        print("ERROR: " + message, file=sys.stderr)
        sys.exit(code)

    if args[:3] == ["staticwebapp", "environment", "list"] and "--query" not in args and option("-o") == "json":
        if "list-environments" in state["fail"]:
            fail("environment list failed")
        print(json.dumps([{"name": "default"}] + [{"name": name} for name in environments if name != "production"]))
    elif args[:3] == ["staticwebapp", "appsettings", "list"] and option("--query") == "properties":
        if "list:" + target in state["fail"]:
            fail("settings list failed")
        if target not in environments:
            fail("environment not found", 3)
        print(json.dumps(environments[target]))
    elif args[:3] == ["staticwebapp", "appsettings", "set"]:
        if "set:" + target in state["fail"]:
            fail("settings set failed")
        if target not in environments:
            fail("environment not found", 3)
        pairs = args[args.index("--setting-names") + 1:]
        for pair in pairs:
            key, _, value = pair.partition("=")
            environments[target][key] = value
        state_path.write_text(json.dumps(state))
    else:
        fail("unexpected az command: " + " ".join(args), 2)
''')


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        quote = value[0]
        return value[1:-1].replace(quote * 2, quote) if quote == "'" else value[1:-1]
    return value


def is_unsupported_step_directive(line):
    """Whether a composite-step key is unsupported by this runner, with YAML whitespace/quotes accepted."""
    return re.match(r"""^\s*(?:-\s*)?(?:if|uses|'if'|"if"|'uses'|"uses")\s*:""", line) is not None


def parse_action(path):
    """The composite action's input defaults and run steps ({env, run}); a deliberately small YAML reader.

    It does not evaluate step conditions or run `uses:` steps, so an action using either is rejected loudly
    instead of being exercised in a way the real runner wouldn't.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    inputs, steps = {}, []
    top = current = None
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if re.match(r"^\S", line):
            top = line.split(":")[0]
        elif top == "inputs":
            if match := re.match(r"^  ([\w-]+):\s*$", line):
                current = match.group(1)
                inputs[current] = ""
            elif (match := re.match(r"^    default:\s*(.*)$", line)) and current:
                inputs[current] = unquote(match.group(1))
        elif top == "runs":
            if re.match(r"^\s*-", line):
                if not re.match(r"^    - name\s*:", line):
                    raise AssertionError(f"The contract harness only emulates block-style named composite steps: {line.strip()}")
                steps.append({"env": {}, "run": ""})
            if is_unsupported_step_directive(line):
                raise AssertionError(f"The contract harness does not emulate composite step conditions or uses: steps: {line.strip()}")
            if line.startswith("      env:"):
                while index < len(lines) and re.match(r"^        (#|[\w]+:)", lines[index]):
                    if match := re.match(r"^        (\w+):\s*(.*)$", lines[index]):
                        steps[-1]["env"][match.group(1)] = unquote(match.group(2))
                    index += 1
            elif line.startswith("      run: |"):
                body = []
                while index < len(lines) and (not lines[index].strip() or lines[index].startswith("        ")):
                    body.append(lines[index])
                    index += 1
                steps[-1]["run"] = textwrap.dedent("\n".join(body)) + "\n"
            elif match := re.match(r"^      run: (\S.*)$", line):
                steps[-1]["run"] = match.group(1) + "\n"
    return inputs, [step for step in steps if step["run"]]


def call_environment(call):
    return call[call.index("--environment-name") + 1] if "--environment-name" in call else "production"


class Outcome:
    def __init__(self, returncode, text, outputs, state):
        self.returncode, self.text, self.outputs, self.state = returncode, text, outputs, state
        self.settings = state["environments"]
        self.calls = state["calls"]
        self.sets = [call for call in self.calls if call[:3] == ["staticwebapp", "appsettings", "set"]]

    def set_environments(self):
        return [call_environment(call) for call in self.sets]


@unittest.skipUnless(ACTION_DIR, "Set SYNC_SWA_SETTINGS_ACTION_DIR to a checkout of the pinned sync-swa-settings-action.")
class PinnedActionContractTests(unittest.TestCase):
    SWA, GROUP = "swa-test", "rg-test"

    def setUp(self):
        self.assertTrue(BASH, "Bash is required.")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        (self.work / "az.py").write_text(AZ_SHIM, encoding="utf-8")
        az = self.bin / "az"
        az.write_text('#!/usr/bin/env bash\nexec "$AZ_SHIM_PYTHON" "$AZ_SHIM_SCRIPT" "$@"\n', encoding="utf-8", newline="\n")
        az.chmod(az.stat().st_mode | stat.S_IEXEC)
        self.inputs, self.steps = parse_action(Path(ACTION_DIR) / "action.yml")

    def test_action_parser_rejects_all_valid_if_and_uses_key_spellings(self):
        for directive in ["if: false", "if : false", "'if': false", '"if" : false',
                          "uses: example/action@v1", "uses : example/action@v1", "'uses': example/action@v1"]:
            with self.subTest(directive=directive):
                fixture = self.work / "action.yml"
                fixture.write_text(
                    "name: test\nruns:\n  using: composite\n  steps:\n    - name: step\n"
                    f"      {directive}\n      run: echo step\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(AssertionError, "does not emulate"):
                    parse_action(fixture)

    def test_action_parser_rejects_flow_style_steps_it_cannot_execute(self):
        for flow_step in [
            "- {uses: example/action@v1}",
            "- {if: false, run: echo step}",
            "-\n      {uses: example/action@v1}",
            "-\n      {if: false, run: echo step}",
            "- # checkout\n      {uses: example/action@v1}",
        ]:
            with self.subTest(flow_step=flow_step):
                fixture = self.work / "action.yml"
                fixture.write_text(
                    "name: test\nruns:\n  using: composite\n  steps:\n"
                    f"    {flow_step.replace(chr(10), chr(10) + '    ')}\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(AssertionError, "block-style named composite steps"):
                    parse_action(fixture)

    def action_inputs(self, keys, **override):
        """The action's inputs exactly as swa.yml's promotion step passes them."""
        context = {
            "inputs.static-web-app-name": self.SWA,
            "inputs.resource-group": self.GROUP,
            "steps.config.outputs.promote-keys": ",".join(keys),
        }
        values = {}
        for name, raw in step_with(PROMOTE).items():
            expression = re.fullmatch(r"\$\{\{ (.+) \}\}", raw)
            values[name] = context[expression.group(1)] if expression else raw
        return {**values, **override}

    def promote(self, production, develop, keys, *, slots=None, fail=(), **override):
        environments = {"production": production, **({"develop": develop} if develop is not None else {}), **(slots or {})}
        state_path = self.work / "state.json"
        state_path.write_text(json.dumps({"environments": environments, "calls": [], "fail": list(fail)}))
        inputs = {**self.inputs, **self.action_inputs(keys, **override)}
        env = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "AZ_SHIM_PYTHON": sys.executable, "AZ_SHIM_SCRIPT": str(self.work / "az.py"), "AZ_SHIM_STATE": str(state_path),
            "GITHUB_OUTPUT": "outputs", "GITHUB_ACTION_PATH": Path(ACTION_DIR).resolve().as_posix(),
        }
        output = self.work / "outputs"
        output.unlink(missing_ok=True)
        returncode, text = 0, ""
        for number, step in enumerate(self.steps):
            for name, value in step["env"].items():
                expression = re.fullmatch(r"\$\{\{ inputs\.([\w-]+) \}\}", value)
                env[name] = inputs[expression.group(1)] if expression else value
            script = self.work / f"step{number}.sh"
            script.write_text(step["run"], encoding="utf-8", newline="\n")
            result = subprocess.run([BASH, "--noprofile", "--norc", script.name], cwd=self.work, env=env,
                                    text=True, encoding="utf-8", errors="replace", capture_output=True)
            returncode, text = result.returncode, text + result.stdout + result.stderr
            if returncode != 0:
                break
        outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines()) if output.exists() else {}
        return Outcome(returncode, text, outputs, json.loads(state_path.read_text()))

    def assert_refused(self, outcome, *values):
        self.assertNotEqual(outcome.returncode, 0, outcome.text)
        self.assertEqual(outcome.sets, [], "Nothing may be written when promotion is refused")
        self.assertNotEqual(outcome.outputs.get("synced"), "true")
        for value in values:
            self.assertNotIn(value, outcome.text)

    def test_adds_only_approved_missing_keys_to_production_and_never_writes_anywhere_else(self):
        production = {"PROD_ONLY": "prod-only-value", "EXISTING": "prod-existing", "EMPTY": ""}
        develop = {"API_URL": "https://dev.example", "PUBLIC_KEY_ID": "dev-key-id", "UNAPPROVED": "dev-unapproved",
                   "API_SECRET": "dev-secret-value", "EXISTING": "dev-existing", "EMPTY": "dev-filled", "PROD_ONLY": "dev-other"}
        preview = {"FEATURE": "preview-value"}
        outcome = self.promote(production, develop, ["API_URL", "PUBLIC_KEY_ID", "EXISTING", "EMPTY"], slots={"featurex": preview})
        self.assertEqual(outcome.returncode, 0, outcome.text)
        self.assertEqual(outcome.settings["production"], {**production, "API_URL": "https://dev.example", "PUBLIC_KEY_ID": "dev-key-id"})
        self.assertEqual(outcome.settings["develop"], develop)
        self.assertEqual(outcome.settings["featurex"], preview)
        self.assertEqual(outcome.set_environments(), ["production"])
        for value in [*develop.values(), *production.values(), *preview.values()]:
            if value:
                self.assertNotIn(value, outcome.text)
        self.assertEqual(outcome.outputs.get("synced"), "true")

    def test_existing_production_values_including_empty_ones_are_preserved(self):
        production = {"EMPTY": "", "DIFFERENT": "prod-value", "BLANK": ""}
        develop = {"EMPTY": "dev-filled", "DIFFERENT": "dev-value", "BLANK": "dev-also-filled"}
        outcome = self.promote(production, develop, ["EMPTY", "DIFFERENT", "BLANK"])
        self.assertEqual(outcome.returncode, 0, outcome.text)
        self.assertEqual(outcome.settings["production"], production)
        self.assertEqual(outcome.sets, [])
        self.assertNotEqual(outcome.outputs.get("synced"), "true")

    def test_a_missing_develop_environment_refuses_even_when_a_lookalike_exists(self):
        for slots in [{}, {"developfoo": {"API_URL": "lookalike-value"}}, {"develop-2": {"API_URL": "lookalike-value"}}]:
            with self.subTest(slots=list(slots)):
                outcome = self.promote({"EXISTING": "prod-existing"}, None, ["API_URL"], slots=slots)
                self.assert_refused(outcome, "lookalike-value", "prod-existing")
                self.assertEqual(outcome.settings["production"], {"EXISTING": "prod-existing"})

    def test_an_approved_key_absent_from_develop_refuses_everything(self):
        outcome = self.promote({}, {"API_URL": "https://dev.example"}, ["API_URL", "MISSING_KEY"])
        self.assert_refused(outcome, "https://dev.example")

    def test_an_empty_develop_value_that_would_be_added_refuses_everything(self):
        outcome = self.promote({}, {"API_URL": "https://dev.example", "EMPTY_KEY": ""}, ["API_URL", "EMPTY_KEY"])
        self.assert_refused(outcome, "https://dev.example")

    def test_an_empty_develop_value_for_a_key_production_already_has_is_not_an_error(self):
        outcome = self.promote({"EMPTY_KEY": "prod-value"}, {"EMPTY_KEY": ""}, ["EMPTY_KEY"])
        self.assertEqual(outcome.returncode, 0, outcome.text)
        self.assertEqual(outcome.settings["production"], {"EMPTY_KEY": "prod-value"})

    def test_key_vault_references_refuse_everything(self):
        for key, value in [("VAULT_REF", "@Microsoft.KeyVault(SecretUri=https://vault.example/secrets/s)"),
                           ("MIXED_CASE_REF", "@microsoft.keyvault(secreturi=https://vault.example/secrets/s)")]:
            with self.subTest(key=key):
                outcome = self.promote({}, {"API_URL": "https://dev.example", key: value}, ["API_URL", key])
                self.assert_refused(outcome, "https://dev.example", value)

    def test_development_only_names_refuse_everything(self):
        # The shared action's pre-existing dev-only safeguard; drop this test if that contract is ever relaxed.
        outcome = self.promote({}, {"API_URL": "https://dev.example", "DEVELOPMENT_MODE": "dev-only-value"},
                               ["API_URL", "DEVELOPMENT_MODE"])
        self.assert_refused(outcome, "https://dev.example", "dev-only-value")

    def test_every_read_and_write_failure_is_an_error_with_no_partial_success(self):
        develop = {"API_URL": "https://dev.example"}
        for failing in ["list-environments", "list:production", "list:develop", "set:production"]:
            with self.subTest(failing=failing):
                outcome = self.promote({"EXISTING": "prod-existing"}, develop, ["API_URL"], fail=[failing])
                if failing == "list-environments":
                    made = any(call[:3] == ["staticwebapp", "environment", "list"] for call in outcome.calls)
                else:
                    kind, _, environment = failing.partition(":")
                    made = any(call[:3] == ["staticwebapp", "appsettings", kind] and call_environment(call) == environment
                               for call in outcome.calls)
                    self.assertTrue(made, f"The action never made the {failing} call it needs")
                if made:
                    self.assertNotEqual(outcome.returncode, 0, outcome.text)
                self.assertNotEqual(outcome.outputs.get("synced"), "true")
                self.assertNotIn("https://dev.example", outcome.text)
                self.assertEqual(outcome.settings["production"], {"EXISTING": "prod-existing"})

    def test_the_action_itself_rejects_an_empty_allowlist_a_reverse_or_overwriting_request(self):
        develop, production = {"API_URL": "https://dev.example"}, {"API_URL": "prod-value"}
        cases = {"empty allowlist": {"include-keys": ""}, "two-way": {"direction": "two-way"}, "overwrite": {"overwrite": "true"},
                 "glob in allowlist": {"include-keys": "API_*"}}
        for label, override in cases.items():
            with self.subTest(case=label):
                outcome = self.promote(production, develop, ["API_URL"], **override)
                self.assert_refused(outcome, "https://dev.example", "prod-value")
                self.assertEqual(outcome.settings["develop"], develop)
                self.assertEqual(outcome.settings["production"], production)

    def test_every_az_call_names_the_configured_static_web_app(self):
        outcome = self.promote({}, {"API_URL": "https://dev.example"}, ["API_URL"])
        self.assertEqual(outcome.returncode, 0, outcome.text)
        for call in outcome.calls:
            self.assertEqual(call[call.index("--name") + 1], self.SWA)
            self.assertEqual(call[call.index("--resource-group") + 1], self.GROUP)


if __name__ == "__main__":
    unittest.main()
