"""Tests for check-run.py against tests/fixtures/run/. Run: python3 tests/test_check_run.py"""
import importlib.util
import io
import json
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "run")
spec = importlib.util.spec_from_file_location("check_run", os.path.join(HERE, "check-run.py"))
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)


def run(name, *args):
    buf = io.StringIO()
    code = cr.run([os.path.join(FIX, name), "--json", *args], stdout=buf)
    data = json.loads(buf.getvalue()) if buf.getvalue() else None
    return code, data


def failed(data):
    return sorted({c["id"] for r in data["runs"] for c in r["checks"] if c["status"] == "FAIL"})


class T(unittest.TestCase):
    def test_pass(self):
        for n in ("pass-plan.jsonl", "pass-stream.jsonl", "pass-retry.jsonl", "pass-multi.jsonl"):
            code, d = run(n)
            self.assertEqual((code, failed(d)), (0, []), n)
        self.assertEqual(run("pass-stream.jsonl")[1]["format"], "stream-json")

    def test_sidechain_ignored(self):
        self.assertEqual(run("pass-plan.jsonl")[1]["runs"][0]["agent_calls"], 2)

    def test_stop(self):
        code, d = run("pass-stop.jsonl", "--expect-stop", "--expect-line", "Allowed on this host:")
        self.assertEqual((code, d["runs"][0]["kind"]), (0, "stop"))
        self.assertEqual(run("pass-stop.jsonl", "--expect-line", "nope")[0], 1)
        self.assertEqual(run("pass-stop.jsonl", "--expect-run")[0], 1)
        self.assertEqual(run("pass-plan.jsonl", "--expect-stop")[0], 1)

    def test_fail_cases(self):
        want = {
            "fail-late-plan.jsonl": ["R12", "R3", "R4", "R5", "R6"],
            "fail-count.jsonl": ["R6"],
            "fail-model.jsonl": ["R7"],
            "fail-agent.jsonl": ["R8"],
            "fail-report-heading.jsonl": ["R9"],
            "fail-report-order.jsonl": ["R9"],
            "fail-stop-agent.jsonl": ["R1", "R12", "R3", "R4", "R5", "R6", "R9"],
            "fail-no-table.jsonl": ["R5", "R6"],
        }
        for n, ids in want.items():
            code, d = run(n)
            self.assertEqual((code, failed(d)), (1, ids), n)

    def test_fix_loop_pass(self):
        for n in ("pass-fix-loop.jsonl", "pass-message-retry.jsonl"):
            code, d = run(n)
            self.assertEqual((code, failed(d)), (0, []), n)
        rows = {r["role"]: r["rounds"] for r in run("pass-fix-loop.jsonl")[1]["runs"][0]["rows"]}
        # fixer messaged by name, reviewer by agentId from its Agent result
        self.assertEqual(rows, {"fixer": 1, "reviewer": 1})

    def test_name_beats_description(self):
        # reviewer's description says "Review fixer diff"; its Agent name must win
        code, d = run("pass-name-match.jsonl")
        self.assertEqual((code, failed(d)), (0, []))
        calls = {r["role"]: r["calls"] for r in d["runs"][0]["rows"]}
        self.assertEqual(calls, {"fixer": 1, "reviewer": 1})

    def test_fix_loop_fail(self):
        want = {
            "fail-no-baseline.jsonl": ["R12"],
            "fail-over-budget.jsonl": ["R13"],
            "fail-unknown-target.jsonl": ["R13"],
            "fail-rounds-mismatch.jsonl": ["R14"],
            "fail-no-rounds.jsonl": ["R14"],
            "fail-new-agent-for-fix.jsonl": ["R14", "R6"],
        }
        for n, ids in want.items():
            code, d = run(n)
            self.assertEqual((code, failed(d)), (1, ids), n)

    def test_stop_skips_loop_checks(self):
        st = {c["id"]: c["status"] for c in run("pass-stop.jsonl")[1]["runs"][0]["checks"]}
        self.assertEqual([st[i] for i in ("R12", "R13", "R14")], ["SKIP"] * 3)

    def test_all_flag(self):
        code, d = run("pass-multi.jsonl", "--all")
        self.assertEqual(len(d["runs"]), 2)
        self.assertEqual(code, 1)

    def test_expect_flags(self):
        self.assertEqual(run("pass-plan.jsonl", "--expect-roles", "scout,reviewer")[0], 0)
        self.assertEqual(run("pass-plan.jsonl", "--expect-roles", "scout")[0], 1)
        self.assertEqual(run("pass-stream.jsonl", "--expect-model", "haiku")[0], 0)
        self.assertEqual(run("pass-stream.jsonl", "--expect-model", "sonnet")[0], 1)

    def test_task_tool_name(self):
        code, d = run("pass-stream-task.jsonl")
        self.assertEqual((code, d["runs"][0]["agent_calls"]), (0, 1))

    def test_usage_error(self):
        self.assertEqual(cr.run([os.path.join(FIX, "missing.jsonl")]), 2)
        self.assertEqual(cr.run([]), 2)


if __name__ == "__main__":
    unittest.main()
