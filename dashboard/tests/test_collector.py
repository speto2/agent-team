"""Tests for dashboard/collector.py. Run from the repo root:
    python3 -m unittest discover dashboard/tests
"""
import glob
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "basic")
AGY_FIX = os.path.join(HERE, "fixtures", "agy")
spec = importlib.util.spec_from_file_location("collector", os.path.join(HERE, os.pardir, "collector.py"))
col = importlib.util.module_from_spec(spec)
spec.loader.exec_module(col)

SID = "sess-t"
CWD = "/work/proj"
OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def ts(n):
    return "2026-01-01T10:%02d:%02dZ" % (n // 60, n % 60)


def usage(i=0, o=0, cr=0, w5=0, w1=0, **kw):
    u = {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": cr,
         "cache_creation_input_tokens": w5 + w1,
         "cache_creation": {"ephemeral_5m_input_tokens": w5, "ephemeral_1h_input_tokens": w1}}
    u.update(kw)
    return u


def line(typ, n, agent=None, **kw):
    o = {"type": typ, "uuid": "u%d" % n, "timestamp": ts(n), "sessionId": SID, "cwd": CWD}
    if agent:
        o.update({"isSidechain": True, "agentId": agent})
    o.update(kw)
    return o


def asst(n, mid, blocks, u=None, model=OPUS, agent=None):
    return line("assistant", n, agent, message={
        "id": mid, "role": "assistant", "model": model, "content": blocks,
        "usage": u if u is not None else usage(1, 1)})


def tool_use(tid, name, inp=None):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp or {}}


def result(n, tid, err=None, agent=None, tur=None, **kw):
    b = {"type": "tool_result", "tool_use_id": tid, "content": "BODY-NEVER-STORED"}
    if err is not None:
        b["is_error"] = err
    o = line("user", n, agent, message={"role": "user", "content": [b]}, **kw)
    if tur is not None:
        o["toolUseResult"] = tur
    return o


def agent_use(n, tid, desc="d", model=OPUS, agent=None, mid=None, **inp):
    inp.setdefault("description", desc)
    inp.setdefault("subagent_type", "worker")
    inp.setdefault("prompt", "PROMPT-NEVER-STORED")
    return asst(n, mid or "m_" + tid, [tool_use(tid, "Agent", inp)], model=model, agent=agent)


