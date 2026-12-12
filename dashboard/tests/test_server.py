"""Tests for dashboard/server.py. Run from the repo root:
    python3 -m unittest discover dashboard/tests

Isolation: every in-process test passes explicit state, projects and static dirs and uses port 0.
The real state dir, ~/.claude and port 8765 are never touched; CLAUDE_CODE_SESSION_ID is never read.
"""
import http.client
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.normpath(os.path.join(HERE, os.pardir))
FIX = os.path.join(HERE, "fixtures", "basic")
AGY_FIX = os.path.join(HERE, "fixtures", "agy")
SERVER_PY = os.path.join(DASH, "server.py")

if DASH not in sys.path:
    sys.path.insert(0, DASH)


def _load(name):
    spec = importlib.util.spec_from_file_location(name + "_under_test", os.path.join(DASH, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = _load("server")
store_mod = server.store_mod
collector = server.collector

INDEX = ('<!DOCTYPE html><html><head><style nonce="__CSP_NONCE__"></style></head><body>'
         '<script nonce="__CSP_NONCE__">const TOKEN="__DASH_TOKEN__";</script>__CSP_NONCE__</body></html>')


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def put(path, text):
    with open(path, "w") as f:
        f.write(text)


def make_projects(tmp, cwd_dir="-work-proj"):
    """<tmp>/projects/<cwd_dir>/sess-basic.jsonl (+ sess-basic/subagents) copied from the fixture."""
    proj = os.path.join(tmp, "projects", cwd_dir)
    os.makedirs(proj)
    shutil.copy(os.path.join(FIX, "sess-basic.jsonl"), proj)
    shutil.copytree(os.path.join(FIX, "sess-basic"), os.path.join(proj, "sess-basic"))
    return os.path.join(tmp, "projects"), proj


def make_static(tmp):
    d = os.path.join(tmp, "static")
    os.makedirs(d)
    put(os.path.join(d, "index.html"), INDEX)
    return d


def tiny_session(proj, sid, n=2):
    """A small valid transcript for session ``sid`` (needs lines carrying that sessionId)."""
    lines = []
    for i in range(n):
        lines.append(json.dumps({"type": "assistant", "uuid": "%s-%d" % (sid, i), "sessionId": sid,
                                 "timestamp": "2026-02-01T10:00:0%dZ" % i, "cwd": "/work/proj",
                                 "message": {"id": "msg_%s_%d" % (sid, i), "model": "claude-opus-5-5",
                                             "content": [{"type": "text", "text": "x"}],
                                             "usage": {"input_tokens": 7, "output_tokens": 3}}}))
    p = os.path.join(proj, sid + ".jsonl")
    put(p, "\n".join(lines) + "\n")
    return p


class Base(unittest.TestCase):
    session = "sess-basic"
    saving = True
    start_http = True

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dash-srv-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.projects, self.proj = make_projects(self.tmp)
        self.state = os.path.join(self.tmp, "state")
        self.static = make_static(self.tmp)
        self.clock = Clock()
        self.app = self.make_app()
        self.httpd = None
        if self.start_http:
            self.httpd = server.make_server(self.app, 0)
            self.port = self.app.port
            self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                           daemon=True)
            self.thread.start()
            self.addCleanup(self.stop_http)

    def make_app(self, **kw):
        args = dict(state_dir=self.state, projects_dir=self.projects, session_id=self.session,
                    cwd="/work/proj", static_dir=self.static, saving=self.saving, clock=self.clock,
                    on_fatal=lambda reason: None)
        args.update(kw)
        return server.Dashboard(**args)

    def stop_http(self):
        self.app.close()
        self.httpd.shutdown()
        self.thread.join(5)
        self.httpd.server_close()

    def req(self, method, path, body=None, headers=None, host="auto"):
        h = dict(headers or {})
        if host == "auto":
            h["Host"] = "127.0.0.1:%d" % self.port
        elif host is not None:
            h["Host"] = host
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            if host is None:
                conn.putrequest(method, path, skip_host=True)
                for k, v in h.items():
                    conn.putheader(k, v)
                conn.endheaders()
            else:
                conn.request(method, path, body=body, headers=h)
            r = conn.getresponse()
            data = r.read()
            return r.status, r.headers, data
        finally:
            conn.close()

    def get_json(self, path, **kw):
        status, headers, data = self.req("GET", path, **kw)
        return status, json.loads(data.decode("utf-8")), headers

    def token(self):
        return {"X-Dash-Token": self.app.token}

    def saved_run(self, session="s-old"):
        w = self.app.store.start_run(session, None)
        w.close()
        return w.run_id


class TestHealthAndState(Base):
    def test_health_shape_and_version(self):
        status, body, _ = self.get_json("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"app": "agent-team-dashboard", "version": server.VERSION,
                                "pid": os.getpid(), "host": "claude"})

    def test_state_is_folded_fixture(self):
        self.app.tick()
        status, snap, _ = self.get_json("/state")
        self.assertEqual(status, 200)
        self.assertEqual(snap["schema"], 1)
        self.assertEqual([a["id"] for a in snap["agents"]][0], "main")
        self.assertEqual({a["id"] for a in snap["agents"]}, {"main", "tu_agent1", "tu_nested"})
        self.assertEqual(snap["totals"]["tokens"]["total"], 5507)
        self.assertEqual(snap["run"]["status"], "running")
        srv = snap["server"]
        self.assertEqual(set(srv), {"version", "mode", "session_id", "transcript", "guessed", "candidates",
                                    "run_id", "saving", "error"})
        self.assertEqual((srv["mode"], srv["session_id"], srv["guessed"], srv["saving"], srv["error"]),
                         ("live", "sess-basic", False, True, None))
        self.assertTrue(srv["transcript"].endswith("sess-basic.jsonl"))
        self.assertTrue(store_mod.valid_run_id(srv["run_id"]))
        self.assertEqual(srv["candidates"][0]["session_id"], "sess-basic")
        for k in ("session_id", "transcript", "mtime"):
            self.assertIn(k, srv["candidates"][0])

    def test_state_before_first_tick_is_empty_not_error(self):
        status, snap, _ = self.get_json("/state")
        self.assertEqual(status, 200)
        self.assertEqual(snap["run"]["status"], "empty")
        self.assertEqual(snap["agents"], [])

    def test_replay_equals_live(self):
        self.app.tick()
        _, live, _ = self.get_json("/state")
        _, replay, _ = self.get_json("/runs/" + live["server"]["run_id"])
        self.assertEqual(replay["agents"], live["agents"])
        self.assertEqual(replay["totals"], live["totals"])
        self.assertEqual(replay["files"], live["files"])
        self.assertEqual(replay["graph"], live["graph"])
        self.assertEqual(replay["server"]["mode"], "replay")
        self.assertEqual(replay["server"]["run_id"], live["server"]["run_id"])
        self.assertTrue(replay["server"]["live"])


