"""Works out which jobs and steps of macos-app-ci.yml run, from its own `if` expressions.

  python3 actions/same-tree/test/test_mac_ci_ifs.py            the test
  python3 actions/same-tree/test/test_mac_ci_ifs.py --table    the table, as markdown
OLD_WORKFLOW=<file> also compares every call without tested: true with that older file.
Needs PyYAML.
"""
import functools
import itertools
import json
import os
import pathlib
import re
import sys
import unittest

import yaml

WORKFLOW = pathlib.Path(__file__).resolve().parents[3] / ".github/workflows/macos-app-ci.yml"
TOKEN = re.compile(r"\s*(?:('(?:[^']|'')*')|(&&|\|\||==|!=|!|\(|\)|,)|([A-Za-z_][\w.-]*))")
OPERATORS = {"&&": " and ", "||": " or ", "!": " not "}
STATUS = re.compile(r"\b(success|failure|always|cancelled)\(\)")
# job ids and step names, in the order of the file
TEST_STEPS = ["actions/checkout@v5", "Pre-test checks", "Test", "Quit the test host"]
RELEASE_STEPS = ["Fresh checkout for the Release build", "Pre-build command", "Release build"]


class Text(str):
    """GitHub compares text without looking at case."""
    __hash__ = str.__hash__

    def __eq__(self, other):
        return str(self).lower() == str(other).lower()

    def __ne__(self, other):
        return not self == other


def evaluate(source, values, status="success"):
    """One GitHub expression. A name that is not in values is empty, as on GitHub."""
    source = str(source).strip()
    if source.startswith("${{"):
        assert source.endswith("}}") and source.count("${{") == 1, source
        source = source[3:-2].strip()
    functions = {
        "success": lambda: status == "success", "failure": lambda: status == "failure",
        "cancelled": lambda: status == "cancelled", "always": lambda: True,
        "format": lambda text, *a: Text(re.sub(r"\{(\d)\}", lambda m: a[int(m[1])], text)),
        "contains": lambda text, part: part.lower() in text.lower(), "fromJSON": json.loads,
    }
    python, at = "", 0
    while at < len(source):
        match = TOKEN.match(source, at)
        assert match, f"cannot read: {source[at:]}"
        at = match.end()
        text, operator, name = match.groups()
        if text:
            python += f"Text({text[1:-1].replace(chr(39) * 2, chr(39))!r})"
        elif operator:
            python += OPERATORS.get(operator, operator)
        else:
            python += name if name in functions else f"value({name!r})"
    scope = {**functions, "Text": Text, "value": lambda name: Text(values.get(name, ""))}
    return eval(python, {"__builtins__": {}}, scope)  # the source is our own workflow file


@functools.lru_cache
def load(file):
    return yaml.safe_load(file.read_text())


def runs(condition, values, status):
    """An `if` with no status function only holds after success."""
    condition = str("success()" if condition is None else condition)
    return (bool(STATUS.search(condition)) or status == "success") and bool(evaluate(condition, values, status))


def simulate(event, branch, failing=(), detect="true", file=WORKFLOW, seen="success", **inputs):
    """Returns {job: [steps that run]}. failing names steps of the job test that go red.

    seen is the state a job of the called workflow starts from: "failure" is the case where
    GitHub counts a skipped or red need of the caller against it."""
    workflow = load(file)
    values = {f"inputs.{name}": str(spec.get("default", "")) for name, spec in
              workflow[True]["workflow_call"]["inputs"].items()}
    assert file != WORKFLOW or all(f"inputs.{name}" in values for name in inputs), inputs
    values |= {f"inputs.{name}": value for name, value in inputs.items()}
    values |= {"github.event_name": event, "github.ref": f"refs/heads/{branch}",
               "github.event.repository.default_branch": "main"}
    out = {}
    for name, job in workflow["jobs"].items():
        if not runs(job.get("if"), values, seen):
            if name == "detect":
                values["needs.detect.result"] = "skipped"
            continue
        out[name] = steps = []
        if name == "detect":
            values |= {"needs.detect.result": "failure" if detect == "broken" else "success",
                       "needs.detect.outputs.run": "" if detect == "broken" else detect}
        local = dict(values)
        for key, value in job.get("env", {}).items():
            value = evaluate(value, values)
            local[f"env.{key}"] = str(value).lower() if isinstance(value, bool) else value
        status = "success"
        for step in job["steps"]:
            title = step.get("name") or step["uses"]
            outcome = "skipped"
            if runs(step.get("if"), local, status):
                steps.append(title)
                outcome = "failure" if name == "test" and title in failing else "success"
                status = "failure" if outcome == "failure" else status
            if "id" in step:
                local[f"steps.{step['id']}.outcome"] = outcome
    return out