class Sess:
    """A temp session on disk: <tmp>/<SID>.jsonl and <tmp>/<SID>/subagents/."""

    def __init__(self, test):
        self.dir = tempfile.mkdtemp(prefix="dash-test-")
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.main = os.path.join(self.dir, SID + ".jsonl")
        self.subdir = os.path.join(self.dir, SID, "subagents")

    def put(self, path, *lines, raw=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab") as f:
            for ln in lines:
                f.write((ln if isinstance(ln, str) else json.dumps(ln)).encode("utf-8") + b"\n")
            if raw:
                f.write(raw)

    def add(self, *lines, **kw):
        self.put(self.main, *lines, **kw)

    def sub(self, aid, *lines, meta=None, **kw):
        p = os.path.join(self.subdir, "agent-%s.jsonl" % aid)
        self.put(p, *lines, **kw)
        if meta is not None:
            self.meta(aid, meta)

    def meta(self, aid, meta):
        os.makedirs(self.subdir, exist_ok=True)
        with open(os.path.join(self.subdir, "agent-%s.meta.json" % aid), "w") as f:
            json.dump(meta, f)


def agent(snap, key):
    for a in snap["agents"]:
        if a["id"] == key:
            return a
    raise KeyError(key)


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Sess(self)
        self.clock = Clock()

    def coll(self, **kw):
        kw.setdefault("clock", self.clock)
        self.c = col.Collector(self.s.main, **kw)
        return self.c


class BasicFixture(Base):
    def setUp(self):
        super().setUp()
        self.c = col.Collector(os.path.join(FIX, "sess-basic.jsonl"), clock=self.clock)
        self.events = self.c.poll()
        self.snap = self.c.snapshot()

    def test_agents_and_graph(self):
        ids = [a["id"] for a in self.snap["agents"]]
        self.assertEqual(ids, ["main", "tu_agent1", "tu_nested"])
        a1, a2 = agent(self.snap, "tu_agent1"), agent(self.snap, "tu_nested")
        self.assertEqual((a1["parent"], a1["depth"], a1["name"], a1["status"]), ("main", 1, "rev", "done"))
        self.assertEqual((a2["parent"], a2["depth"], a2["status"]), ("tu_agent1", 2, "done"))
        self.assertEqual(a1["agent_id"], "a1")
        self.assertEqual(sorted((e["from"], e["to"]) for e in self.snap["graph"]["edges"]),
                         [("main", "tu_agent1"), ("tu_agent1", "tu_nested")])
        self.assertEqual(len(self.snap["graph"]["nodes"]), 3)

    def test_started_at_is_first_timestamped_activity(self):
        a1 = agent(self.snap, "tu_agent1")
        self.assertEqual((a1["spawned_at"], a1["started_at"]), (ts(7), ts(12)))
        self.assertEqual(agent(self.snap, "tu_nested")["started_at"], ts(14 + 3))   # usage of msg_n1
        self.assertGreater(a1["elapsed_s"], 0)

    def test_tokens_deduped_and_foreign_ignored(self):
        t = self.snap["totals"]["tokens"]
        # main 130 + a1 70 + advisor 1000 + a2 5
        self.assertEqual(t["input"], 130 + 70 + 1000 + 5)
        self.assertEqual(t["output"], 65 + 35 + 100 + 2)
        self.assertEqual(t["cache_read"], 3500 + 100)
        self.assertEqual((t["cache_write_5m"], t["cache_write_1h"]), (300, 200))
        main = agent(self.snap, "main")["tokens"]
        self.assertEqual((main["input"], main["output"]), (130, 65))
        self.assertEqual(self.snap["counters"]["foreign_lines"], 1)

    def test_counters(self):
        c = self.snap["counters"]
        self.assertEqual(c["unknown_lines"], 1)
        self.assertEqual(c["malformed_lines"], 1)
        self.assertEqual(c["files"], 3)

    def test_tools_and_files(self):
        main = agent(self.snap, "main")
        self.assertEqual(main["tools"]["started"], 3)       # Read, Bash, Agent
        self.assertEqual(main["tools"]["errors"], 1)        # Bash
        files = {f["path"]: f for f in self.snap["files"]}
        self.assertEqual(sorted(files), ["b.py", "src/a.py"])
        self.assertEqual(files["src/a.py"]["reads"], 1)
        self.assertEqual(files["b.py"]["edits"], 1)

    def test_nothing_sensitive_stored(self):
        blob = json.dumps(self.snap) + json.dumps(self.events)
        for bad in ("SECRET", "output body", "status --short", "secret2", "copied from old"):
            self.assertNotIn(bad, blob)
        starts = [e for e in self.events if e["type"] == "tool_started" and e["tool"] == "Bash"]
        self.assertEqual(starts[0]["label"], "Bash: git")
        self.assertEqual(starts[0]["cmd_len"], len("git status --short"))

    def test_cost_per_message(self):
        main = agent(self.snap, "main")
        want = (100 * 4 + 50 * 20 + 1000 * .2 + 200 * 5          # msg_m1
                + 10 * 4 + 5 * 20 + 2000 * .2                    # msg_m2 (once, deduped)
                + 20 * 4 + 10 * 20 + 500 * .2 + 100 * 5 + 200 * 8) / 1e6   # msg_m3
        self.assertAlmostEqual(main["cost_usd"], want, places=9)
        self.assertFalse(self.snap["totals"]["cost_partial"])

    def test_replay_equals_live(self):
        replay = col.to_state(col.state_from_events(self.events, session_id="sess-basic"))
        live = col.to_state(self.c.state)
        for k in ("agents", "graph", "files", "totals", "run"):
            self.assertEqual(replay[k], live[k], k)

    def test_snapshot_shape(self):
        self.assertEqual(set(self.snap), {"schema", "session_id", "run", "agents", "graph", "files",
                                          "totals", "counters"})
        self.assertEqual(set(self.snap["run"]), {"status", "started", "last_event", "ended"})
        self.assertEqual(set(agent(self.snap, "main")), {
            "id", "agent_id", "parent", "depth", "name", "agent_type", "description", "model", "status",
            "current_action", "spawned_at", "started_at", "finished_at", "last_ts", "elapsed_s",
            "messages", "turns", "activity", "loop", "tools", "tokens", "cost_usd", "files"})
        json.dumps(self.snap)   # must be JSON-serialisable


def _ts(i, ev):
    return dict(ev, ts=ts(i))


def _calls(spec, agent="main"):
    """Events for a list of (label, cmd_len, is_error) tool calls of one agent."""
    out = []
    for i, (label, cl, err) in enumerate(spec):
        tid = "%s-t%d" % (agent, i)
        tool = label.split(":")[0]
        started = {"type": "tool_started", "agent": agent, "tool_use_id": tid, "tool": tool, "label": label}
        if cl is not None:
            started["cmd_len"] = cl
        out += [_ts(i * 2 + 1, started), _ts(i * 2 + 2, {"type": "tool_finished", "agent": agent,
                                                          "tool_use_id": tid, "is_error": err})]
    return out


IDLE = {"type": "agent_started", "agent": "main", "ts": ts(1)}


def _snap_agent(events, key="main"):
    return agent(col.to_state(col.state_from_events(events)), key)


class TurnsActivityLoop(unittest.TestCase):
    def test_turns_counts_non_advisor_messages(self):
        base = {"type": "usage", "agent": "main", "model": OPUS, "input": 1, "output": 1, "cache_read": 0,
                "cache_write_5m": 0, "cache_write_1h": 0}
        evs = [_ts(1, dict(base, msg_id="a")), _ts(2, dict(base, msg_id="b")),
               _ts(3, dict(base, msg_id="c", advisor=True))]
        snap = col.to_state(col.state_from_events(evs))
        a = agent(snap, "main")
        self.assertEqual((a["turns"], a["messages"]), (2, 2))
        self.assertEqual(snap["graph"]["nodes"][0]["turns"], 2)
        self.assertEqual(_snap_agent([IDLE])["turns"], 0)

    def test_activity_open_tool_then_last_tool_then_description(self):
        spawn = _ts(1, {"type": "agent_spawned", "agent": "sub", "parent": "main", "depth": 1,
                        "description": "D" * 80})
        a = _snap_agent([spawn], "sub")
        self.assertEqual(a["activity"], "D" * 60)                    # no tool yet: description, cut at 60
        self.assertIsNone(_snap_agent([IDLE])["activity"])               # main, nothing known
        s1 = _ts(2, {"type": "tool_started", "agent": "sub", "tool_use_id": "t1", "tool": "Read",
                     "label": "Read: a.py"})
        self.assertEqual(_snap_agent([spawn, s1], "sub")["activity"], "Read: a.py")
        self.assertEqual(_snap_agent([spawn, s1], "sub")["current_action"], "Read: a.py")
        f1 = _ts(3, {"type": "tool_finished", "agent": "sub", "tool_use_id": "t1", "is_error": False})
        a = _snap_agent([spawn, s1, f1], "sub")                       # finished: last label stays
        self.assertEqual((a["activity"], a["current_action"]), ("Read: a.py", None))
        s2 = _ts(4, {"type": "tool_started", "agent": "sub", "tool_use_id": "t2", "tool": "Bash",
                     "label": "Bash: ls", "cmd_len": 4})
        self.assertEqual(_snap_agent([spawn, s1, f1, s2], "sub")["activity"], "Bash: ls")
        done = _ts(5, {"type": "agent_finished", "agent": "sub", "status": "done"})
        self.assertEqual(_snap_agent([spawn, s1, f1, s2, done], "sub")["activity"], "Bash: ls")
        a = _snap_agent([spawn, done], "sub")                         # done, never ran a tool
        self.assertEqual(a["activity"], "D" * 60)

    def test_handback_is_never_the_activity(self):
        spawn = _ts(1, {"type": "agent_spawned", "agent": "sub", "parent": "main", "depth": 1,
                        "description": "survey files"})
        s1 = _ts(2, {"type": "tool_started", "agent": "sub", "tool_use_id": "t1", "tool": "Read",
                     "label": "Read: a.py"})
        f1 = _ts(3, {"type": "tool_finished", "agent": "sub", "tool_use_id": "t1", "is_error": False})
        hb = _ts(4, {"type": "tool_started", "agent": "sub", "tool_use_id": "h", "tool": "SubagentHandback",
                     "label": "SubagentHandback"})
        done = _ts(5, {"type": "agent_finished", "agent": "sub", "status": "done"})
        self.assertEqual(_snap_agent([spawn, s1, f1, hb], "sub")["activity"], "Read: a.py")   # open
        self.assertEqual(_snap_agent([spawn, s1, f1, hb, done], "sub")["activity"], "Read: a.py")
        self.assertEqual(_snap_agent([spawn, hb, done], "sub")["activity"], "survey files")
        self.assertEqual(_snap_agent([spawn, s1, f1, hb, done], "sub")["tools"]["started"], 2)

    def test_activity_is_capped_and_graph_nodes_carry_fields(self):
        evs = _calls([("Read: " + "x" * 60, None, False)])
        snap = col.to_state(col.state_from_events(evs))
        self.assertEqual(len(agent(snap, "main")["activity"]), 60)
        node = snap["graph"]["nodes"][0]
        for k in ("turns", "activity", "loop"):
            self.assertEqual(node[k], agent(snap, "main")[k])
        json.dumps(snap)

    def test_no_loop_without_calls(self):
        self.assertEqual(_snap_agent([IDLE])["loop"],
                         {"looping": False, "count": 0, "reason": None})

    def test_loop_three_in_a_row(self):
        calls = [("Read: a.py", None, False), ("Bash: pytest", 12, False)] * 2
        self.assertFalse(_snap_agent(_calls(calls))["loop"]["looping"])
        calls = [("Read: b.py", None, False)] + [("Bash: pytest", 12, False)] * 3
        loop = _snap_agent(_calls(calls))["loop"]
        self.assertEqual(loop, {"looping": True, "count": 3, "reason": "Bash: pytest \u00d73 in a row"})
        calls = [("Bash: pytest", 12, False)] * 2          # 2 repeats are not enough
        self.assertEqual(_snap_agent(_calls(calls))["loop"], {"looping": False, "count": 2, "reason": None})

    def test_loop_four_of_last_six(self):
        pt = ("Bash: pytest", 12, False)
        calls = [pt, ("Read: a.py", None, False), pt, ("Read: b.py", None, False), pt, pt]
        loop = _snap_agent(_calls(calls))["loop"]
        self.assertEqual(loop, {"looping": True, "count": 4, "reason": "Bash: pytest \u00d74 in last 6 calls"})
        calls = [pt, ("Read: a.py", None, False), pt, ("Read: b.py", None, False), pt,
                 ("Read: c.py", None, False)]                    # only 3 of 6
        self.assertFalse(_snap_agent(_calls(calls))["loop"]["looping"])

    def test_varied_calls_do_not_loop(self):
        calls = [("Bash: git", n, False) for n in (10, 11, 12, 13, 14, 15)]      # same word, other commands
        calls += [("Read: f%d.py" % n, None, False) for n in range(6)]
        loop = _snap_agent(_calls(calls))["loop"]
        self.assertEqual(loop, {"looping": False, "count": 1, "reason": None})

    def test_bare_labels_cannot_loop_but_errors_can(self):
        calls = [("Grep", None, False)] * 5                     # no way to tell the patterns apart
        self.assertEqual(_snap_agent(_calls(calls))["loop"], {"looping": False, "count": 0, "reason": None})
        calls = [("Grep", None, True), ("Glob", None, True), ("WebFetch", None, True)]
        self.assertEqual(_snap_agent(_calls(calls))["loop"],
                         {"looping": True, "count": 3, "reason": "3 failed tool calls in a row"})

    def test_loop_by_consecutive_errors_resets_on_success(self):
        e = [("Bash: make", n, True) for n in (5, 6, 7)]
        self.assertTrue(_snap_agent(_calls(e))["loop"]["looping"])
        self.assertFalse(_snap_agent(_calls(e[:2]))["loop"]["looping"])
        self.assertFalse(_snap_agent(_calls(e[:2] + [("Bash: ok", 3, False)] + e[:1]))["loop"]["looping"])

    def test_same_tool_other_file_is_another_call(self):
        evs = []
        for i, p in enumerate(("a/x.py", "b/x.py", "c/x.py")):
            evs.append(_ts(i * 2 + 1, {"type": "tool_started", "agent": "main", "tool_use_id": "t%d" % i,
                                       "tool": "Edit", "label": "Edit: x.py"}))
            evs.append(_ts(i * 2 + 1, {"type": "file_touched", "agent": "main", "path": p, "op": "edit"}))
        self.assertFalse(_snap_agent(evs)["loop"]["looping"])
        same = [dict(e, path="a/x.py") if e["type"] == "file_touched" else e for e in evs]
        self.assertTrue(_snap_agent(same)["loop"]["looping"])

    def test_not_looping_once_done_or_error(self):
        calls = _calls([("Bash: pytest", 12, False)] * 4)
        self.assertTrue(_snap_agent(calls)["loop"]["looping"])
        for status in ("done", "error"):
            fin = _ts(99, {"type": "agent_finished", "agent": "main", "status": status})
            loop = _snap_agent(calls + [fin])["loop"]
            self.assertEqual(loop, {"looping": False, "count": 4, "reason": None})

    def test_history_is_bounded(self):
        st = col.state_from_events(_calls([("Read: f%d.py" % n, None, False) for n in range(40)]))
        self.assertLessEqual(len(st["agents"]["main"]["recent"]), col.LOOP_KEEP)


class LoopReplay(Base):
    def test_replay_from_saved_events_matches_live(self):
        cmds = ["pytest -x tests/ --secret=hunter2"] * 4 + ["ls"]
        self.s.add(asst(1, "m1", [tool_use("b%d" % i, "Bash", {"command": c}) for i, c in enumerate(cmds)],
                        usage(5, 5)))
        events = self.coll().poll()
        live = col.to_state(self.c.state)["agents"][0]
        self.assertEqual(live["turns"], 1)
        self.assertEqual(live["activity"], "Bash: ls")
        self.assertTrue(live["loop"]["looping"])               # last call differs, but 4 of last 5 match
        self.assertEqual(live["loop"]["count"], 4)
        self.assertEqual(live["loop"]["reason"], "Bash: pytest \u00d74 in last 5 calls")
        spec = importlib.util.spec_from_file_location("store", os.path.join(HERE, os.pardir, "store.py"))
        store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(store)
        saved = [store.redact_event(json.loads(json.dumps(e))) for e in events]   # what events.jsonl holds
        for evs in (events, saved):
            replay = col.to_state(col.state_from_events(evs))["agents"][0]
            for k in ("turns", "activity", "loop"):
                self.assertEqual(replay[k], live[k], k)
        self.assertNotIn("hunter2", json.dumps(col.to_state(self.c.state)))


class Reading(Base):
    def test_partial_last_line(self):
        c = self.coll()
        full = json.dumps(asst(1, "m1", [{"type": "text", "text": "hi"}], usage(7, 3))).encode()
        self.s.add(raw=full[:30])
        self.assertEqual(c.poll(), [])
        self.s.add(raw=full[30:] + b"\n")
        ev = c.poll()
        self.assertEqual([e["type"] for e in ev], ["usage"])
        self.assertEqual(ev[0]["input"], 7)
        self.assertEqual(c.poll(), [])
        self.assertEqual(c.snapshot()["totals"]["tokens"]["input"], 7)

    def test_split_multibyte_character(self):
        c = self.coll()
        raw = json.dumps(agent_use(1, "tu1", desc="Révise ☃"), ensure_ascii=False).encode("utf-8")
        cut = raw.index("é".encode()) + 1          # inside the 2-byte character
        self.s.add(raw=raw[:cut])
        c.poll()
        self.s.add(raw=raw[cut:] + b"\n")
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["description"], "Révise ☃")

    def test_invalid_utf8_replaced_not_fatal(self):
        c = self.coll()
        self.s.add(raw=b'{"type":"assistant","message":{"id":"m","content":[],"usage":{"input_tokens":4},'
                       b'"model":"' + OPUS.encode() + b'"},"x":"\xff\xfe"}\n')
        c.poll()
        self.assertEqual(c.snapshot()["totals"]["tokens"]["input"], 4)

    def test_malformed_and_unknown_lines_counted(self):
        c = self.coll()
        self.s.add("{not json", "[1,2]", '"str"', {"type": "wat", "timestamp": ts(1), "sessionId": SID},
                   {"timestamp": ts(2), "sessionId": SID}, {"type": "system", "subtype": "x", "sessionId": SID},
                   {"type": "attachment", "sessionId": SID})
        c.poll()
        k = c.snapshot()["counters"]
        self.assertEqual(k["malformed_lines"], 3)
        self.assertEqual(k["unknown_lines"], 2)       # "wat" and the line without a type
        self.assertEqual(k["lines"], 7)

    def test_missing_file_and_empty_run(self):
        c = self.coll()
        self.assertEqual(c.poll(), [])
        snap = c.snapshot()
        self.assertEqual(snap["run"]["status"], "empty")
        self.assertEqual(snap["agents"], [])
        self.assertIsNone(snap["totals"]["cost_usd"])
        open(self.s.main, "w").close()
        self.assertEqual(c.poll(), [])
        self.assertEqual(c.snapshot()["run"]["status"], "empty")

    def test_inode_change_resets_offset(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [], usage(10, 1)))
        c.poll()
        new = self.s.main + ".new"                  # replace via rename: guaranteed different inode
        with open(new, "w") as f:
            f.write(json.dumps(asst(2, "m1", [], usage(10, 1))) + "\n")
            f.write(json.dumps(asst(3, "m2", [], usage(20, 2))) + "\n")
        os.replace(new, self.s.main)
        ev = c.poll()
        self.assertEqual([e["msg_id"] for e in ev], ["m2"])       # m1 deduped, m2 read from offset 0
        self.assertEqual(c.snapshot()["totals"]["tokens"]["input"], 30)
        self.assertEqual(c.snapshot()["counters"]["resets"], 1)

    def test_shrink_resets_offset(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [], usage(10, 1)), asst(2, "m2", [], usage(20, 2)))
        c.poll()
        with open(self.s.main, "wb"):
            pass                                                   # same inode, size 0
        self.s.add(asst(3, "m3", [], usage(5, 1)))
        c.poll()
        self.assertEqual(c.snapshot()["totals"]["tokens"]["input"], 35)
        self.assertGreaterEqual(c.snapshot()["counters"]["resets"], 1)

    def test_oversize_line_dropped(self):
        c = self.coll(max_line_bytes=2000)
        big = json.dumps(asst(1, "big", [{"type": "text", "text": "x" * 5000}], usage(999, 1)))
        self.s.add(big, asst(2, "ok", [], usage(1, 1)))
        c.poll()
        snap = c.snapshot()
        self.assertEqual(snap["counters"]["oversize_lines"], 1)
        self.assertEqual(snap["totals"]["tokens"]["input"], 1)

    def test_oversize_line_without_newline_yet(self):
        c = self.coll(max_line_bytes=2000)
        self.s.add(raw=b'{"type":"assistant","pad":"' + b"x" * 5000)
        c.poll()
        self.s.add(raw=b"y" * 100 + b'"}\n')
        self.s.add(asst(2, "ok", [], usage(3, 1)))
        c.poll()
        snap = c.snapshot()
        self.assertEqual(snap["counters"]["oversize_lines"], 1)
        self.assertEqual(snap["totals"]["tokens"]["input"], 3)