class TestNoTranscript(unittest.TestCase):
    def test_empty_state_with_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "projects"))
            app = server.Dashboard(state_dir=os.path.join(tmp, "s"), projects_dir=os.path.join(tmp, "projects"),
                                   cwd="/nowhere", static_dir=tmp)
            self.assertEqual(app.tick(), [])
            snap = app.live_state()
            self.assertEqual(snap["schema"], 1)
            self.assertEqual(snap["agents"], [])
            self.assertEqual(snap["run"]["status"], "empty")
            self.assertEqual(snap["server"]["error"], "no transcript found")
            self.assertIsNone(snap["server"]["transcript"])
            self.assertIsNone(snap["server"]["run_id"])
            self.assertEqual(app.tick(), [])
            self.assertEqual(app.live_state()["server"]["error"], "no transcript found")   # not repeated
            self.assertEqual(app.store.list_runs(), [])


class TestBinding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dash-bind-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.projects, self.proj = make_projects(self.tmp)
        self.state = os.path.join(self.tmp, "state")

    def app(self, **kw):
        args = dict(state_dir=self.state, projects_dir=self.projects, cwd="/work/proj", static_dir=self.tmp)
        args.update(kw)
        return server.Dashboard(**args)

    def test_encode_cwd(self):
        self.assertEqual(server.encode_cwd("/home/ty/Documents/Agent Team"), "-home-ty-Documents-Agent-Team")
        self.assertEqual(server.encode_cwd("/a.b_c/d"), "-a-b-c-d")

    def test_guess_newest_top_level_transcript_of_cwd(self):
        old = tiny_session(self.proj, "sess-older")
        os.utime(old, (1000, 1000))
        other = os.path.join(self.projects, "-other-proj")
        os.makedirs(other)
        newer_elsewhere = tiny_session(other, "sess-elsewhere")
        os.utime(newer_elsewhere, (time.time() + 500, time.time() + 500))   # newest of all, wrong project
        os.makedirs(os.path.join(self.proj, "sess-basic", "subagents"), exist_ok=True)
        app = self.app()
        app.tick()
        info = app.live_state()["server"]
        self.assertTrue(info["guessed"])
        self.assertEqual(info["session_id"], "sess-basic")
        self.assertIsNone(info["error"])
        ids = [c["session_id"] for c in info["candidates"]]
        self.assertIn("sess-older", ids)
        self.assertNotIn("sess-elsewhere", ids)
        self.assertNotIn("agent-a1", ids)                  # subagent files are not top level
        self.assertEqual(ids, sorted(ids, key=lambda i: -next(c["mtime"] for c in info["candidates"]
                                                              if c["session_id"] == i)))

    def test_explicit_session_is_not_guessed(self):
        app = self.app(session_id="sess-basic")
        app.tick()
        self.assertFalse(app.live_state()["server"]["guessed"])

    def test_missing_session_falls_back_flagged_then_rebinds_when_it_appears(self):
        app = self.app(session_id="sess-later")
        app.tick()
        info = app.live_state()["server"]
        self.assertTrue(info["guessed"])
        self.assertEqual(info["session_id"], "sess-basic")
        self.assertIn("sess-later", info["error"])
        tiny_session(self.proj, "sess-later")
        app.tick()
        info = app.live_state()["server"]
        self.assertFalse(info["guessed"])
        self.assertEqual(info["session_id"], "sess-later")
        self.assertIsNone(info["error"])

    def test_transcript_flag(self):
        path = os.path.join(self.proj, "sess-basic.jsonl")
        app = self.app(transcript=path)
        app.tick()
        info = app.live_state()["server"]
        self.assertEqual((info["session_id"], info["guessed"], info["transcript"]), ("sess-basic", False, path))

    def test_session_id_is_validated_before_glob(self):
        for bad in ("*", "../x", "a/b", "", "sess-*", "[a]", "x" * 200, None):
            self.assertIsNone(server.find_transcript(self.projects, bad), bad)
        self.assertEqual(os.path.basename(server.find_transcript(self.projects, "sess-basic")), "sess-basic.jsonl")
        app = self.app(session_id="*")
        self.assertIsNone(app.requested)                   # an invalid id is not used as a pattern

    def test_does_not_read_env_session(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-env"}):
            os.utime(tiny_session(self.proj, "sess-env"), (1000, 1000))   # older than sess-basic
            app = self.app()
            app.tick()
            self.assertNotEqual(app.live_state()["server"]["session_id"], "sess-env")

    def test_default_projects_dir_env(self):
        with mock.patch.dict(os.environ, {server.PROJECTS_ENV: "/x/projects"}):
            self.assertEqual(server.default_projects_dir(), "/x/projects")


class TestSaving(Base):
    def test_incremental_append_and_summary(self):
        # a copy of the fixture grown line by line
        proj = os.path.join(self.tmp, "p2", "-work-proj")
        os.makedirs(proj)
        with open(os.path.join(FIX, "sess-basic.jsonl")) as f:
            lines = f.read().splitlines(True)
        path = os.path.join(proj, "sess-basic.jsonl")
        put(path, "".join(lines[:3]))
        app = self.make_app(projects_dir=os.path.join(self.tmp, "p2"), state_dir=os.path.join(self.tmp, "s2"))
        self.addCleanup(app.close)
        first = app.tick()
        self.assertTrue(first)
        run_id = app.live_state()["server"]["run_id"]
        saved = app.store.load_events(run_id)
        self.assertEqual(len(saved), len(first))
        self.assertFalse(app.store.get_summary(run_id)["partial"])   # no agents in the backlog
        with open(path, "a") as f:
            f.write("".join(lines[3:]))
        shutil.rmtree(os.path.join(proj, "sess-basic"), ignore_errors=True)
        shutil.copytree(os.path.join(FIX, "sess-basic"), os.path.join(proj, "sess-basic"))
        more = app.tick()
        self.assertTrue(more)
        self.assertEqual(app.live_state()["server"]["run_id"], run_id)   # same run
        self.assertEqual(len(app.store.load_events(run_id)), len(first) + len(more))
        s = app.store.get_summary(run_id)
        self.assertEqual(s["agents"], 2)
        self.assertEqual(s["tokens"], 5507)
        self.assertTrue(s["live"])
        self.assertIsNone(s["ended"])

    def test_backlog_with_agents_is_partial(self):
        self.app.tick()
        runs = self.get_json("/runs")[1]["runs"]
        self.assertEqual(len(runs), 1)
        self.assertTrue(runs[0]["partial"])
        self.assertTrue(runs[0]["live"])
        self.assertEqual(runs[0]["session_id"], "sess-basic")
        self.assertEqual(runs[0]["cwd"], "/work/proj")
        for k in ("run_id", "started", "ended", "agents", "tokens", "cost_usd", "errors"):
            self.assertIn(k, runs[0])

    def test_saved_events_hold_no_prompt_text(self):
        self.app.tick()
        run_id = self.app.live_state()["server"]["run_id"]
        with open(os.path.join(self.app.store.runs_dir, run_id, "events.jsonl")) as f:
            self.assertNotIn("SECRET PROMPT", f.read())

    def test_close_finalizes_run(self):
        self.app.tick()
        run_id = self.app.live_state()["server"]["run_id"]
        self.app.close()
        s = self.app.store.get_summary(run_id)
        self.assertFalse(s["live"])
        self.assertIsNotNone(s["ended"])
        self.assertEqual(s["tokens"], 5507)


class TestNoSave(Base):
    saving = False

    def test_no_save_writes_nothing(self):
        self.app.tick()
        info = self.get_json("/state")[1]["server"]
        self.assertFalse(info["saving"])
        self.assertIsNone(info["run_id"])
        self.assertEqual(self.get_json("/runs")[1], {"runs": []})
        self.assertEqual(os.listdir(os.path.join(self.state, "runs")), [])

    def test_parse_flag(self):
        self.assertTrue(server.parse_args(["--no-save"]).no_save)


class TestHostCheck(Base):
    def test_bad_host_403_on_every_route(self):
        self.app.tick()
        for host in ("evil.example", "127.0.0.1:1", "127.0.0.1", "localhost", "localhost:%d.evil.com" % self.port,
                     "0.0.0.0:%d" % self.port):
            for method, path in (("GET", "/"), ("GET", "/health"), ("GET", "/state"), ("GET", "/runs"),
                                 ("GET", "/runs/20260101-000000-aaaaaa"), ("DELETE", "/runs/20260101-000000-aaaaaa"),
                                 ("POST", "/bind"), ("POST", "/stop"), ("GET", "/nope")):
                status, _, data = self.req(method, path, host=host, headers=self.token())
                self.assertEqual(status, 403, (host, method, path))
                self.assertIn("error", json.loads(data))

    def test_missing_host_403(self):
        self.assertEqual(self.req("GET", "/health", host=None)[0], 403)

    def test_good_hosts(self):
        for host in ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port, "LOCALHOST:%d" % self.port):
            self.assertEqual(self.req("GET", "/health", host=host)[0], 200, host)

    def test_foreign_origin_cannot_mutate(self):
        rid = self.saved_run()
        h = dict(self.token(), Origin="http://evil.example")
        self.assertEqual(self.req("DELETE", "/runs/" + rid, headers=h)[0], 403)
        h = dict(self.token(), Origin="http://127.0.0.1:%d" % self.port)
        self.assertEqual(self.req("DELETE", "/runs/" + rid, headers=h)[0], 200)


