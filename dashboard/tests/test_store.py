"""Tests for dashboard/store.py. Run from the repo root:
    python3 -m unittest discover dashboard/tests
Every test uses its own temp state dir; the real state dir is never touched.
"""
import importlib.util
import json
import os
import shutil
import stat
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.normpath(os.path.join(HERE, os.pardir))
FIX = os.path.join(HERE, "fixtures", "basic")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(DASH, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


store = _load("store")
col = _load("collector")


def fixture_events():
    """Events and snapshot of the basic fixture, from a real Collector pass."""
    c = col.Collector(os.path.join(FIX, "sess-basic.jsonl"))
    events = c.poll()
    return events, c.snapshot()


def put(path, text):
    with open(path, "w") as f:
        f.write(text)


def fake_run(runs_dir, run_id, size=10, **summary):
    d = os.path.join(runs_dir, run_id)
    os.makedirs(d, mode=0o700)
    with open(os.path.join(d, "events.jsonl"), "w") as f:
        f.write("x" * size)
    with open(os.path.join(d, "summary.json"), "w") as f:
        json.dump(dict({"run_id": run_id, "started": None, "ended": None, "session_id": "s", "cwd": None,
                        "agents": 0, "tokens": 0, "cost_usd": None, "errors": 0, "partial": False},
                       **summary), f)
    return d


class StoreTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dash-store-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        self.store = store.Store(self.state)


class TestStateDir(unittest.TestCase):
    def test_env_override_wins(self):
        self.assertEqual(store.default_state_dir({"AGENT_TEAM_DASHBOARD_STATE": "/x/y", "XDG_STATE_HOME": "/z"}),
                         "/x/y")

    def test_xdg(self):
        self.assertEqual(store.default_state_dir({"XDG_STATE_HOME": "/z"}), "/z/agent-team-dashboard")

    def test_home_fallback(self):
        d = store.default_state_dir({})
        self.assertTrue(d.endswith(os.path.join(".local", "state", "agent-team-dashboard")))


class TestRoundTrip(StoreTestBase):
    def test_save_then_load(self):
        events, snap = fixture_events()
        w = self.store.start_run("sess-basic", "/work/proj")
        self.assertTrue(store.valid_run_id(w.run_id))
        w.append(events)
        w.close(snap)
        loaded = self.store.load_events(w.run_id)
        self.assertEqual(len(loaded), len(events))
        self.assertEqual([e["type"] for e in loaded], [e["type"] for e in events])
        s = self.store.get_summary(w.run_id)
        self.assertEqual(s["session_id"], "sess-basic")
        self.assertEqual(s["agents"], 2)
        self.assertEqual(s["tokens"], snap["totals"]["tokens"]["total"])
        self.assertEqual(s["cost_usd"], snap["totals"]["cost_usd"])
        self.assertFalse(s["live"])
        self.assertIsNotNone(s["ended"])
        self.assertFalse(s["partial"])

    def test_replay_equals_live(self):
        """Saved (redacted) events fold to the same agents and totals as the live collector."""
        events, snap = fixture_events()
        w = self.store.start_run("sess-basic", None)
        w.append(events)
        w.close(snap)
        _, state = self.store.load_state(w.run_id)
        replay = col.to_state(state)
        self.assertEqual(replay["agents"], snap["agents"])
        self.assertEqual(replay["totals"], snap["totals"])
        self.assertEqual(replay["files"], snap["files"])
        self.assertEqual(replay["graph"], snap["graph"])

    def test_error_count_in_summary(self):
        events, snap = fixture_events()
        w = self.store.start_run("sess-basic", None)
        w.append(events)
        w.update(snap)
        self.assertEqual(w.summary["errors"], snap["totals"]["tools"]["errors"] +
                         sum(1 for a in snap["agents"] if a["id"] != "main" and a["status"] == "error"))
        self.assertGreaterEqual(w.summary["errors"], 1)

    def test_partial_flag(self):
        w = self.store.start_run("s", None, partial=True)
        self.assertTrue(self.store.get_summary(w.run_id)["partial"])
        w.close()


class TestCrash(StoreTestBase):
    def test_incremental_append_survives_without_close(self):
        events, _ = fixture_events()
        w = self.store.start_run("sess-basic", None)
        w.append(events[:5])
        # simulated crash: no close(), a different Store instance on the same dir reads what is there
        other = store.Store(self.state)
        self.assertEqual(len(other.load_events(w.run_id)), 5)
        w.append(events[5:])
        self.assertEqual(len(other.load_events(w.run_id)), len(events))
        w.close()

    def test_truncated_last_line_is_skipped(self):
        events, _ = fixture_events()
        w = self.store.start_run("sess-basic", None)
        w.append(events)
        w.close()
        p = os.path.join(self.store.runs_dir, w.run_id, "events.jsonl")
        with open(p, "ab") as f:
            f.write(b'{"type":"usage","agent":"ma')       # crash mid-write
        self.assertEqual(len(self.store.load_events(w.run_id)), len(events))

    def test_orphan_run_is_not_live(self):
        w = self.store.start_run("s", None)
        self.assertTrue(self.store.get_summary(w.run_id)["live"])
        other = store.Store(self.state)                   # e.g. after a server restart
        self.assertFalse(other.get_summary(w.run_id)["live"])
        w.close()


class TestListing(StoreTestBase):
    def test_newest_first_and_only_valid_ids(self):
        ids = ["20260101-000000-aaaaaa", "20260103-000000-bbbbbb", "20260102-000000-cccccc"]
        for i in ids:
            fake_run(self.store.runs_dir, i)
        os.makedirs(os.path.join(self.store.runs_dir, "not-a-run"))
        put(os.path.join(self.store.runs_dir, "20260104-000000-dddddd"), "")   # a file, not a dir
        got = [r["run_id"] for r in self.store.list_runs()]
        self.assertEqual(got, ["20260103-000000-bbbbbb", "20260102-000000-cccccc", "20260101-000000-aaaaaa"])

    def test_summary_shape(self):
        fake_run(self.store.runs_dir, "20260101-000000-aaaaaa")
        s = self.store.list_runs()[0]
        for k in ("run_id", "started", "ended", "session_id", "cwd", "agents", "tokens", "cost_usd",
                  "errors", "partial", "live"):
            self.assertIn(k, s)

    def test_missing_summary_still_listed_as_partial(self):
        d = os.path.join(self.store.runs_dir, "20260101-000000-aaaaaa")
        os.makedirs(d)
        s = self.store.list_runs()[0]
        self.assertTrue(s["partial"])
        self.assertEqual(self.store.load_events("20260101-000000-aaaaaa"), [])


class TestIds(StoreTestBase):
    def test_regex(self):
        for good in ("20260101-000000-abcdef", "20261231-235959-012345"):
            self.assertTrue(store.valid_run_id(good), good)
        for bad in ("", "../x", "..", "/etc/passwd", "a" * 300, "20260101-000000-ABCDEF",
                    "20260101-000000-abcde", "20260101-000000-abcdefg", "20260101-000000-abcdef\n",
                    "20260101-000000-abcdef/..", None, 5, "2026010-1000000-abcdef"):
            self.assertFalse(store.valid_run_id(bad), repr(bad))

    def test_bad_ids_rejected_everywhere(self):
        for bad in ("../x", "", "a" * 300, "/abs/path", "20260101-000000-abcdef/.."):
            for fn in (self.store.delete, self.store.load_events, self.store.get_summary):
                with self.assertRaises(store.StoreError) as cm:
                    fn(bad)
                self.assertEqual(cm.exception.status, 400, (fn, bad))

    def test_traversal_does_not_delete_outside(self):
        victim = os.path.join(self.tmp, "victim")
        os.makedirs(victim)
        with self.assertRaises(store.StoreError):
            self.store.delete("../victim")
        self.assertTrue(os.path.isdir(victim))


class TestDelete(StoreTestBase):
    def test_removes_only_target(self):
        a, b = "20260101-000000-aaaaaa", "20260102-000000-bbbbbb"
        fake_run(self.store.runs_dir, a)
        fake_run(self.store.runs_dir, b)
        self.assertEqual(self.store.delete(a), a)
        self.assertFalse(os.path.exists(os.path.join(self.store.runs_dir, a)))
        self.assertTrue(os.path.isdir(os.path.join(self.store.runs_dir, b)))
        self.assertTrue(os.path.isdir(self.store.runs_dir))

    def test_missing_is_404(self):
        with self.assertRaises(store.StoreError) as cm:
            self.store.delete("20260101-000000-aaaaaa")
        self.assertEqual(cm.exception.status, 404)

    def test_live_is_409_and_survives(self):
        w = self.store.start_run("s", None)
        with self.assertRaises(store.StoreError) as cm:
            self.store.delete(w.run_id)
        self.assertEqual(cm.exception.status, 409)
        self.assertTrue(os.path.isdir(os.path.join(self.store.runs_dir, w.run_id)))
        w.close()
        self.store.delete(w.run_id)                       # once closed it can go
        self.assertFalse(os.path.exists(os.path.join(self.store.runs_dir, w.run_id)))

    def test_symlink_refused(self):
        target = os.path.join(self.tmp, "precious")
        os.makedirs(target)
        put(os.path.join(target, "keep.txt"), "keep")
        rid = "20260101-000000-aaaaaa"
        os.symlink(target, os.path.join(self.store.runs_dir, rid))
        for fn in (self.store.delete, self.store.load_events, self.store.get_summary):
            with self.assertRaises(store.StoreError) as cm:
                fn(rid)
            self.assertEqual(cm.exception.status, 400)
        self.assertTrue(os.path.exists(os.path.join(target, "keep.txt")))
        self.assertEqual(self.store.list_runs(), [])      # listing skips it too

    def test_symlinked_events_file_not_followed(self):
        rid = "20260101-000000-aaaaaa"
        d = os.path.join(self.store.runs_dir, rid)
        os.makedirs(d)
        secret = os.path.join(self.tmp, "secret.jsonl")
        put(secret, '{"type":"usage"}\n')
        os.symlink(secret, os.path.join(d, "events.jsonl"))
        with self.assertRaises(store.StoreError):
            self.store.load_events(rid)

    def test_delete_does_not_follow_inner_symlink(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        put(os.path.join(outside, "f"), "x")
        rid = "20260101-000000-aaaaaa"
        d = fake_run(self.store.runs_dir, rid)
        os.symlink(outside, os.path.join(d, "link"))
        self.store.delete(rid)
        self.assertTrue(os.path.exists(os.path.join(outside, "f")))


class TestPrune(StoreTestBase):
    def test_by_count_keeps_newest(self):
        ids = ["2026010%d-000000-aaaaa%d" % (i, i) for i in range(1, 6)]
        for i in ids:
            fake_run(self.store.runs_dir, i)
        gone = self.store.prune(max_runs=3)
        self.assertEqual(sorted(gone), ids[:2])
        self.assertEqual([r["run_id"] for r in self.store.list_runs()], ids[:1:-1])

    def test_by_size_oldest_first(self):
        ids = ["2026010%d-000000-aaaaa%d" % (i, i) for i in range(1, 5)]
        for i in ids:
            fake_run(self.store.runs_dir, i, size=1000)
        # each run dir is about 1000 bytes + a small summary; keep room for two
        one = store._dir_size(os.path.join(self.store.runs_dir, ids[0]))
        gone = self.store.prune(max_runs=50, max_bytes=2 * one + 10)
        self.assertEqual(sorted(gone), ids[:2])

    def test_live_run_never_pruned(self):
        w = self.store.start_run("s", None)
        for i in range(1, 4):
            fake_run(self.store.runs_dir, "2099010%d-000000-aaaaa%d" % (i, i))   # newer than the live run
        gone = self.store.prune(max_runs=1)
        self.assertNotIn(w.run_id, gone)
        self.assertTrue(os.path.isdir(os.path.join(self.store.runs_dir, w.run_id)))
        w.close()

    def test_configurable_limits_used_by_close(self):
        s = store.Store(os.path.join(self.tmp, "s2"), max_runs=2)
        for i in range(1, 4):
            fake_run(s.runs_dir, "2026010%d-000000-aaaaa%d" % (i, i))
        w = s.start_run("s", None)
        w.close()
        self.assertEqual(len(s.list_runs()), 2)

    def test_ignores_foreign_entries(self):
        os.makedirs(os.path.join(self.store.runs_dir, "keepme"))
        fake_run(self.store.runs_dir, "20260101-000000-aaaaaa")
        self.store.prune(max_runs=0, max_bytes=0)
        self.assertTrue(os.path.isdir(os.path.join(self.store.runs_dir, "keepme")))


class TestModes(StoreTestBase):
    def test_modes(self):
        old = os.umask(0o022)
        try:
            st = store.Store(os.path.join(self.tmp, "m"))
            w = st.start_run("s", None)
            w.append([{"type": "file_touched", "agent": "main", "path": "a.py", "op": "read"}])
            w.update({"agents": [], "totals": {}, "run": {}})
            w.close()
        finally:
            os.umask(old)
        for d in (st.state_dir, st.runs_dir, os.path.join(st.runs_dir, w.run_id)):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700, d)
        for f in ("events.jsonl", "summary.json"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(st.runs_dir, w.run_id, f)).st_mode), 0o600, f)
        leftovers = [n for n in os.listdir(os.path.join(st.runs_dir, w.run_id)) if ".tmp" in n]
        self.assertEqual(leftovers, [])