class Dedupe(Base):
    def test_same_file_one_line_per_block(self):
        c = self.coll()
        u = usage(10, 5, 100)
        self.s.add(asst(1, "m1", [tool_use("t1", "Read", {"file_path": CWD + "/a.py"})], u),
                   asst(2, "m1", [tool_use("t2", "Read", {"file_path": CWD + "/b.py"})], u),
                   asst(3, "m1", [{"type": "text", "text": "x"}], u))
        ev = c.poll()
        self.assertEqual(len([e for e in ev if e["type"] == "usage"]), 1)
        self.assertEqual(len([e for e in ev if e["type"] == "tool_started"]), 2)
        self.assertEqual(c.snapshot()["totals"]["tokens"]["input"], 10)

    def test_across_files(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"))
        self.s.add(asst(2, "dup", [], usage(10, 5)))
        self.s.sub("a1", asst(3, "dup", [], usage(10, 5), agent="a1"),
                   asst(4, "own", [], usage(1, 1), agent="a1"),
                   meta={"toolUseId": "tu1", "spawnDepth": 1})
        c.poll()
        t = c.snapshot()["totals"]["tokens"]
        self.assertEqual((t["input"], t["output"]), (12, 7))   # 1+10+1 (default usage of the spawn line)

    def test_zero_and_synthetic_usage_ignored(self):
        c = self.coll()
        self.s.add(asst(1, "z", [], usage(0, 0), model="<synthetic>"), asst(2, "z2", [], usage(0, 0)))
        self.assertEqual(c.poll(), [])
        self.assertEqual(c.snapshot()["totals"]["cost_usd"], None)
        self.assertEqual(c.snapshot()["totals"]["unpriced_models"], [])

    def test_advisor_iterations_counted_with_own_model(self):
        c = self.coll()
        u = usage(10, 5, iterations=[
            {"type": "message", "input_tokens": 10, "output_tokens": 5},
            {"type": "advisor_message", "model": OPUS, "input_tokens": 1000, "output_tokens": 50}])
        self.s.add(asst(1, "m1", [], u, model=SONNET))
        ev = c.poll()
        us = [e for e in ev if e["type"] == "usage"]
        self.assertEqual([(e["model"], e["input"]) for e in us], [(SONNET, 10), (OPUS, 1000)])
        self.assertEqual(c.snapshot()["totals"]["tokens"]["input"], 1010)

    def test_advisor_only_usage_not_re_emitted_for_later_block_lines(self):
        c = self.coll()
        u = usage(0, 0, iterations=[{"type": "advisor_message", "model": OPUS, "input_tokens": 500, "output_tokens": 5}])
        self.s.add(asst(1, "m1", [tool_use("t1", "Read", {})], u), asst(2, "m1", [tool_use("t2", "Read", {})], u))
        ev = c.poll()
        self.assertEqual(len([e for e in ev if e["type"] == "usage"]), 1)
        self.assertEqual(c.snapshot()["totals"]["tokens"]["input"], 500)

    def test_cache_creation_without_breakdown_counts_as_5m(self):
        c = self.coll()
        u = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 70}
        self.s.add(asst(1, "m1", [], u))
        ev = c.poll()
        self.assertEqual((ev[0]["cache_write_5m"], ev[0]["cache_write_1h"]), (70, 0))

    def test_cache_breakdown_remainder_not_lost_nor_doubled(self):
        c = self.coll()
        u = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 100,
             "cache_creation": {"ephemeral_5m_input_tokens": 30, "ephemeral_1h_input_tokens": 50}}
        self.s.add(asst(1, "m1", [], u))
        ev = c.poll()
        self.assertEqual(ev[0]["cache_write_5m"] + ev[0]["cache_write_1h"], 100)
        self.assertEqual(ev[0]["cache_write_1h"], 50)