class TestHeadersAndRouting(Base):
    EXPECT = ("Content-Security-Policy", "X-Content-Type-Options", "Cache-Control", "Referrer-Policy")

    def check_headers(self, headers, nonce=None):
        csp = headers["Content-Security-Policy"]
        m = re.fullmatch(r"default-src 'self'; script-src 'nonce-([^']+)'; style-src 'self' 'nonce-([^']+)'; "
                         r"img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                         r"form-action 'none'", csp)
        self.assertIsNotNone(m, csp)
        self.assertEqual(m.group(1), m.group(2))
        if nonce:
            self.assertEqual(m.group(1), nonce)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")

    def test_page_nonce_and_token_substituted(self):
        status, headers, data = self.req("GET", "/")
        html = data.decode()
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertNotIn("__CSP_NONCE__", html)
        self.assertNotIn("__DASH_TOKEN__", html)
        self.assertIn('const TOKEN="%s"' % self.app.token, html)
        nonce = re.search(r'<script nonce="([^"]+)"', html).group(1)
        self.assertEqual(html.count(nonce), 3)             # every occurrence got the same nonce
        self.check_headers(headers, nonce)

    def test_fresh_nonce_per_response(self):
        a = re.search(r"nonce-([^']+)", self.req("GET", "/")[1]["Content-Security-Policy"]).group(1)
        b = re.search(r"nonce-([^']+)", self.req("GET", "/")[1]["Content-Security-Policy"]).group(1)
        self.assertNotEqual(a, b)

    def test_missing_index_is_json_404(self):
        os.unlink(os.path.join(self.static, "index.html"))
        status, headers, data = self.req("GET", "/")
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(data))
        self.check_headers(headers)

    def test_security_headers_on_every_response(self):
        rid = self.saved_run()
        cases = [("GET", "/health", None, {}), ("GET", "/state", None, {}), ("GET", "/runs", None, {}),
                 ("GET", "/runs/" + rid, None, {}), ("GET", "/nope", None, {}), ("GET", "/runs/bad", None, {}),
                 ("GET", "/runs/20260101-000000-aaaaaa", None, {}), ("DELETE", "/runs/" + rid, None, {}),
                 ("PUT", "/state", None, {}), ("POST", "/bind", "{}", self.token())]
        for method, path, body, h in cases:
            status, headers, data = self.req(method, path, body=body, headers=h)
            self.check_headers(headers)
            json.loads(data)
        status, headers, _ = self.req("GET", "/health", host="evil")
        self.check_headers(headers)

    def test_unknown_routes_404_and_no_listing(self):
        for path in ("/nope", "/static/", "/static/index.html", "/dashboard/", "/runs/x/y", "//etc/passwd",
                     "/..%2f..%2fetc/passwd", "/index.html", "/runs/../state", "/state/", "/health/"):
            status, _, data = self.req("GET", path)
            self.assertEqual(status, 404, path)
            self.assertEqual(json.loads(data), {"error": "not found"})

    def test_wrong_method_is_405_json(self):
        for method, path in (("PUT", "/state"), ("POST", "/health"), ("DELETE", "/runs"), ("PATCH", "/"),
                             ("OPTIONS", "/state"), ("GET", "/bind"), ("GET", "/stop")):
            status, _, data = self.req(method, path, headers=self.token())
            self.assertEqual(status, 405, (method, path))
            self.assertIn("error", json.loads(data))

    def test_malformed_requests_get_json_and_headers(self):
        for raw, want in ((b"BREW / HTTP/1.1\r\nHost: x\r\n\r\n", 501), (b"GET / HTTP/9.9\r\n\r\n", 505)):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                s.sendall(raw)
                buf = b""
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
            head, _, body = buf.partition(b"\r\n\r\n")
            if want == 505:                                 # http.server answers an unknown version HTTP/0.9 style
                body = head if not body else body
            else:
                self.assertIn(b" %d " % want, head.split(b"\r\n")[0])
                self.assertIn(b"Content-Security-Policy", head)
            self.assertIn("error", json.loads(body))