class TestRedaction(StoreTestBase):
    def test_extra_keys_and_secrets_are_dropped(self):
        ev = {"type": "tool_started", "ts": "t", "agent": "main", "tool_use_id": "tu", "tool": "Bash",
              "label": "Bash: ls", "cmd_len": 40, "command": "cat ~/.ssh/id_rsa", "input": {"command": "x"},
              "result": "SECRET RESULT", "content": "SECRET PROMPT", "prompt": "SECRET PROMPT 2"}
        r = store.redact_event(ev)
        self.assertEqual(r["label"], "Bash: ls")
        self.assertEqual(r["cmd_len"], 40)
        blob = json.dumps(r)
        for needle in ("id_rsa", "SECRET", "command", "input", "prompt", "result"):
            self.assertNotIn(needle, blob)

    def test_full_bash_command_in_label_is_cut(self):
        r = store.redact_event({"type": "tool_started", "agent": "main", "tool": "Bash",
                                "label": "Bash: curl -H 'Authorization: token abc' http://x"})
        self.assertEqual(r["label"], "Bash")
        r = store.redact_event({"type": "tool_started", "agent": "main", "tool": "Bash", "label": "whatever --secret"})
        self.assertEqual(r["label"], "Bash")

    def test_run_command_label_redaction(self):
        ok = store.redact_event({"type": "tool_started", "agent": "main", "tool": "run_command",
                                 "label": "run_command: pytest", "cmd_len": 12})
        self.assertEqual(ok["label"], "run_command: pytest")
        self.assertEqual(ok["cmd_len"], 12)
        for bad_label, tool in (("run_command: curl -H 'Authorization: token abc' http://x", "run_command"),
                                ("whatever --secret", "run_command"),
                                ("run_command: secret args", "Other")):
            r = store.redact_event({"type": "tool_started", "agent": "main", "tool": tool, "label": bad_label})
            self.assertEqual(r["label"], "run_command")

    def test_unknown_types_and_non_dicts_dropped(self):
        self.assertIsNone(store.redact_event({"type": "tool_result", "content": "SECRET"}))
        self.assertIsNone(store.redact_event("nope"))
        self.assertIsNone(store.redact_event({"type": None}))

    def test_nested_values_and_long_strings(self):
        r = store.redact_event({"type": "agent_spawned", "agent": "t", "description": "d" * 5000,
                                "name": {"a": 1}, "model": ["x"]})
        self.assertEqual(len(r["description"]), store.MAX_STR)
        self.assertNotIn("name", r)
        self.assertNotIn("model", r)

    def test_saved_file_has_no_prompt_text(self):
        events, snap = fixture_events()
        w = self.store.start_run("sess-basic", None)
        w.append(events)
        w.close(snap)
        with open(os.path.join(self.store.runs_dir, w.run_id, "events.jsonl")) as f:
            raw = f.read()
        self.assertNotIn("SECRET PROMPT", raw)

    def test_every_key_fold_reads_is_kept(self):
        """Guard: redaction must not drop what fold() needs, or replay would differ from live."""
        events, _ = fixture_events()
        for ev in events:
            r = store.redact_event(ev)
            self.assertEqual(r, {k: v for k, v in ev.items()}, ev)


class TestNoSave(StoreTestBase):
    def test_no_save_writes_nothing(self):
        st = store.Store(os.path.join(self.tmp, "ns"), saving=False)
        self.assertIsNone(st.start_run("s", None))
        self.assertEqual(st.list_runs(), [])
        self.assertEqual(os.listdir(st.runs_dir), [])

    def test_no_save_can_still_delete_old_runs(self):
        os.makedirs(os.path.join(self.tmp, "ns", "runs"))
        fake_run(os.path.join(self.tmp, "ns", "runs"), "20260101-000000-aaaaaa")
        st = store.Store(os.path.join(self.tmp, "ns"), saving=False)
        self.assertEqual(len(st.list_runs()), 1)
        st.delete("20260101-000000-aaaaaa")
        self.assertEqual(st.list_runs(), [])


if __name__ == "__main__":
    unittest.main()