class AgentLifecycle(Base):
    def test_queued_then_running_when_file_appears_late(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1", desc="Late one"),
                   result(2, "tu1", False, tur={"status": "async_launched", "agentId": "a1"}))
        c.poll()
        a = agent(c.snapshot(), "tu1")
        self.assertEqual((a["status"], a["parent"], a["depth"], a["agent_id"]), ("queued", "main", 1, None))
        self.s.sub("a1", asst(3, "s1", [], usage(2, 2), model=SONNET, agent="a1"),
                   meta={"toolUseId": "tu1", "spawnDepth": 1, "agentType": "worker"})
        ev = c.poll()
        self.assertIn("agent_started", [e["type"] for e in ev])
        a = agent(c.snapshot(), "tu1")
        self.assertEqual((a["status"], a["agent_id"], a["model"]), ("running", "a1", SONNET))

    def test_file_before_meta_binds_via_tool_result(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"), result(2, "tu1", False, tur={"status": "async_launched", "agentId": "a1"}))
        self.s.sub("a1", asst(3, "s1", [], usage(2, 2), agent="a1"))
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "running")
        self.assertEqual(len(c.snapshot()["agents"]), 2)

    def test_file_with_late_meta_waits_for_meta(self):
        c = self.coll()
        self.s.sub("a9", asst(3, "s1", [], usage(2, 2), agent="a9"))
        c.poll()
        self.assertEqual(c.snapshot()["agents"], [])           # not bound yet, nothing lost
        self.s.meta("a9", {"toolUseId": "tuX", "spawnDepth": 1})
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tuX")["tokens"]["input"], 2)

    def test_agent_without_spawn_line_or_toolid(self):
        c = self.coll()
        self.s.sub("a7", asst(3, "s1", [], usage(2, 2), agent="a7"), meta={"spawnDepth": 1, "name": "tm"})
        c.poll()
        a = agent(c.snapshot(), "agent-a7")
        self.assertEqual((a["name"], a["parent"], a["status"]), ("tm", "main", "running"))

    def test_failed_tool_result(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [tool_use("t1", "Bash", {"command": "false"}),
                                  tool_use("t2", "Read", {"file_path": CWD + "/a"})]),
                   result(2, "t1", True), result(3, "t2", None))
        ev = c.poll()
        fin = {e["tool_use_id"]: e["is_error"] for e in ev if e["type"] == "tool_finished"}
        self.assertEqual(fin, {"t1": True, "t2": False})
        m = agent(c.snapshot(), "main")
        self.assertEqual((m["tools"]["started"], m["tools"]["errors"], m["tools"]["open"]), (2, 1, 0))

    def test_agent_tool_error_marks_agent_error(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"), result(2, "tu1", True, tur="Agent type 'x' not found"))
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "error")

    def test_sync_agent_completed_result(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"), result(2, "tu1", False, tur={"status": "completed", "agentId": "a1"}))
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "done")

    def test_task_notification_states(self):
        c = self.coll()
        note = lambda tid, st: {"type": "queue-operation", "operation": "enqueue", "timestamp": ts(5),
                                "sessionId": SID, "content":
                                "<task-notification>\n<tool-use-id>%s</tool-use-id>\n<status>%s</status>\n"
                                "</task-notification>" % (tid, st)}
        user_note = line("user", 6, origin={"kind": "task-notification"}, message={
            "role": "user", "content": "<task-notification>\n<tool-use-id>tu3</tool-use-id>\n"
                                       "<status>failed</status>\n</task-notification>"})
        self.s.add(agent_use(1, "tu1"), agent_use(2, "tu2"), agent_use(3, "tu3"),
                   note("tu1", "completed"), note("tu2", "killed"), user_note,
                   note("not-an-agent", "completed"))
        c.poll()
        s = c.snapshot()
        self.assertEqual([agent(s, k)["status"] for k in ("tu1", "tu2", "tu3")], ["done", "error", "error"])
        self.assertEqual(len(s["agents"]), 4)       # no node invented for the unknown tool id

    def test_meta_finished_marks_done(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"))
        self.s.sub("a1", asst(3, "s1", [], usage(1, 1), agent="a1"), meta={"toolUseId": "tu1", "spawnDepth": 1})
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "running")
        self.s.meta("a1", {"toolUseId": "tu1", "spawnDepth": 1, "finished": True})
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "done")

    def test_subagent_handback_finishes_agent(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"))
        self.s.sub("a1", asst(3, "s1", [tool_use("th", "SubagentHandback", {"message": "x"})], usage(1, 1), agent="a1"),
                   meta={"toolUseId": "tu1", "spawnDepth": 1})
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "running")
        self.s.sub("a1", result(4, "th", False, agent="a1", toolEndsTurn=True))
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "done")

    def test_nested_spawn_depth_two(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"))
        self.s.sub("a1", agent_use(2, "tu2", desc="inner", agent="a1"),
                   meta={"toolUseId": "tu1", "spawnDepth": 1})
        self.s.sub("a2", asst(3, "n1", [], usage(1, 1), agent="a2"),
                   meta={"toolUseId": "tu2", "spawnDepth": 2, "parentAgentId": "a1"})
        c.poll()
        s = c.snapshot()
        a2 = agent(s, "tu2")
        self.assertEqual((a2["parent"], a2["depth"], a2["status"]), ("tu1", 2, "running"))
        self.assertIn({"from": "tu1", "to": "tu2"}, s["graph"]["edges"])

    def test_nested_child_file_sorts_before_parent_file(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"))
        self.s.sub("a9", agent_use(2, "tu2", desc="inner", agent="a9"), meta={"toolUseId": "tu1", "spawnDepth": 1})
        self.s.sub("a0", asst(3, "n1", [], usage(1, 1), agent="a0"),
                   meta={"toolUseId": "tu2", "spawnDepth": 2, "parentAgentId": "a9"})
        c.poll()
        s = c.snapshot()
        self.assertEqual((agent(s, "tu2")["parent"], agent(s, "tu2")["depth"]), ("tu1", 2))
        self.assertIn({"from": "tu1", "to": "tu2"}, s["graph"]["edges"])

    def test_child_whose_parent_file_is_missing_is_fixed_by_the_spawn_event(self):
        c = self.coll()
        self.s.sub("a0", asst(3, "n1", [], usage(1, 1), agent="a0"),
                   meta={"toolUseId": "tu2", "spawnDepth": 2, "parentAgentId": "a9"})
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu2")["parent"], "main")      # never a raw agentId
        self.s.add(agent_use(1, "tu1"))
        self.s.sub("a9", agent_use(2, "tu2", desc="inner", agent="a9"), meta={"toolUseId": "tu1", "spawnDepth": 1})
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu2")["parent"], "tu1")

    def test_current_action_is_latest_unfinished_tool(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [tool_use("t1", "Read", {"file_path": CWD + "/src/a.py"})]))
        c.poll()
        self.assertEqual(agent(c.snapshot(), "main")["current_action"], "Read: a.py")
        self.s.add(asst(2, "m2", [tool_use("t2", "Bash", {"command": "ls -la /secret"})]))
        c.poll()
        self.assertEqual(agent(c.snapshot(), "main")["current_action"], "Bash: ls")
        self.s.add(result(3, "t2", False))
        c.poll()
        self.assertEqual(agent(c.snapshot(), "main")["current_action"], "Read: a.py")
        self.s.add(result(4, "t1", False))
        c.poll()
        self.assertIsNone(agent(c.snapshot(), "main")["current_action"])

    def test_bash_redaction_and_assignment_prefix(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [tool_use("t1", "Bash", {"command": "TOKEN=abc123 curl -H secret http://x"}),
                                  tool_use("t2", "Bash", {"command": "/usr/bin/python3 -c 'print(1)'"})]))
        ev = c.poll()
        labels = [e["label"] for e in ev if e["type"] == "tool_started"]
        self.assertEqual(labels, ["Bash: env", "Bash: python3"])
        self.assertNotIn("abc123", json.dumps(ev))

    def test_file_touch_extraction(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [
            tool_use("t1", "Read", {"file_path": CWD + "/src/a.py"}),
            tool_use("t2", "Edit", {"file_path": CWD + "/b.py", "old_string": "o", "new_string": "n"}),
            tool_use("t3", "Write", {"file_path": "/etc/elsewhere/c.txt", "content": "zzz"}),
            tool_use("t4", "NotebookEdit", {"notebook_path": CWD + "/n.ipynb"}),
            tool_use("t5", "MultiEdit", {"file_path": CWD + "/m.py", "edits": []}),
            tool_use("t6", "Grep", {"pattern": "needle", "path": CWD}),
            tool_use("t7", "Read", {}),
            tool_use("t8", "Read", {"file_path": CWD + "/../escape/x.py"}),
        ]))
        ev = c.poll()
        got = [(e["path"], e["op"]) for e in ev if e["type"] == "file_touched"]
        self.assertEqual(got, [("src/a.py", "read"), ("b.py", "edit"), ("c.txt", "write"),
                               ("n.ipynb", "edit"), ("m.py", "edit"), ("x.py", "read")])
        self.assertNotIn("needle", json.dumps(ev))
        self.assertNotIn("zzz", json.dumps(ev))