class TestRunsAndDelete(Base):
    def test_runs_newest_first_and_replay_errors(self):
        a = store_mod.Store(self.state)
        for rid in ("20260101-000000-aaaaaa", "20260102-000000-bbbbbb"):
            d = os.path.join(a.runs_dir, rid)
            os.makedirs(d)
        status, body, _ = self.get_json("/runs")
        self.assertEqual([r["run_id"] for r in body["runs"]], ["20260102-000000-bbbbbb", "20260101-000000-aaaaaa"])
        self.assertEqual(self.get_json("/runs/20260102-000000-bbbbbb")[0], 200)
        self.assertEqual(self.get_json("/runs/20260103-000000-cccccc")[0], 404)
        for bad in ("..", "x", "20260101-000000-ABCDEF", "a" * 300, "", "%2e%2e"):
            status, body, _ = self.get_json("/runs/" + bad)
            self.assertEqual(status, 400, bad)
            self.assertIn("error", body)

    def test_replay_of_finished_run_reports_ended(self):
        self.app.tick()
        run_id = self.app.live_state()["server"]["run_id"]
        with self.app.lock:
            self.app._close_writer()                        # finish the run, keep the socket open
        snap = self.get_json("/runs/" + run_id)[1]
        self.assertEqual(snap["run"]["status"], "ended")
        self.assertFalse(snap["server"]["live"])
        self.assertTrue(snap["server"]["partial"])
        self.assertEqual(snap["agents"][0]["status"], "done")

    def test_delete_requires_token(self):
        rid = self.saved_run()
        self.assertEqual(self.req("DELETE", "/runs/" + rid)[0], 403)
        self.assertEqual(self.req("DELETE", "/runs/" + rid, headers={"X-Dash-Token": "wrong"})[0], 403)
        self.assertEqual(self.req("DELETE", "/runs/" + rid, headers={"X-Dash-Token": ""})[0], 403)
        self.assertTrue(os.path.isdir(os.path.join(self.app.store.runs_dir, rid)))

    def test_valid_delete(self):
        keep, gone = self.saved_run(), None
        time.sleep(0.01)
        gone = self.saved_run()
        status, headers, data = self.req("DELETE", "/runs/" + gone, headers=self.token())
        self.assertEqual((status, json.loads(data)), (200, {"deleted": gone}))
        self.assertFalse(os.path.exists(os.path.join(self.app.store.runs_dir, gone)))
        self.assertTrue(os.path.isdir(os.path.join(self.app.store.runs_dir, keep)))
        self.assertEqual(self.req("DELETE", "/runs/" + gone, headers=self.token())[0], 404)

    def test_delete_error_order_and_codes(self):
        self.app.tick()
        live = self.app.live_state()["server"]["run_id"]
        self.assertEqual(self.req("DELETE", "/runs/" + live, headers=self.token())[0], 409)
        self.assertTrue(os.path.isdir(os.path.join(self.app.store.runs_dir, live)))
        self.assertEqual(self.req("DELETE", "/runs/20260101-000000-aaaaaa", headers=self.token())[0], 404)
        for bad in ("..", "abc", "20260101-000000-ZZZZZZ"):
            self.assertEqual(self.req("DELETE", "/runs/" + bad, headers=self.token())[0], 400, bad)
        self.assertEqual(self.req("DELETE", "/runs/", headers=self.token())[0], 400)
        self.assertEqual(self.req("DELETE", "/runs/..", headers=self.token())[0], 400)

    def test_symlink_run_refused(self):
        target = os.path.join(self.tmp, "precious")
        os.makedirs(target)
        put(os.path.join(target, "keep"), "x")
        rid = "20260101-000000-aaaaaa"
        os.symlink(target, os.path.join(self.app.store.runs_dir, rid))
        self.assertEqual(self.req("DELETE", "/runs/" + rid, headers=self.token())[0], 400)
        self.assertEqual(self.get_json("/runs/" + rid)[0], 400)
        self.assertTrue(os.path.exists(os.path.join(target, "keep")))


class TestBind(Base):
    def test_bind_requires_token_and_valid_id(self):
        body = json.dumps({"session_id": "sess-basic"})
        self.assertEqual(self.req("POST", "/bind", body=body, headers={"Content-Length": str(len(body))})[0], 403)
        for bad in ('{"session_id": "*"}', '{"session_id": "../x"}', "{}", "[]", "nope", '{"session_id": 5}'):
            status, _, data = self.req("POST", "/bind", body=bad, headers=self.token())
            self.assertEqual(status, 400, bad)
        status, _, data = self.req("POST", "/bind", body='{"session_id": "sess-none"}', headers=self.token())
        self.assertEqual(status, 404)

    def test_bind_switches_and_closes_previous_run(self):
        self.app.tick()
        first = self.app.live_state()["server"]["run_id"]
        tiny_session(self.proj, "sess-two")
        status, _, data = self.req("POST", "/bind", body='{"session_id": "sess-two"}', headers=self.token())
        out = json.loads(data)
        self.assertEqual((status, out["bound"], out["changed"]), (200, "sess-two", True))
        self.app.tick()
        info = self.get_json("/state")[1]["server"]
        self.assertEqual((info["session_id"], info["guessed"]), ("sess-two", False))
        self.assertNotEqual(info["run_id"], first)
        runs = {r["run_id"]: r for r in self.get_json("/runs")[1]["runs"]}
        self.assertFalse(runs[first]["live"])
        self.assertIsNotNone(runs[first]["ended"])
        self.assertTrue(runs[info["run_id"]]["live"])
        # binding the same session again keeps the run
        status, _, data = self.req("POST", "/bind", body='{"session_id": "sess-two"}', headers=self.token())
        self.assertFalse(json.loads(data)["changed"])
        self.assertEqual(self.get_json("/state")[1]["server"]["run_id"], info["run_id"])

    def test_oversize_body_rejected(self):
        body = '{"session_id": "%s"}' % ("a" * 20000)
        self.assertEqual(self.req("POST", "/bind", body=body, headers=self.token())[0], 400)


