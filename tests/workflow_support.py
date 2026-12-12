"""Helpers shared by the offline workflow tests (no YAML dependency, no network)."""

from pathlib import Path
import re
import shutil
import subprocess
import textwrap


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "swa.yml"
BASH = shutil.which("bash")

STEP_START = re.compile(r"^      - name: (.+)$")


def workflow_steps(path=WORKFLOW):
    """Return [(name, [lines])] for every step of every job, in file order."""
    steps = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = STEP_START.match(line)
        if match:
            steps.append((match.group(1), [line]))
        elif steps and (line.startswith("        ") or not line.strip() or line.startswith("      #")):
            steps[-1][1].append(line)
        elif steps and not line.startswith("      "):
            steps.append((None, []))  # Left the steps list (a new job or key); never extend the last step.
    return [(name, lines) for name, lines in steps if name]


def step_lines(name, path=WORKFLOW):
    matches = [lines for step, lines in workflow_steps(path) if step == name]
    if len(matches) != 1:
        raise LookupError(f"Expected exactly one step named {name!r}, found {len(matches)}")
    return matches[0]


def step_script(name, path=WORKFLOW):
    lines = step_lines(name, path)
    start = lines.index("        run: |") + 1
    script = []
    for line in lines[start:]:
        if line.strip() and not line.startswith("          "):
            break
        script.append(line)
    return textwrap.dedent("\n".join(script))


def step_condition(name, path=WORKFLOW):
    """The step's `if:` expression as one line (folded `>-` blocks joined), or '' when it has none."""
    lines = step_lines(name, path)
    for index, line in enumerate(lines):
        if line.startswith("        if:"):
            value = line[len("        if:"):].strip()
            if value in (">-", ">"):
                folded = []
                for follow in lines[index + 1:]:
                    if not follow.startswith("          "):
                        break
                    folded.append(follow.strip())
                value = " ".join(folded)
            return value
    return ""


def step_with(name, path=WORKFLOW):
    """The step's `with:` mapping as {input: raw value}; quotes are removed from literals."""
    lines = step_lines(name, path)
    values = {}
    start = lines.index("        with:") + 1
    for line in lines[start:]:
        if not line.startswith("          "):
            break
        key, _, value = line.strip().partition(": ")
        values[key] = value.strip("'")
    return values


def run_step(workspace, name, env):
    """Run a step's inline script with Bash in `workspace`; returns (result, parsed GITHUB_OUTPUT)."""
    output = workspace / "outputs"
    output.unlink(missing_ok=True)
    script = workspace / "step.sh"
    script.write_text(step_script(name), encoding="utf-8", newline="\n")
    result = subprocess.run(
        [BASH, "--noprofile", "--norc", script.name],
        cwd=workspace, env=env, text=True, encoding="utf-8", errors="replace", capture_output=True,
    )
    values = {}
    if output.exists():
        values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    return result, values