class StallAndRunEnd(Base):
    def spawn_running(self):
        c = self.coll()
        self.s.add(agent_use(1, "tu1"), result(2, "tu1", False, tur={"status": "async_launched", "agentId": "a1"}),
                   asst(4, "m2", [{"type": "text", "text": "wait"}]))
        self.s.sub("a1", asst(3, "s1", [], usage(1, 1), agent="a1"), meta={"toolUseId": "tu1", "spawnDepth": 1})
        c.poll()
        return c

    def test_killed_agent_becomes_stalled(self):
        c = self.spawn_running()
        self.clock.t += 119
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "running")
        self.clock.t += 2
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "stalled")
        self.s.sub("a1", asst(4, "s2", [], usage(1, 1), agent="a1"))      # it comes back to life
        c.poll()
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "running")

    def test_stall_seconds_configurable(self):
        c = self.coll(stall_seconds=10)
        self.s.add(agent_use(1, "tu1"))
        c.poll()
        self.clock.t += 11
        self.assertEqual(agent(c.snapshot(), "tu1")["status"], "stalled")      # queued too

    def test_run_ends_after_idle_when_everything_finished(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [{"type": "text", "text": "done"}], usage(1, 1)))
        c.poll()
        self.assertEqual(c.snapshot()["run"]["status"], "running")
        self.clock.t += 299
        self.assertEqual(c.snapshot()["run"]["status"], "running")
        self.clock.t += 2
        s = c.snapshot()
        self.assertEqual(s["run"]["status"], "ended")
        self.assertEqual(s["run"]["ended"], ts(1))
        self.assertEqual(agent(s, "main")["status"], "done")
        self.s.add(asst(2, "m2", [{"type": "text", "text": "more"}], usage(1, 1)))   # activity revives it
        c.poll()
        self.assertEqual(c.snapshot()["run"]["status"], "running")

    def test_run_end_never_fires_with_unanswered_tool_use(self):
        c = self.coll()
        self.s.add(asst(1, "m1", [tool_use("t1", "Bash", {"command": "sleep 9999"})]))
        c.poll()
        self.clock.t += 100000
        self.assertEqual(c.snapshot()["run"]["status"], "running")
        self.s.add(result(2, "t1", False))
        c.poll()
        self.clock.t += 301
        self.assertEqual(c.snapshot()["run"]["status"], "ended")

    def test_run_waits_for_running_subagent_but_not_stalled_one(self):
        c = self.spawn_running()
        self.clock.t += 100            # main idle 100 s, agent running
        self.assertEqual(c.snapshot()["run"]["status"], "running")
        self.clock.t += 301            # agent stalled and main idle > 300 s
        s = c.snapshot()
        self.assertEqual(agent(s, "tu1")["status"], "stalled")
        self.assertEqual(s["run"]["status"], "ended")

    def test_running_subagent_blocks_end_even_if_main_idle(self):
        c = self.coll(stall_seconds=10 ** 6)
        self.s.add(agent_use(1, "tu1"), result(2, "tu1", False, tur={"status": "async_launched", "agentId": "a1"}))
        self.s.sub("a1", asst(3, "s1", [], usage(1, 1), agent="a1"), meta={"toolUseId": "tu1", "spawnDepth": 1})
        c.poll()
        self.clock.t += 5000
        self.assertEqual(c.snapshot()["run"]["status"], "running")