class TestStopEndpoint(Base):
    def test_stop_requires_token_and_origin(self):
        self.assertEqual(self.req("POST", "/stop")[0], 403)
        self.assertEqual(self.req("POST", "/stop", headers={"X-Dash-Token": "wrong"})[0], 403)
        h = dict(self.token(), Origin="http://evil.example")
        self.assertEqual(self.req("POST", "/stop", headers=h)[0], 403)
        self.assertFalse(self.app.stop_event.is_set())

    def test_stop_shuts_down_server_cleanly(self):
        status, headers, data = self.req("POST", "/stop", headers=self.token())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"stopping": True})
        self.assertIn("Content-Security-Policy", headers)
        self.assertTrue(self.app.stop_event.is_set())
        self.assertIn("/stop", self.app.exit_reason)
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def test_index_has_stop_button_and_endpoint(self):
        with open(os.path.join(DASH, "static", "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="stop-dash"', html)
        self.assertIn("fetchStatus('/stop'", html)


class TestCollectorThread(Base):
    def test_thread_polls_and_stops(self):
        self.clock = time.monotonic
        app = self.make_app(clock=time.monotonic, state_dir=os.path.join(self.tmp, "s3"))
        app.watch_interval = 0.05
        app.start()
        try:
            end = time.time() + 5
            while time.time() < end and app.live_state()["run"]["status"] == "empty":
                time.sleep(0.05)
            snap = app.live_state()
            self.assertEqual(len(snap["agents"]), 3)
            self.assertTrue(snap["server"]["run_id"])
        finally:
            app.close()
        for t in app.threads:
            t.join(3)
            self.assertFalse(t.is_alive())

    def test_poll_interval_backs_off_when_idle(self):
        self.app.tick()
        self.assertEqual(self.app.poll_interval(), 1.0)
        self.clock.t += 31
        self.assertEqual(self.app.poll_interval(), 2.0)


class TestLimits(unittest.TestCase):
    def test_limit_reason(self):
        self.assertIsNone(server.limit_reason(None, 100, 50))
        self.assertIsNone(server.limit_reason(100, 104.9, 50))
        self.assertIn("pass", server.limit_reason(100, 105.1, 50))
        self.assertIn("RSS", server.limit_reason(None, 100, 301))
        self.assertIsNone(server.limit_reason(None, 100, 299, max_rss=300))

    def make(self, **kw):
        tmp = tempfile.mkdtemp(prefix="dash-lim-")
        self.addCleanup(shutil.rmtree, tmp, True)
        projects, _ = make_projects(tmp)
        args = dict(state_dir=os.path.join(tmp, "s"), projects_dir=projects, session_id="sess-basic",
                    static_dir=tmp, cwd="/work/proj")
        args.update(kw)
        return server.Dashboard(**args)

    def test_slow_pass_triggers_fatal(self):
        clock, fatal = Clock(), []
        app = self.make(clock=clock, on_fatal=fatal.append)
        app.tick()
        self.assertEqual(fatal, [])
        real = app.collector.poll

        def slow():
            clock.t += 6
            return real()
        app.collector.poll = slow
        app.tick()
        self.assertEqual(len(fatal), 1)
        self.assertIn("pass", fatal[0])

    def test_watchdog_thread_catches_rss_and_stuck_pass(self):
        fatal = threading.Event()
        reasons = []
        app = self.make(rss_func=lambda: 999.0, on_fatal=lambda r: (reasons.append(r), fatal.set()))
        app.watch_interval = 0.02
        t = threading.Thread(target=app._watchdog, daemon=True)
        t.start()
        self.assertTrue(fatal.wait(3))
        self.assertIn("RSS", reasons[0])
        t.join(3)
        fatal2, reasons2, clock = threading.Event(), [], Clock()
        app2 = self.make(clock=clock, rss_func=lambda: 10.0, on_fatal=lambda r: (reasons2.append(r), fatal2.set()))
        app2.watch_interval = 0.02
        app2.pass_started = clock.t - 6                     # a pass stuck for 6 s
        t2 = threading.Thread(target=app2._watchdog, daemon=True)
        t2.start()
        self.assertTrue(fatal2.wait(3))
        self.assertIn("pass", reasons2[0])
        t2.join(3)

    def test_idle_exit(self):
        clock = Clock()
        app = self.make(clock=clock, idle_exit_seconds=100, on_fatal=lambda r: None)
        self.assertFalse(app.idle_exit_due())
        clock.t += 99
        self.assertFalse(app.idle_exit_due())
        clock.t += 2
        self.assertTrue(app.idle_exit_due())                # 101 s: no request and no live run
        app.touch()
        self.assertFalse(app.idle_exit_due())               # a request resets it
        clock.t += 101
        self.assertTrue(app.idle_exit_due())
        app.last_event = clock.t - 10                       # transcript activity = live run
        self.assertFalse(app.idle_exit_due())

    def test_idle_exit_shuts_httpd_down(self):
        clock = Clock()
        app = self.make(clock=clock, idle_exit_seconds=10, on_fatal=lambda r: None)
        httpd = server.make_server(app, 0)
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        clock.t += 11
        self.assertTrue(app.idle_exit_due())
        app.request_shutdown("idle")
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(app.exit_reason, "idle")
        app.close()

    def test_log_cap(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "server.log")
            put(p, "x" * 1000)
            self.assertFalse(server.cap_log(p))
            self.assertEqual(os.path.getsize(p), 1000)
            put(p, "x" * (server.LOG_CAP_BYTES + 1))
            self.assertTrue(server.cap_log(p))
            self.assertEqual(os.path.getsize(p), 0)
            self.assertFalse(server.cap_log(os.path.join(d, "missing.log")))


class TestStopAndPid(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dash-stop-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)

    def test_cmdline_check(self):
        self.assertTrue(server.cmdline_is_server("python3\0/x/dashboard/server.py\0--session\0a"))
        self.assertTrue(server.cmdline_is_server("/usr/bin/python3\0server.py\0"))
        for bad in ("", None, "python3\0other.py", "python3\0/x/myserver.py", "bash\0-c\0echo server.py",
                    "python3\0-m\0http.server"):
            self.assertFalse(server.cmdline_is_server(bad), bad)

    def test_stop_refuses_pid_with_other_cmdline(self):
        put(server.pidfile_path(self.state), "4242\n")
        kills = []
        ok, msg = server.stop_server(self.state, cmdline_func=lambda pid: "python3\0other.py\0",
                                     kill=lambda *a: kills.append(a))
        self.assertFalse(ok)
        self.assertEqual(kills, [])
        self.assertIn("nothing killed", msg)
        self.assertFalse(os.path.exists(server.pidfile_path(self.state)))   # stale file cleaned up

    def test_stop_kills_matching_pid_and_removes_files(self):
        put(server.pidfile_path(self.state), "4242\n")
        put(server.infofile_path(self.state), "{}")
        alive = {"v": True}

        def cmdline(pid):
            return "python3\0/x/server.py\0" if alive["v"] else None

        def kill(pid, sig):
            if sig == signal.SIGTERM:
                alive["v"] = False
        calls = []
        ok, msg = server.stop_server(self.state, cmdline_func=cmdline,
                                     kill=lambda pid, sig: (calls.append((pid, sig)), kill(pid, sig)))
        self.assertTrue(ok, msg)
        self.assertEqual(calls[0], (4242, signal.SIGTERM))
        self.assertFalse(os.path.exists(server.pidfile_path(self.state)))
        self.assertFalse(os.path.exists(server.infofile_path(self.state)))

    def test_stop_without_pidfile_or_with_garbage(self):
        self.assertTrue(server.stop_server(self.state)[0])
        put(server.pidfile_path(self.state), "not a number")
        self.assertTrue(server.stop_server(self.state)[0])

    def test_stop_never_kills_self_or_init(self):
        kills = []
        for pid in (os.getpid(), 1, 0):
            ok, _ = server.stop_pid(pid, cmdline_func=lambda p: "python3\0server.py", kill=lambda *a: kills.append(a))
            self.assertFalse(ok)
        self.assertEqual(kills, [])

    def test_remove_pidfile_only_for_owner(self):
        put(server.pidfile_path(self.state), "111\n")
        self.assertFalse(server.remove_pidfile(self.state, only_pid=222))
        self.assertTrue(os.path.exists(server.pidfile_path(self.state)))
        self.assertTrue(server.remove_pidfile(self.state, only_pid=111))

    def test_pidfile_modes(self):
        server.write_pidfile(self.state, 1234, "tok")
        for p in (server.pidfile_path(self.state), server.infofile_path(self.state)):
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
        with open(server.infofile_path(self.state)) as f:
            self.assertEqual(json.load(f)["token"], "tok")


class TestLaunchLogic(Base):
    def opts(self, **kw):
        o = server.parse_args([])
        for k, v in kw.items():
            setattr(o, k, v)
        return o

    def test_probe_kinds(self):
        self.assertEqual(server.probe(self.port)[0], "ours")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
        s.close()
        self.assertEqual(server.probe(free), ("free", None))
        other = socket.socket()
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        self.addCleanup(other.close)
        stop = threading.Event()

        def accept_and_close():
            other.settimeout(0.2)
            while not stop.is_set():
                try:
                    c, _ = other.accept()
                    c.close()
                except OSError:
                    pass
        t = threading.Thread(target=accept_and_close, daemon=True)
        t.start()
        self.addCleanup(t.join, 2)
        self.addCleanup(stop.set)
        self.assertEqual(server.probe(other.getsockname()[1])[0], "other")

    def test_plan_launch(self):
        health = {"app": server.APP, "version": server.VERSION, "pid": 5}
        self.assertEqual(server.plan_launch("free", None), "start")
        self.assertEqual(server.plan_launch("ours", health), "reuse")
        self.assertEqual(server.plan_launch("ours", dict(health, version="0.0.0")), "replace")
        self.assertEqual(server.plan_launch("ours", health, version="9.9"), "replace")
        self.assertEqual(server.plan_launch("other", None), "blocked")

    def test_port_in_use_by_same_version_is_reused_without_spawning(self):
        with mock.patch.object(server.subprocess, "Popen") as popen:
            line = server.launch(self.opts(), self.port, self.state)
        self.assertEqual(line, "http://127.0.0.1:%d/" % self.port)
        popen.assert_not_called()

    def test_reuse_rebinds_to_the_new_session(self):
        tiny_session(self.proj, "sess-two")
        self.app.tick()
        server.write_pidfile(self.state, self.port, self.app.token)   # the running server's token file
        line = server.launch(self.opts(session="sess-two"), self.port, self.state)
        self.assertEqual(line, "http://127.0.0.1:%d/" % self.port)
        self.app.tick()
        self.assertEqual(self.get_json("/state")[1]["server"]["session_id"], "sess-two")

    def test_reuse_without_token_file_still_prints_url_with_reason(self):
        line = server.launch(self.opts(session="sess-basic"), self.port, os.path.join(self.tmp, "other-state"))
        self.assertTrue(line.startswith("http://127.0.0.1:%d/ (could not switch" % self.port), line)
        self.assertNotIn("\n", line)

    def test_blocked_by_other_program(self):
        with mock.patch.object(server, "probe", return_value=("other", None)):
            line = server.launch(self.opts(), 8765, self.state)
        self.assertTrue(line.startswith("dashboard unavailable: port 8765 is in use by another program"))

    def test_version_mismatch_replaces_old_server(self):
        calls = {"stop": [], "popen": []}
        old = {"app": server.APP, "version": "0.0.1", "pid": 12345}
        new = {"app": server.APP, "version": server.VERSION, "pid": 999}
        answers = iter([("ours", old), ("free", None), ("ours", new), ("ours", new)])

        class FakeProc:
            pid = 999
            returncode = None

            def poll(self):
                return None

        def fake_popen(cmd, **kw):
            calls["popen"].append((cmd, kw))
            return FakeProc()
        with mock.patch.object(server, "probe", side_effect=lambda *a, **k: next(answers)), \
                mock.patch.object(server, "stop_pid", side_effect=lambda pid, *a, **k: (calls["stop"].append(pid), (True, "stopped"))[1]), \
                mock.patch.object(server.subprocess, "Popen", side_effect=fake_popen), \
                mock.patch.object(server, "_ionice"):
            line = server.launch(self.opts(session="sess-basic"), 18765, self.state)
        self.assertEqual(calls["stop"], [12345])
        self.assertEqual(len(calls["popen"]), 1)
        self.assertEqual(line, "http://127.0.0.1:18765/")
        cmd, kw = calls["popen"][0]
        self.assertEqual(cmd[1], SERVER_PY)
        self.assertIn("--session", cmd)
        self.assertTrue(kw["start_new_session"])
        self.assertIs(kw["stdin"], subprocess.DEVNULL)
        self.assertNotEqual(kw["stdout"], subprocess.PIPE)
        self.assertEqual(kw["stdout"], kw["stderr"])

    def test_old_server_that_will_not_stop_gives_one_unavailable_line(self):
        old = {"app": server.APP, "version": "0.0.1", "pid": 12345}
        with mock.patch.object(server, "probe", return_value=("ours", old)), \
                mock.patch.object(server, "stop_pid", return_value=(False, "pid 12345 is not a dashboard server")):
            line = server.launch(self.opts(), 18765, self.state)
        self.assertTrue(line.startswith("dashboard unavailable: could not replace"), line)

    def test_launch_never_raises(self):
        with mock.patch.object(server, "probe", side_effect=RuntimeError("boom")):
            line = server.launch(self.opts(), 18765, self.state)
        self.assertEqual(line, "dashboard unavailable: boom")

    def test_open_browser_uses_first_opener_silently(self):
        with mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/" + n if n == "xdg-open" else None), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            self.assertTrue(server.open_browser("http://127.0.0.1:1/"))
        args, kw = popen.call_args
        self.assertEqual(args[0], ["/usr/bin/xdg-open", "http://127.0.0.1:1/"])
        self.assertEqual((kw["stdout"], kw["stderr"]), (subprocess.DEVNULL, subprocess.DEVNULL))

    def test_open_browser_never_raises(self):
        with mock.patch("shutil.which", return_value=None):
            self.assertFalse(server.open_browser("http://127.0.0.1:1/"))
        with mock.patch("shutil.which", return_value="/usr/bin/xdg-open"), \
                mock.patch.object(server.subprocess, "Popen", side_effect=OSError("boom")):
            self.assertFalse(server.open_browser("http://127.0.0.1:1/"))

    def test_main_open_flag(self):
        for line, expect in (("http://127.0.0.1:1/", True),
                             ("http://127.0.0.1:1/ (could not switch to this session: x)", True),
                             ("dashboard unavailable: boom", False)):
            with mock.patch.object(server, "launch", return_value=line), \
                    mock.patch.object(server, "open_browser") as ob, \
                    mock.patch("builtins.print"):
                server.main(["--launch", "--open", "--state-dir", self.state])
            self.assertEqual(ob.called, expect, line)
            if expect:
                ob.assert_called_once_with("http://127.0.0.1:1/")
        with mock.patch.object(server, "launch", return_value="http://127.0.0.1:1/"), \
                mock.patch.object(server, "open_browser") as ob, mock.patch("builtins.print"):
            server.main(["--launch", "--state-dir", self.state])
        ob.assert_not_called()

    def test_port_resolution(self):
        with mock.patch.dict(os.environ, {server.PORT_ENV: "9123"}):
            self.assertEqual(server.resolve_port(server.parse_args([])), 9123)
            self.assertEqual(server.resolve_port(server.parse_args(["--port", "7"])), 7)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(server.PORT_ENV, None)
            self.assertEqual(server.resolve_port(server.parse_args([])), 8765)
        with mock.patch.dict(os.environ, {server.PORT_ENV: "junk"}):
            self.assertEqual(server.resolve_port(server.parse_args([])), 8765)
        self.assertIsNone(server.parse_args(["--session", " "]).session)


class TestEndToEndProcess(unittest.TestCase):
    """Real subprocesses: --launch detaches (no pipe left open), one line, reuse, --stop."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dash-e2e-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.projects, self.proj = make_projects(self.tmp)
        self.state = os.path.join(self.tmp, "state")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("CLAUDE_CODE_SESSION_ID", server.PORT_ENV, server.PROJECTS_ENV)}
        self.env[store_mod.STATE_ENV] = self.state
        self.addCleanup(self.cleanup_server)

    def run_server(self, *args, timeout=15):
        return subprocess.run([sys.executable, SERVER_PY, *args], capture_output=True, text=True,
                              timeout=timeout, env=self.env, cwd=self.tmp)

    def common(self):
        return ["--port", str(self.port), "--state-dir", self.state, "--projects-dir", self.projects,
                "--cwd", "/work/proj"]

    def server_pid(self):
        try:
            with open(server.pidfile_path(self.state)) as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return None

    def cleanup_server(self):
        pid = self.server_pid()
        if pid and server.cmdline_is_server(server.read_cmdline(pid)):
            os.kill(pid, signal.SIGTERM)
            end = time.time() + 5
            while time.time() < end and server.read_cmdline(pid):
                time.sleep(0.05)

    def test_launch_reuse_state_stop(self):
        url = "http://127.0.0.1:%d/" % self.port
        r = self.run_server("--launch", "--session", "sess-basic", *self.common())
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, url + "\n", ""))
        pid = self.server_pid()
        self.assertTrue(pid and server.cmdline_is_server(server.read_cmdline(pid)))
        self.assertEqual(os.stat(self.state).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(server.pidfile_path(self.state)).st_mode & 0o777, 0o600)
        kind, health = server.probe(self.port)
        self.assertEqual((kind, health["pid"], health["version"]), ("ours", pid, server.VERSION))
        snap = {}
        end = time.time() + 6
        while time.time() < end:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            conn.request("GET", "/state", headers={"Host": "127.0.0.1:%d" % self.port})
            snap = json.loads(conn.getresponse().read())
            conn.close()
            if snap["agents"]:
                break
            time.sleep(0.1)
        self.assertEqual(len(snap["agents"]), 3)
        self.assertEqual(snap["server"]["session_id"], "sess-basic")
        # second launch: same version is reused, one line, same pid
        r2 = self.run_server("--launch", "--session", "sess-basic", *self.common())
        self.assertEqual((r2.returncode, r2.stdout, r2.stderr), (0, url + "\n", ""))
        self.assertEqual(self.server_pid(), pid)
        with open(os.path.join(self.state, "server.log")) as f:
            log_text = f.read()
        self.assertIn("listening on", log_text)
        r3 = self.run_server("--stop", "--state-dir", self.state)
        self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
        self.assertEqual(server.probe(self.port)[0], "free")
        self.assertFalse(os.path.exists(server.pidfile_path(self.state)))
        self.assertIsNone(server.read_cmdline(pid) or None)
        runs = store_mod.Store(self.state).list_runs()
        self.assertEqual(len(runs), 1)
        self.assertFalse(runs[0]["live"])
        self.assertIsNotNone(runs[0]["ended"])             # SIGTERM finalized the run
        self.assertEqual(runs[0]["tokens"], 5507)

    def test_stop_with_nothing_running(self):
        r = self.run_server("--stop", "--state-dir", self.state)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "no dashboard server running"))

    def test_launch_with_port_taken_by_other_program(self):
        s = socket.socket()
        s.bind(("127.0.0.1", self.port))
        s.listen(1)
        self.addCleanup(s.close)
        r = self.run_server("--launch", "--session", "sess-basic", *self.common())
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len(r.stdout.splitlines()), 1)
        self.assertTrue(r.stdout.startswith("dashboard unavailable: port %d is in use" % self.port), r.stdout)

    def test_launch_agy_rebind_and_host_switch_replace(self):
        brain, _ = make_agy_projects(self.tmp)
        other_p = os.path.join(brain, "conv-main-2", ".system_generated", "logs", "transcript.jsonl")
        os.makedirs(os.path.dirname(other_p))
        put(other_p, "\n".join([
            json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE",
                        "created_at": "2026-12-10T07:00:00Z", "content": "hi"}),
            json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T07:00:01Z", "model": "gemini-4-neon-medium",
                        "input_tokens": 12, "output_tokens": 3}),
        ]) + "\n")
        url = "http://127.0.0.1:%d/" % self.port
        agy_args = ["--port", str(self.port), "--state-dir", self.state, "--projects-dir", brain,
                    "--cwd", "/work/proj", "--host", "agy"]
        r = self.run_server("--launch", "--session", "conv-main-1", *agy_args)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, url + "\n", ""))
        pid1 = self.server_pid()
        self.assertTrue(pid1 and server.cmdline_is_server(server.read_cmdline(pid1)))
        kind, health = server.probe(self.port)
        self.assertEqual((kind, health["host"], health["pid"]), ("ours", "agy", pid1))

        def fetch_state(pred):
            end = time.time() + 6
            snap = {}
            while time.time() < end:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
                try:
                    conn.request("GET", "/state", headers={"Host": "127.0.0.1:%d" % self.port})
                    snap = json.loads(conn.getresponse().read())
                finally:
                    conn.close()
                if pred(snap):
                    return snap
                time.sleep(0.1)
            return snap

        snap1 = fetch_state(lambda s: len(s.get("agents") or []) == 2)
        self.assertEqual(snap1["server"]["session_id"], "conv-main-1")
        self.assertEqual(len(snap1["agents"]), 2)

        # Rebind on same host reuses the running process
        r2 = self.run_server("--launch", "--session", "conv-main-2", *agy_args)
        self.assertEqual((r2.returncode, r2.stdout, r2.stderr), (0, url + "\n", ""))
        self.assertEqual(self.server_pid(), pid1)
        snap2 = fetch_state(lambda s: s.get("server", {}).get("session_id") == "conv-main-2")
        self.assertEqual(snap2["server"]["session_id"], "conv-main-2")

        # Switching to claude replaces the agy server with a new pid
        r3 = self.run_server("--launch", "--session", "sess-basic", *self.common())
        self.assertEqual((r3.returncode, r3.stdout, r3.stderr), (0, url + "\n", ""))
        pid2 = self.server_pid()
        self.assertTrue(pid2 and pid2 != pid1)
        kind2, health2 = server.probe(self.port)
        self.assertEqual((kind2, health2["host"], health2["pid"]), ("ours", "claude", pid2))
        snap3 = fetch_state(lambda s: len(s.get("agents") or []) == 3)
        self.assertEqual(snap3["server"]["session_id"], "sess-basic")

        r4 = self.run_server("--stop", "--state-dir", self.state)
        self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
        self.assertEqual(server.probe(self.port)[0], "free")


def make_agy_projects(tmp):
    root = os.path.join(tmp, "brain")
    shutil.copytree(AGY_FIX, root)
    main_p = os.path.join(root, "conv-main-1", ".system_generated", "logs", "transcript.jsonl")
    with open(main_p, encoding="utf-8") as f:
        text = f.read().replace("/AGY_FIXTURE_ROOT", urllib.parse.quote(root))
    with open(main_p, "w", encoding="utf-8") as f:
        f.write(text)
    return root, main_p


class TestAgyHost(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dash-agy-srv-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.brain, self.main_p = make_agy_projects(self.tmp)
        self.state = os.path.join(self.tmp, "state")
        self.static = make_static(self.tmp)
        self.clock = Clock()

    def test_parse_args_and_child_command(self):
        self.assertEqual(server.parse_args([]).host, "claude")
        self.assertEqual(server.parse_args(["--host", "agy"]).host, "agy")
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", new=io.StringIO()):
            server.parse_args(["--host", "invalid"])
        c_cmd = server.child_command(server.parse_args([]), 8765, self.state)
        self.assertNotIn("--host", c_cmd)
        a_cmd = server.child_command(server.parse_args(["--host", "agy"]), 8765, self.state)
        self.assertIn("--host", a_cmd)
        self.assertEqual(a_cmd[a_cmd.index("--host") + 1], "agy")

    def test_default_projects_dir_hosts(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(server.PROJECTS_ENV, None)
            os.environ.pop(server.AGY_DIR_ENV, None)
            self.assertTrue(server.default_projects_dir("claude").endswith(os.path.join(".claude", "projects")))
            self.assertTrue(server.default_projects_dir("agy").endswith(
                os.path.join(".gemini", "antigravity-cli", "brain")))
        with mock.patch.dict(os.environ, {server.AGY_DIR_ENV: "/custom/agy"}, clear=False):
            os.environ.pop(server.PROJECTS_ENV, None)
            self.assertEqual(server.default_projects_dir("agy"), "/custom/agy/brain")
        with mock.patch.dict(os.environ, {server.PROJECTS_ENV: "/override", server.AGY_DIR_ENV: "/custom/agy"}):
            self.assertEqual(server.default_projects_dir("agy"), "/override")

    def test_plan_launch_host_switch_replaces(self):
        h_claude = {"app": server.APP, "version": server.VERSION, "pid": 5, "host": "claude"}
        h_agy = {"app": server.APP, "version": server.VERSION, "pid": 5, "host": "agy"}
        h_legacy = {"app": server.APP, "version": server.VERSION, "pid": 5}
        self.assertEqual(server.plan_launch("ours", h_claude, host="claude"), "reuse")
        self.assertEqual(server.plan_launch("ours", h_legacy, host="claude"), "reuse")
        self.assertEqual(server.plan_launch("ours", h_agy, host="agy"), "reuse")
        self.assertEqual(server.plan_launch("ours", h_claude, host="agy"), "replace")
        self.assertEqual(server.plan_launch("ours", h_agy, host="claude"), "replace")
        self.assertEqual(server.plan_launch("ours", h_legacy, host="agy"), "replace")

    def test_find_transcript_and_traversal_guard(self):
        self.assertEqual(server.find_transcript(self.brain, "conv-main-1", host="agy"), self.main_p)
        for bad in ("*", "../x", "a/b", "", "conv-*", "..", "missing"):
            self.assertIsNone(server.find_transcript(self.brain, bad, host="agy"), bad)
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(outside, ".system_generated", "logs"))
        outside_t = os.path.join(outside, ".system_generated", "logs", "transcript.jsonl")
        put(outside_t, "{}\n")
        os.utime(outside_t, (9999999999, 9999999999))
        os.symlink(outside, os.path.join(self.brain, "evil-link"))
        self.assertIsNone(server.find_transcript(self.brain, "evil-link", host="agy"))
        cand_ids = [sid for _, sid, _ in server.agy_transcripts(self.brain)]
        self.assertNotIn("evil-link", cand_ids)
        self.assertIn("conv-main-1", cand_ids)

    def test_agy_dashboard_health_guess_bind_and_transcript_flag(self):
        other_p = os.path.join(self.brain, "conv-main-2", ".system_generated", "logs", "transcript.jsonl")
        os.makedirs(os.path.dirname(other_p))
        put(other_p, "\n".join([
            json.dumps({"step_index": 0, "type": "USER_INPUT", "status": "DONE",
                        "created_at": "2026-12-10T07:00:00Z", "content": "hi"}),
            json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-12-10T07:00:01Z", "model": "gemini-4-neon-medium",
                        "input_tokens": 12, "output_tokens": 3}),
        ]) + "\n")
        sub_p = os.path.join(self.brain, "conv-sub-1", ".system_generated", "logs", "transcript.jsonl")
        os.utime(sub_p, (500, 500))
        os.utime(self.main_p, (1000, 1000))
        os.utime(other_p, (2000, 2000))

        app = server.Dashboard(state_dir=self.state, projects_dir=self.brain, static_dir=self.static,
                               cwd="/work/proj", clock=self.clock, host="agy", on_fatal=lambda r: None)
        httpd = server.make_server(app, 0)
        port = app.port
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        self.addCleanup(lambda: (app.close(), httpd.shutdown(), t.join(5), httpd.server_close()))

        app.tick()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/health", headers={"Host": "127.0.0.1:%d" % port})
            health = json.loads(conn.getresponse().read())
            self.assertEqual(health["host"], "agy")
            conn.request("GET", "/state", headers={"Host": "127.0.0.1:%d" % port})
            snap = json.loads(conn.getresponse().read())
            self.assertTrue(snap["server"]["guessed"])
            self.assertEqual(snap["server"]["session_id"], "conv-main-2")
            self.assertEqual([c["session_id"] for c in snap["server"]["candidates"][:2]],
                             ["conv-main-2", "conv-main-1"])

            body = json.dumps({"session_id": "conv-main-1"})
            conn.request("POST", "/bind", body=body,
                         headers={"Host": "127.0.0.1:%d" % port, "X-Dash-Token": app.token,
                                  "Content-Length": str(len(body))})
            bind_res = json.loads(conn.getresponse().read())
            self.assertEqual(bind_res["bound"], "conv-main-1")
            app.tick()
            conn.request("GET", "/state", headers={"Host": "127.0.0.1:%d" % port})
            snap2 = json.loads(conn.getresponse().read())
            self.assertEqual(snap2["server"]["session_id"], "conv-main-1")
            self.assertFalse(snap2["server"]["guessed"])
            self.assertEqual({a["id"] for a in snap2["agents"]}, {"main", "main:s4:t0"})
            self.assertIn("src/a.py", {f["path"] for f in snap2["files"]})
        finally:
            conn.close()

        app2 = server.Dashboard(state_dir=os.path.join(self.tmp, "s2"), projects_dir=self.brain,
                                transcript=self.main_p, static_dir=self.static, host="agy")
        self.addCleanup(app2.close)
        app2.tick()
        self.assertEqual(app2.live_state()["server"]["session_id"], "conv-main-1")

    def test_agy_skips_subagent_transcripts_in_guess_and_candidates(self):
        sub_new = os.path.join(self.brain, "conv-sub-newest", ".system_generated", "logs", "transcript.jsonl")
        os.makedirs(os.path.dirname(sub_new))
        put(sub_new, json.dumps({
            "step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE",
            "created_at": "2026-12-10T08:00:00Z",
            "content": "Check \"type\": \"USER_INPUT\" handling in server.py",
        }) + "\n")
        big_main = os.path.join(self.brain, "conv-main-big", ".system_generated", "logs", "transcript.jsonl")
        os.makedirs(os.path.dirname(big_main))
        put(big_main, json.dumps({
            "step_index": 0, "source": "USER", "type": "USER_INPUT", "status": "DONE",
            "created_at": "2026-12-10T07:30:00Z", "content": "x" * 12000,
        }) + "\n")
        sub_p = os.path.join(self.brain, "conv-sub-1", ".system_generated", "logs", "transcript.jsonl")
        os.utime(self.main_p, (1000, 1000))
        os.utime(big_main, (2000, 2000))
        os.utime(sub_p, (3000, 3000))
        os.utime(sub_new, (4000, 4000))

        ids = [sid for _, sid, _ in server.agy_transcripts(self.brain)]
        self.assertEqual(ids, ["conv-main-big", "conv-main-1"])

        app = server.Dashboard(state_dir=os.path.join(self.tmp, "s-filter"), projects_dir=self.brain,
                               static_dir=self.static, clock=self.clock, host="agy")
        self.addCleanup(app.close)
        app.tick()
        snap = app.live_state()
        self.assertEqual(snap["server"]["session_id"], "conv-main-big")
        self.assertEqual([c["session_id"] for c in snap["server"]["candidates"]],
                         ["conv-main-big", "conv-main-1"])


if __name__ == "__main__":
    unittest.main()
