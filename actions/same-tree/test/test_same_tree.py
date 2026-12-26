"""Runs same-tree.sh against a fake GitHub API: python3 actions/same-tree/test/test_same_tree.py"""
import http.server
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "same-tree.sh"
REPO = "acme/app"
PUSHED, HEAD, BEFORE, TREE, OTHER = (c * 40 for c in "abcde")
SHARED = {"path": "acme/shared/.github/workflows/mac.yml@main", "sha": "f" * 40}

PULLS = f"commits/{PUSHED}/pulls?per_page=100"
SIBLINGS = "pulls?state=all&head=acme%3Afeat%2Fx&per_page=100"
EVENTS = "issues/7/events?per_page=100"
PUSHED_COMMIT = f"git/commits/{PUSHED}"
HEAD_COMMIT = f"git/commits/{HEAD}"
COMPARE = f"compare/{BEFORE}...{HEAD}?per_page=1"
RUNS = f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={HEAD}&per_page=100"
THIS_RUN = "actions/runs/900"
JOBS = "actions/runs/500/attempts/2/jobs?per_page=100"


def job(name, conclusion="success", status="completed"):
    return {"name": name, "status": status, "conclusion": conclusion}


def good():
    """The answers for a squash merge of an up to date pull request with a green run."""
    pull = {
        "number": 7, "merged_at": "2026-01-01T00:00:00Z", "merge_commit_sha": PUSHED,
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "head": {"sha": HEAD, "ref": "feat/x", "repo": {"full_name": REPO, "owner": {"login": "acme"}}},
    }
    run = {
        "id": 500, "run_number": 12, "run_attempt": 2, "event": "pull_request", "status": "completed",
        "head_sha": HEAD, "head_branch": "feat/x", "head_repository": {"full_name": REPO},
        "path": ".github/workflows/ci.yml", "referenced_workflows": [dict(SHARED)],
    }
    return {
        PULLS: [pull],
        SIBLINGS: [json.loads(json.dumps(pull))],
        EVENTS: [{"event": "merged"}, {"event": "closed"}],
        PUSHED_COMMIT: {"tree": {"sha": TREE}},
        HEAD_COMMIT: {"tree": {"sha": TREE}},
        COMPARE: {"behind_by": 0},
        RUNS: {"total_count": 1, "workflow_runs": [run]},
        THIS_RUN: {"id": 900, "referenced_workflows": [dict(SHARED)]},
        JOBS: {"total_count": 3, "jobs": [job("ci / logic"), job("ci / test"), job("ci / release", "skipped")]},
    }


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        answer = self.server.answers.get(self.path.removeprefix(f"/repos/{REPO}/"), 404)
        if self.headers.get("Authorization") != "Bearer secret-token":
            answer = 401
        code, body = (answer, {"message": "no"}) if isinstance(answer, int) else (200, answer)
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class SameTree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.api = good()
        self.event = {"before": BEFORE, "after": PUSHED, "forced": False,
                      "repository": {"default_branch": "main"}}
        self.env = {
            "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}", "no_proxy": "127.0.0.1",
            "GITHUB_REPOSITORY": REPO, "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": PUSHED, "GITHUB_RUN_ID": "900", "TOKEN": "secret-token",
            "WORKFLOW": "ci.yml", "JOBS": "ci / logic\n  ci / test \n\n", "PATH": os.environ["PATH"],
        }

    def answer(self):
        self.server.answers = self.api
        with tempfile.TemporaryDirectory() as tmp:
            event, output = pathlib.Path(tmp, "event.json"), pathlib.Path(tmp, "output")
            event.write_text(self.event if isinstance(self.event, str) else json.dumps(self.event))
            env = {**self.env, "GITHUB_EVENT_PATH": str(event), "GITHUB_OUTPUT": str(output)}
            done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn("secret-token", done.stdout + done.stderr)
            self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout)
            return output.read_text(), done.stdout

    def assert_false(self, why):
        output, line = self.answer()
        self.assertEqual(output, "tested=false\n", line)
        self.assertIn(why, line)

    @property
    def run_(self):
        return self.api[RUNS]["workflow_runs"][0]

    def test_good_case(self):
        output, line = self.answer()
        self.assertEqual(output, "tested=true\n", line)

    def test_good_case_without_a_shared_workflow(self):
        self.run_["referenced_workflows"] = self.api[THIS_RUN]["referenced_workflows"] = []
        self.assertEqual(self.answer()[0], "tested=true\n")

    def test_every_call_fails_closed(self):
        for path in good():
            for bad in (401, 403, 404, 429, 500, "", " \n", "not json", "null", "[]", "{}", "[null]"):
                with self.subTest(path=path, answer=bad):
                    self.api = good()
                    self.api[path] = bad
                    if path == EVENTS and bad == "[]":
                        continue  # an empty list is a real answer: nothing happened
                    self.assert_false("tested=false")

    def test_no_network(self):
        self.env["GITHUB_API_URL"] = "http://127.0.0.1:1"
        self.assert_false("cannot read")

    def test_odd_calls(self):
        cases = {
            "manual run": ({"GITHUB_EVENT_NAME": "workflow_dispatch"}, "not a push"),
            "pull request": ({"GITHUB_EVENT_NAME": "pull_request"}, "not a push"),
            "other branch": ({"GITHUB_REF": "refs/heads/dev"}, "default branch"),
            "tag": ({"GITHUB_REF": "refs/tags/main"}, "default branch"),
            "no token": ({"TOKEN": ""}, "token"),
            "no jobs": ({"JOBS": " \n"}, "no job"),
            "workflow path": ({"WORKFLOW": "../ci.yml"}, "file name"),
            "other commit": ({"GITHUB_SHA": OTHER}, "event"),
        }
        for name, (env, why) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.env.update(env)
                self.assert_false(why)

    def test_odd_events(self):
        for change in ({"forced": True}, {"before": "0" * 40}, {"before": None}, {"after": OTHER},
                       {"repository": {}}):
            with self.subTest(change):
                self.setUp()
                self.event.update(change)
                self.assert_false("tested=false")
        for self.event in ("not json", ""):
            self.assert_false("event")

    def test_tree_differs(self):
        self.api[HEAD_COMMIT]["tree"]["sha"] = OTHER
        self.assert_false("tree")

    def test_push_without_a_pull_request(self):
        self.api[PULLS] = []
        self.assert_false("no single merged pull request")

    def test_pull_request_does_not_fit(self):
        for change in ({"merged_at": None}, {"merge_commit_sha": OTHER},
                       {"base": {"ref": "dev", "repo": {"full_name": REPO}}},
                       {"base": {"ref": "main", "repo": {"full_name": "acme/fork"}}}):
            with self.subTest(change):
                self.setUp()
                self.api[PULLS][0].update(change)
                self.assert_false("no single merged pull request")

    def test_base_had_work_that_the_head_lacks(self):
        self.api[COMPARE]["behind_by"] = 1
        self.assert_false("up to date")

    def test_base_branch_was_changed(self):
        for event in ("base_ref_changed", "automatic_base_change_succeeded", "base_ref_force_pushed"):
            with self.subTest(event):
                self.api[EVENTS] = [{"event": event}]
                self.assert_false("base")
        self.api[EVENTS] = [{"event": "labeled"}] * 100
        self.assert_false("base")

    def test_second_pull_request_with_the_same_head(self):
        self.api[SIBLINGS].append({**self.api[SIBLINGS][0], "number": 8})
        self.assert_false("another pull request")

    def test_full_page_of_pull_requests_of_the_branch(self):
        old = {**self.api[SIBLINGS][0], "head": {"sha": OTHER}}
        self.api[SIBLINGS] += [{**old, "number": n} for n in range(100, 198)]
        self.assertEqual(self.answer()[0], "tested=true\n")
        self.api[SIBLINGS].append({**old, "number": 198})
        self.assert_false("another pull request")

    def test_run_does_not_fit(self):
        for change in ({"status": "in_progress"}, {"event": "push"}, {"head_sha": OTHER},
                       {"path": ".github/workflows/other.yml"}, {"head_branch": "other"},
                       {"head_repository": {"full_name": "acme/fork"}}):
            with self.subTest(change):
                self.setUp()
                self.run_.update(change)
                self.assert_false("run")

    def test_no_run(self):
        self.api[RUNS] = {"total_count": 0, "workflow_runs": []}
        self.assert_false("run")

    def test_newest_run_counts(self):
        newer = {**self.run_, "id": 501, "run_number": 13, "status": "in_progress"}
        self.api[RUNS]["workflow_runs"].append(newer)
        self.assert_false("finished")

    def test_job_is_not_green(self):
        for bad in (job("ci / test", "failure"), job("ci / test", "skipped"), job("ci / test", "cancelled"),
                    job("ci / test", "neutral"), job("ci / test", None, "in_progress"), job("ci / tests")):
            with self.subTest(bad):
                self.api[JOBS]["jobs"][1] = bad
                self.assert_false("ci / test")

    def test_two_jobs_with_one_name(self):
        self.api[JOBS]["jobs"].append(job("ci / test", "failure"))
        self.api[JOBS]["total_count"] = 4
        self.assert_false("ci / test")

    def test_too_many_jobs_for_one_page(self):
        self.api[JOBS]["total_count"] = 101
        self.assert_false("jobs")

    def test_shared_workflow_changed(self):
        for now in ([{**SHARED, "sha": OTHER}], [], None, [SHARED, {**SHARED, "path": "acme/x"}], [{"path": "x"}]):
            with self.subTest(now):
                self.api[THIS_RUN]["referenced_workflows"] = now
                self.assert_false("shared workflow")

    def test_shared_workflow_cannot_be_read(self):
        for refs in (None, [{"path": SHARED["path"]}], [{"path": SHARED["path"], "sha": ""}]):
            with self.subTest(refs):
                self.run_["referenced_workflows"] = self.api[THIS_RUN]["referenced_workflows"] = refs
                self.assert_false("shared workflow")


if __name__ == "__main__":
    unittest.main()