class Cost(Base):
    PRICING = {"models": {
        "m-flat": {"input": 3, "output": 15, "cache_read": 0.3, "cache_write_5m": 3.75, "cache_write_1h": 6},
        "m-tier": {"input": 1, "output": 5, "cache_read": 0.1, "cache_write_5m": 1.25, "cache_write_1h": 2,
                   "long_context": {"threshold_prompt_tokens": 100000, "input": 2, "output": 10,
                                    "cache_read": 0.2, "cache_write_5m": 2.5, "cache_write_1h": 4}},
        "m-null": {"input": None, "output": 1, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0}}}

    def tok(self, i=0, o=0, cr=0, w5=0, w1=0):
        return {"input": i, "output": o, "cache_read": cr, "cache_write_5m": w5, "cache_write_1h": w1}

    def test_five_parts(self):
        c = col.compute_cost(self.PRICING, "m-flat", self.tok(1000, 2000, 3000, 4000, 5000))
        self.assertAlmostEqual(c, (1000 * 3 + 2000 * 15 + 3000 * .3 + 4000 * 3.75 + 5000 * 6) / 1e6, places=12)

    def test_unknown_model_is_none_not_zero(self):
        self.assertIsNone(col.compute_cost(self.PRICING, "claude-never-heard-of-it", self.tok(1, 1)))
        self.assertIsNone(col.compute_cost(self.PRICING, "m-null", self.tok(1, 1)))
        self.assertIsNone(col.compute_cost(self.PRICING, None, self.tok(1, 1)))

    def test_dated_and_suffixed_ids_resolve(self):
        a = col.compute_cost(self.PRICING, "m-flat", self.tok(10))
        self.assertEqual(col.compute_cost(self.PRICING, "m-flat-20251001", self.tok(10)), a)
        self.assertEqual(col.compute_cost(self.PRICING, "m-flat[1m]", self.tok(10)), a)

    def test_tier_boundary_uses_one_requests_prompt_length(self):
        base = col.compute_cost(self.PRICING, "m-tier", self.tok(100000, 1000))     # exactly 100000: base tier
        self.assertAlmostEqual(base, (100000 * 1 + 1000 * 5) / 1e6, places=12)
        over = col.compute_cost(self.PRICING, "m-tier", self.tok(100001, 1000))
        self.assertAlmostEqual(over, (100001 * 2 + 1000 * 10) / 1e6, places=12)
        mixed = col.compute_cost(self.PRICING, "m-tier", self.tok(50000, 1, 40000, 10001))   # prompt 100001
        self.assertAlmostEqual(mixed, (50000 * 2 + 1 * 10 + 40000 * .2 + 10001 * 2.5) / 1e6, places=12)

    def test_tier_is_per_message_not_aggregate(self):
        c = self.coll(pricing=self.PRICING)
        self.s.add(asst(1, "a", [], usage(60000, 0), model="m-tier"), asst(2, "b", [], usage(60000, 0), model="m-tier"))
        c.poll()
        self.assertAlmostEqual(c.snapshot()["totals"]["cost_usd"], 2 * 60000 * 1 / 1e6, places=12)

    def test_5m_1h_split_not_double_counted(self):
        c = self.coll(pricing=self.PRICING)
        self.s.add(asst(1, "a", [], usage(0, 0, 0, 1000, 500), model="m-flat"))
        c.poll()
        want = (1000 * 3.75 + 500 * 6) / 1e6
        self.assertAlmostEqual(c.snapshot()["totals"]["cost_usd"], want, places=12)
        self.assertNotAlmostEqual(c.snapshot()["totals"]["cost_usd"], want + 1500 * 3.75 / 1e6, places=9)

    def test_unknown_model_in_run_gives_partial_null_cost(self):
        c = self.coll(pricing=self.PRICING)
        self.s.add(asst(1, "a", [], usage(1000, 0), model="m-flat"),
                   asst(2, "b", [], usage(5, 5), model="mystery-model"))
        ev = c.poll()
        t = c.snapshot()["totals"]
        self.assertTrue(t["cost_partial"])
        self.assertEqual(t["unpriced_models"], ["mystery-model"])
        self.assertAlmostEqual(t["cost_usd"], 1000 * 3 / 1e6, places=12)
        only = col.state_from_events([e for e in ev if e["model"] == "mystery-model"], pricing=self.PRICING)
        self.assertIsNone(col.to_state(only)["totals"]["cost_usd"])

    def test_real_pricing_file_loads_and_prices_haiku(self):
        p = col.load_pricing()
        self.assertEqual(p["fetched"], "2026-12-10")
        # Claude Code itself recorded costUSD 0.010929325 for these Haiku 5.5 totals (every request
        # of that session had a prompt under 100k tokens, so the base-tier rates apply to the sums)
        h = p["models"][HAIKU]
        self.assertAlmostEqual((28 * h["input"] + 7285 * h["output"] + 159365 * h["cache_read"]
                                + 45523 * h["cache_write_5m"]) / 1e6, 0.010929325, places=9)
        small = col.compute_cost(p, HAIKU, self.tok(28, 7285, 59365, 40523, 0))      # prompt 99916: base tier
        self.assertAlmostEqual(small, (28 * .10 + 7285 * .50 + 59365 * .01 + 40523 * .125) / 1e6, places=12)
        big = col.compute_cost(p, HAIKU, self.tok(28, 7285, 159365, 45523, 0))        # prompt > 100k: long tier
        self.assertAlmostEqual(big, (28 * .50 + 7285 * 2.5 + 159365 * .05 + 45523 * .625) / 1e6, places=12)

    def test_cost_in_events_replays_with_pricing(self):
        c = self.coll(pricing=self.PRICING)
        self.s.add(asst(1, "a", [], usage(1000, 0), model="m-flat"))
        ev = c.poll()
        st = col.state_from_events(ev, pricing=self.PRICING)
        self.assertAlmostEqual(col.to_state(st)["totals"]["cost_usd"], 1000 * 3 / 1e6, places=12)
        self.assertNotIn("cost_usd", ev[0])          # events carry tokens only


class Replay(Base):
    def test_fold_is_idempotent_for_duplicate_usage_events(self):
        ev = {"type": "usage", "ts": ts(1), "agent": "main", "msg_id": "m1", "model": OPUS, "input": 5,
              "output": 1, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0}
        st = col.state_from_events([ev, dict(ev)])
        self.assertEqual(col.to_state(st)["totals"]["tokens"]["input"], 5)

    def test_unknown_event_type_ignored(self):
        st = col.state_from_events([{"type": "from_the_future", "ts": ts(1), "agent": "main"}])
        self.assertEqual(col.to_state(st)["run"]["status"], "empty")

    def test_events_are_json_serialisable_and_have_required_keys(self):
        c = col.Collector(os.path.join(FIX, "sess-basic.jsonl"), clock=self.clock)
        for e in c.poll():
            json.dumps(e)
            self.assertIn("type", e)
            self.assertIn("agent", e)
            self.assertIn("ts", e)