EVENTS = [("pull_request", "7/merge"), ("push", "main"), ("push", "dev"),
          ("workflow_dispatch", "main"), ("workflow_dispatch", "dev")]
SCHEMES = {"none": {}, "logic": {"logic_scheme": "L"}, "screen": {"screen_scheme": "S"},
           "old test_scheme": {"test_scheme": "S"}, "logic and screen": {"logic_scheme": "L", "screen_scheme": "S"}}
COMMANDS = {"pre_test_command": "true", "pre_build_command": "true"}
CASES = list(itertools.product(EVENTS, SCHEMES, ("", "R")))


class Ifs(unittest.TestCase):
    def test_every_case(self):
        """The rule in plain words, written apart from the workflow, against its expressions."""
        for (event, branch), schemes, release in CASES:
            for tested in ("", "false", "yes", "true"):
                with self.subTest(event=event, branch=branch, schemes=schemes, release=release, tested=tested):
                    ran = simulate(event, branch, tested=tested, release_scheme=release, **SCHEMES[schemes], **COMMANDS)
                    screen = schemes not in ("none", "logic")
                    skips = tested == "true" and event == "push"
                    builds = bool(release) and event != "pull_request" and branch == "main"
                    want = {}
                    if "logic" in schemes and not skips:
                        want["logic"] = TEST_STEPS[:3]
                    steps = ([] if skips else TEST_STEPS) + (RELEASE_STEPS if builds else [])
                    if screen and steps:
                        want["test"] = steps
                    if builds and not screen:
                        want["release"] = [TEST_STEPS[0], *RELEASE_STEPS[1:]]
                    self.assertEqual(ran, want)

    def test_without_tested_nothing_changed(self):
        if "OLD_WORKFLOW" not in os.environ:
            self.skipTest("OLD_WORKFLOW is not set")
        old = pathlib.Path(os.environ["OLD_WORKFLOW"])
        for (event, branch), schemes, release in CASES:
            for paths, detect, failing in itertools.product(("", "App/"), ("true", "false", "broken"),
                                                            ((), ("Test",), ("Pre-test checks",), ("Pre-build command",))):
                call = dict(release_scheme=release, ui_paths=paths, **SCHEMES[schemes], **COMMANDS)
                before = simulate(event, branch, failing, detect, old, **call)
                for tested in ({}, {"tested": ""}, {"tested": "false"}, {"tested": "yes"}):
                    self.assertEqual(simulate(event, branch, failing, detect, **call, **tested), before)

    def test_skipped_or_red_seen_stops_nothing(self):
        for (event, branch), schemes, release in CASES:
            for tested in ("", "true"):
                call = dict(tested=tested, release_scheme=release, **SCHEMES[schemes])
                with self.subTest(event=event, branch=branch, **call):
                    self.assertEqual(simulate(event, branch, seen="failure", **call), simulate(event, branch, **call))
                    self.assertEqual(simulate(event, branch, seen="cancelled", **call), {})

    def test_a_red_test_still_builds_release(self):
        ran = simulate("push", "main", failing=["Test"], screen_scheme="S", release_scheme="R")
        self.assertIn("Release build", ran["test"])

    def test_screen_job_of_a_pull_request_follows_ui_paths(self):
        for detect, there in (("true", True), ("false", False), ("broken", True)):
            ran = simulate("pull_request", "7/merge", detect=detect, screen_scheme="S", ui_paths="App/")
            self.assertEqual("test" in ran, there, detect)

    def test_runner_of_detect(self):
        runner = load(WORKFLOW)["jobs"]["detect"]["runs-on"]
        mac, linux = '["self-hosted", "macos-build"]', '["self-hosted", "pr-shared"]'
        for name, want in (("", mac), (linux, linux)):
            values = {"inputs.detect_runner": name, "inputs.build_runner": mac}
            self.assertEqual(evaluate(runner, values), json.loads(want))


def table():
    print("| Event | tested | Schemes | Release scheme | Jobs and steps that run |\n|---|---|---|---|---|")
    for (event, branch), schemes, release in CASES:
        if schemes in ("none", "old test_scheme") or branch == "dev":
            continue
        for tested in ("", "true"):
            ran = simulate(event, branch, tested=tested, release_scheme=release, **SCHEMES[schemes])
            jobs = [f"`{job}`: " + ", ".join(s for s in steps if s in ("Test", "Release build")) for job, steps in ran.items()]
            where = "pull request" if event == "pull_request" else f"{event} on {branch}"
            print(f"| {where} | {tested or 'empty'} | {schemes} | {'yes' if release else 'no'} | {'; '.join(jobs) or 'none'} |")


if __name__ == "__main__":
    table() if "--table" in sys.argv else unittest.main()