class RealTranscript(unittest.TestCase):
    """Replay a real transcript and compare against an independent unique-id sum.
    Skipped when no real transcript exists (CI). Read-only. Set DASHBOARD_TEST_TRANSCRIPT to pick one."""

    def pick(self):
        env = os.environ.get("DASHBOARD_TEST_TRANSCRIPT")
        if env:
            return env
        best = None
        for p in glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl")):
            sz = os.path.getsize(p)
            if 200000 < sz < 12000000 and os.path.isdir(os.path.splitext(p)[0] + "/subagents"):
                if best is None or sz > best[0]:
                    best = (sz, p)
        return best[1] if best else None

    def independent(self, main):
        sid = os.path.splitext(os.path.basename(main))[0]
        files = [main] + sorted(glob.glob(os.path.join(glob.escape(os.path.splitext(main)[0]), "subagents", "agent-*.jsonl")))
        seen, tot = set(), dict.fromkeys(("i", "o", "cr", "cc"), 0)
        for f in files:
            with open(f, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            for ln in lines:
                try:
                    o = json.loads(ln)
                except ValueError:
                    continue
                if o.get("type") != "assistant" or o.get("sessionId", sid) != sid:
                    continue
                m = o.get("message") or {}
                u = m.get("usage") or {}
                key = m.get("id") or o.get("requestId") or o.get("uuid")
                if key in seen or not u:
                    continue
                seen.add(key)
                rows = [u] + [it for it in (u.get("iterations") or []) if it.get("type") == "advisor_message"]
                for r in rows:
                    tot["i"] += r.get("input_tokens") or 0
                    tot["o"] += r.get("output_tokens") or 0
                    tot["cr"] += r.get("cache_read_input_tokens") or 0
                    tot["cc"] += r.get("cache_creation_input_tokens") or 0
        return tot, len(seen)

    def test_totals_match_independent_unique_sum(self):
        main = self.pick()
        if not main:
            self.skipTest("no real transcript available")
        c = col.Collector(main, clock=Clock())
        for _ in range(5):                          # later polls must add nothing
            c.poll()
        t = c.snapshot()["totals"]["tokens"]
        want, n = self.independent(main)
        self.assertGreater(n, 0)
        snap = c.snapshot()
        ids = {a["id"] for a in snap["agents"]}
        for a in snap["agents"]:
            if a["id"] != "main":
                self.assertIn(a["parent"], ids, a["id"])           # no dangling parents
        self.assertEqual(len(snap["graph"]["edges"]), len(ids) - 1)
        self.assertEqual((t["input"], t["output"], t["cache_read"], t["cache_write_5m"] + t["cache_write_1h"]),
                         (want["i"], want["o"], want["cr"], want["cc"]), main)


def copy_agy_fixture(dst):
    shutil.copytree(AGY_FIX, dst)
    main_p = os.path.join(dst, "conv-main-1", ".system_generated", "logs", "transcript.jsonl")
    with open(main_p, encoding="utf-8") as f:
        text = f.read().replace("/AGY_FIXTURE_ROOT", urllib.parse.quote(dst))
    with open(main_p, "w", encoding="utf-8") as f:
        f.write(text)
    return main_p


class AgyCollector(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dash-agy-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "Agent Brain")   # space exercises URL unquoting
        self.main = copy_agy_fixture(self.root)
        self.clock = Clock()

    def put_lines(self, path, *items):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab") as f:
            for item in items:
                f.write((item if isinstance(item, str) else json.dumps(item)).encode("utf-8") + b"\n")

    def test_fixture_agents_tokens_tools_and_redaction(self):
        c = col.Collector(self.main, clock=self.clock, host="agy")
        events = c.poll()
        snap = c.snapshot()
        self.assertEqual(snap["session_id"], "conv-main-1")
        ids = [a["id"] for a in snap["agents"]]
        self.assertEqual(ids, ["main", "main:s4:t0"])
        sub = agent(snap, "main:s4:t0")
        self.assertEqual((sub["agent_id"], sub["parent"], sub["depth"], sub["name"], sub["agent_type"],
                          sub["model"], sub["status"]),
                         ("conv-sub-1", "main", 1, "Reviewer", "research", "gemini-4-neon-medium", "done"))
        t = snap["totals"]["tokens"]
        self.assertEqual((t["input"], t["output"], t["cache_read"]), (2400, 155, 400))
        self.assertEqual((t["cache_write_5m"], t["cache_write_1h"]), (0, 0))
        self.assertIsNone(snap["totals"]["cost_usd"])
        self.assertTrue(snap["totals"]["cost_partial"])
        self.assertEqual(snap["totals"]["unpriced_models"], ["gemini-4-neon-medium"])
        main = agent(snap, "main")
        self.assertEqual((main["tools"]["started"], main["tools"]["errors"], main["tools"]["open"]), (4, 1, 0))
        files = {f["path"]: (f["reads"], f["edits"], f["writes"]) for f in snap["files"]}
        self.assertEqual(files, {"a.py": (1, 0, 0), "b.py": (0, 1, 0), "out.txt": (0, 0, 1)})
        self.assertEqual((snap["counters"]["unknown_lines"], snap["counters"]["files"]), (0, 2))
        blob = json.dumps(snap) + json.dumps(events)
        for bad in ("PROMPT-NEVER-STORED", "THOUGHT-NEVER-STORED", "BODY-NEVER-STORED", "secret123", "pytest -q"):
            self.assertNotIn(bad, blob)
        labels = [e["label"] for e in events if e["type"] == "tool_started"]
        self.assertEqual(labels, ["read_file: a.py", "run_command: env", "invoke_subagent: Reviewer",
                                  "write_file: out.txt", "edit_file: b.py", "send_message"])
        rc = next(e for e in events if e["type"] == "tool_started" and e["tool"] == "run_command")
        self.assertEqual(rc["cmd_len"], len("TOKEN=secret123 pytest -q"))
        # Replay equivalence
        replay = col.to_state(col.state_from_events(events, session_id="conv-main-1"))
        for k in ("agents", "graph", "files", "totals"):
            self.assertEqual(replay[k], snap[k], k)

    def test_planner_without_tools_finishes_subagent_and_error_variants(self):
        main_p = os.path.join(self.tmp, "b", "m1", ".system_generated", "logs", "transcript.jsonl")
        sub_p = os.path.join(self.tmp, "b", "s1", ".system_generated", "logs", "transcript.jsonl")
        self.put_lines(main_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:00Z", "model": "gemini-4", "input_tokens": 10,
                        "output_tokens": 5, "tool_calls": [
                            {"name": "run_command", "args": {"CommandLine": "\"/usr/bin/python3 -V\""}},
                            {"name": "run_command", "args": {"CommandLine": "\"false\""}},
                            {"name": "invoke_subagent", "args": {"Role": "Helper", "TypeName": "research"}},
                        ]},
                       {"step_index": 1, "type": "GENERIC", "status": "DONE",
                        "created_at": "2026-12-10T06:00:01Z", "content": "Command exited with code 0.\nPython 3.12"},
                       {"step_index": 2, "type": "GENERIC", "status": "ERROR",
                        "created_at": "2026-12-10T06:00:02Z", "content": "failed"},
                       {"step_index": 3, "type": "GENERIC", "status": "DONE",
                        "created_at": "2026-12-10T06:00:03Z",
                        "content": "Created the following subagent:\n{\"conversationId\":\"s1\",\"logAbsoluteUri\":\"file://%s\"}" % urllib.parse.quote(sub_p)},
                       {"step_index": 4, "type": "SYSTEM_MESSAGE", "created_at": "2026-12-10T06:00:04Z",
                        "content": "unrelated system note"},
                       {"step_index": 5, "type": "FUTURE_TYPE", "created_at": "2026-12-10T06:00:05Z"})
        self.put_lines(sub_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:04Z", "model": "gemini-4", "input_tokens": 20,
                        "output_tokens": 10, "tool_calls": []})
        c = col.Collector(main_p, clock=self.clock, host="agy")
        ev = c.poll()
        snap = c.snapshot()
        self.assertEqual(agent(snap, "main:s0:t2")["status"], "done")
        self.assertEqual(snap["counters"]["unknown_lines"], 1)
        fin = [e for e in ev if e["type"] == "tool_finished"]
        self.assertEqual([(e["tool_use_id"], e["is_error"]) for e in fin],
                         [("main:s0:t0", False), ("main:s0:t1", True), ("main:s0:t2", False)])
        rc = [e["label"] for e in ev if e["type"] == "tool_started" and e["tool"] == "run_command"]
        self.assertEqual(rc, ["run_command: python3", "run_command: false"])

    def test_log_absolute_uri_validation_and_containment(self):
        brain = os.path.join(self.tmp, "brain")
        main_p = os.path.join(brain, "m1", ".system_generated", "logs", "transcript.jsonl")
        outside = os.path.join(self.tmp, "outside")
        outside_p = os.path.join(outside, ".system_generated", "logs", "transcript.jsonl")
        self.put_lines(outside_p, {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                                   "model": "gemini-4", "input_tokens": 999, "output_tokens": 1})
        os.makedirs(brain, exist_ok=True)
        os.symlink(outside, os.path.join(brain, "s-sym"))
        good_p = os.path.join(brain, "s-good", ".system_generated", "logs", "transcript.jsonl")
        self.put_lines(good_p, {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                                "created_at": "2026-12-10T06:00:10Z", "model": "gemini-4",
                                "input_tokens": 25, "output_tokens": 5})

        bad_uris = [
            ("s-http", "https://example.com/transcript.jsonl"),
            ("s-bare", good_p),
            ("s-host", "file://evil.example" + good_p),
            ("s-rel", "file:relative/transcript.jsonl"),
            ("s-name", "file://" + os.path.join(brain, "s-name", ".system_generated", "logs", "other.jsonl")),
            ("s-trav", "file://" + os.path.join(brain, "s-trav", "..", "..", "outside",
                                                ".system_generated", "logs", "transcript.jsonl")),
            ("s-sym", "file://" + os.path.join(brain, "s-sym", ".system_generated", "logs", "transcript.jsonl")),
            ("../bad", "file://" + outside_p),
        ]
        calls = [{"name": "invoke_subagent", "args": {"Role": cid}} for cid, _ in bad_uris]
        calls.append({"name": "invoke_subagent", "args": {"Role": "Good"}})
        lines = [{"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                  "created_at": "2026-12-10T06:00:00Z", "model": "gemini-4",
                  "input_tokens": 10, "output_tokens": 5, "tool_calls": calls}]
        for idx, (cid, uri) in enumerate(bad_uris, start=1):
            lines.append({"step_index": idx, "type": "GENERIC", "status": "DONE",
                          "created_at": "2026-12-10T06:00:01Z",
                          "content": json.dumps({"conversationId": cid, "logAbsoluteUri": uri})})
        lines.append({"step_index": len(bad_uris) + 1, "type": "GENERIC", "status": "DONE",
                      "created_at": "2026-12-10T06:00:02Z",
                      "content": json.dumps({"conversationId": "s-good",
                                             "logAbsoluteUri": "file://localhost" + urllib.parse.quote(good_p)})})
        self.put_lines(main_p, *lines)

        c = col.Collector(main_p, clock=self.clock, host="agy")
        ev = c.poll()
        snap = c.snapshot()
        started = [e for e in ev if e["type"] == "agent_started"]
        self.assertEqual([e["agent_id"] for e in started], ["s-good"])
        self.assertEqual(snap["totals"]["tokens"]["input"], 35)   # 10 (main) + 25 (s-good), never 999

    def test_parallel_run_command_and_invoke_subagent_out_of_order(self):
        brain = os.path.join(self.tmp, "b-par")
        main_p = os.path.join(brain, "m1", ".system_generated", "logs", "transcript.jsonl")
        sub_p = os.path.join(brain, "s1", ".system_generated", "logs", "transcript.jsonl")
        self.put_lines(main_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:00Z", "model": "gemini-4", "input_tokens": 10,
                        "output_tokens": 5, "tool_calls": [
                            {"name": "run_command", "args": {"CommandLine": "\"false\""}},
                            {"name": "invoke_subagent", "args": {"Role": "Worker", "TypeName": "research"}},
                        ]},
                       {"step_index": 1, "type": "GENERIC", "status": "DONE",
                        "created_at": "2026-12-10T06:00:01Z",
                        "content": "Created the following subagent:\n{\"conversationId\":\"s1\",\"logAbsoluteUri\":\"file://%s\"}" % urllib.parse.quote(sub_p)},
                       {"step_index": 2, "type": "GENERIC", "status": "DONE",
                        "created_at": "2026-12-10T06:00:02Z",
                        "content": "Created At: 2026-12-10T06:00:00Z\nCompleted At: 2026-12-10T06:00:02Z\nCommand exited with code 1.\nboom"})
        self.put_lines(sub_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:03Z", "model": "gemini-4", "input_tokens": 15,
                        "output_tokens": 5, "tool_calls": []})
        c = col.Collector(main_p, clock=self.clock, host="agy")
        ev = c.poll()
        snap = c.snapshot()
        sub = agent(snap, "main:s0:t1")
        self.assertEqual((sub["agent_id"], sub["status"]), ("s1", "done"))
        self.assertEqual(snap["totals"]["tokens"]["input"], 25)
        fin = {e["tool_use_id"]: e["is_error"] for e in ev if e["type"] == "tool_finished"}
        self.assertEqual(fin, {"main:s0:t0": True, "main:s0:t1": False})

    def test_agy_is_error_headers_and_tool_scoping(self):
        hdr = "Created At: 2026-12-10T06:00:00Z\nCompleted At: 2026-12-10T06:00:01Z\n"
        self.assertTrue(col._agy_is_error("DONE", hdr + "Error: file not found", "read_file"))
        self.assertTrue(col._agy_is_error("DONE", hdr + "Failed: permission denied", "edit_file"))
        self.assertFalse(col._agy_is_error("DONE", hdr + "Command exited with code 2.\n", "read_file"))
        self.assertTrue(col._agy_is_error("DONE", hdr + "Command exited with code 2.\nStderr: fail", "run_command"))
        self.assertFalse(col._agy_is_error("DONE", hdr + "Command exited with code 0.\nCommand exited with code 2", "run_command"))
        self.assertFalse(col._agy_is_error("DONE", hdr + "ok output", "run_command"))

    def test_cwd_preserves_relative_paths(self):
        c = col.Collector(self.main, clock=self.clock, host="agy", cwd="/work/proj")
        c.poll()
        files = {f["path"]: (f["reads"], f["edits"], f["writes"]) for f in c.snapshot()["files"]}
        self.assertEqual(files, {"src/a.py": (1, 0, 0), "b.py": (0, 1, 0), "out.txt": (0, 0, 1)})
        main_p = os.path.join(self.tmp, "b-cwd", "m1", ".system_generated", "logs", "transcript.jsonl")
        self.put_lines(main_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:00Z", "model": "gemini-4", "input_tokens": 5,
                        "output_tokens": 1, "tool_calls": [
                            {"name": "read_file", "args": {"Path": "\"/work/proj/README.md\""}},
                            {"name": "read_file", "args": {"Path": "\"/work/proj/dashboard/README.md\""}},
                        ]})
        c2 = col.Collector(main_p, clock=self.clock, host="agy", cwd="/work/proj")
        c2.poll()
        self.assertEqual({f["path"] for f in c2.snapshot()["files"]}, {"README.md", "dashboard/README.md"})

    def test_fix_loop_revives_finished_subagent(self):
        brain = os.path.join(self.tmp, "b-fix")
        main_p = os.path.join(brain, "m1", ".system_generated", "logs", "transcript.jsonl")
        sub_p = os.path.join(brain, "s1", ".system_generated", "logs", "transcript.jsonl")
        self.put_lines(main_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:00Z", "model": "gemini-4", "input_tokens": 10,
                        "output_tokens": 5, "tool_calls": [
                            {"name": "invoke_subagent", "args": {"Role": "Coder", "TypeName": "self"}},
                        ]},
                       {"step_index": 1, "type": "GENERIC", "status": "DONE",
                        "created_at": "2026-12-10T06:00:01Z",
                        "content": "Created the following subagent:\n{\"conversationId\":\"s1\",\"logAbsoluteUri\":\"file://%s\"}" % urllib.parse.quote(sub_p)})
        self.put_lines(sub_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:05Z", "model": "gemini-4", "input_tokens": 20,
                        "output_tokens": 10, "tool_calls": []})
        c = col.Collector(main_p, clock=self.clock, host="agy")
        ev = c.poll()
        sub = agent(c.snapshot(), "main:s0:t0")
        self.assertEqual(sub["status"], "done")
        self.assertEqual(sub["finished_at"], "2026-12-10T06:00:05Z")

        # Round 1: subagent receives fix-loop message and runs a tool
        self.put_lines(sub_p,
                       {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:10Z", "model": "gemini-4", "input_tokens": 30,
                        "output_tokens": 10, "tool_calls": [
                            {"name": "edit_file", "args": {"Path": "\"/work/proj/x.py\""}},
                        ]})
        ev += c.poll()
        sub = agent(c.snapshot(), "main:s0:t0")
        self.assertEqual(sub["status"], "running")
        self.assertIsNone(sub["finished_at"])
        self.assertEqual(sub["current_action"], "edit_file: x.py")

        # Round 1 finishes
        self.put_lines(sub_p,
                       {"step_index": 2, "type": "GENERIC", "status": "DONE",
                        "created_at": "2026-12-10T06:00:11Z", "content": "Edited"},
                       {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:12Z", "model": "gemini-4", "input_tokens": 10,
                        "output_tokens": 5, "tool_calls": []})
        ev += c.poll()
        snap = c.snapshot()
        sub = agent(snap, "main:s0:t0")
        self.assertEqual(sub["status"], "done")
        self.assertEqual(sub["finished_at"], "2026-12-10T06:00:12Z")
        replay = col.to_state(col.state_from_events(ev, session_id="m1"))
        self.assertEqual(replay["agents"], snap["agents"])

    def test_subagent_error_handling_gaps(self):
        brain = os.path.join(self.tmp, "b-err")
        main_p = os.path.join(brain, "m1", ".system_generated", "logs", "transcript.jsonl")
        sub_err_p = os.path.join(brain, "s-err", ".system_generated", "logs", "transcript.jsonl")
        sub_fail_p = os.path.join(brain, "s-fail", ".system_generated", "logs", "transcript.jsonl")
        self.put_lines(sub_err_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:05Z", "model": "gemini-4", "input_tokens": 99,
                        "output_tokens": 1, "tool_calls": []})
        self.put_lines(sub_fail_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "FAILED",
                        "created_at": "2026-12-10T06:00:06Z", "model": "gemini-4", "input_tokens": 12,
                        "output_tokens": 0, "tool_calls": []})
        self.put_lines(main_p,
                       {"step_index": 0, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T06:00:00Z", "model": "gemini-4", "input_tokens": 10,
                        "output_tokens": 5, "tool_calls": [
                            {"name": "invoke_subagent", "args": {"Role": "BadSpawn"}},
                            {"name": "invoke_subagent", "args": {"Role": "FailingTurn"}},
                        ]},
                       {"step_index": 1, "type": "GENERIC", "status": "ERROR",
                        "created_at": "2026-12-10T06:00:01Z",
                        "content": "Error: spawn failed {\"conversationId\":\"s-err\",\"logAbsoluteUri\":\"file://%s\"}" % urllib.parse.quote(sub_err_p)},
                       {"step_index": 2, "type": "GENERIC", "status": "DONE",
                        "created_at": "2026-12-10T06:00:02Z",
                        "content": "Created the following subagent:\n{\"conversationId\":\"s-fail\",\"logAbsoluteUri\":\"file://%s\"}" % urllib.parse.quote(sub_fail_p)})
        c = col.Collector(main_p, clock=self.clock, host="agy")
        ev = c.poll()
        snap = c.snapshot()
        self.assertEqual(agent(snap, "main:s0:t0")["status"], "error")
        self.assertEqual([e for e in ev if e["type"] == "agent_started" and e["agent"] == "main:s0:t0"], [])
        self.assertEqual(agent(snap, "main:s0:t1")["status"], "error")
        self.assertEqual(snap["totals"]["tokens"]["input"], 22)   # 10 (main) + 12 (s-fail), never 99 (s-err)


if __name__ == "__main__":
    unittest.main()
