#!/usr/bin/env python3
"""Local web server for the /agent-team dashboard (Python 3.12 standard library only).

Typical use (what SKILL.md runs; prints exactly one line, always exits 0)::

    python3 "<dashboard>/server.py" --launch --session "$CLAUDE_CODE_SESSION_ID"

Other forms::

    server.py [--session ID | --transcript PATH] [--port N] [--no-save] [--state-dir DIR]   run in the foreground
    server.py --stop                                                                         stop the running server

Listens on 127.0.0.1 only (default port 8765). Reads Claude Code transcripts read-only through
collector.py, saves redacted events through store.py, and serves one HTML page plus a small JSON API:

    GET  /            dashboard/static/index.html with __CSP_NONCE__ and __DASH_TOKEN__ filled in
    GET  /health      {"app","version","pid"}
    GET  /state       live snapshot + "server" block
    GET  /runs        saved run summaries, newest first
    GET  /runs/<id>   replay snapshot of a saved run
    DELETE /runs/<id> needs X-Dash-Token; 409 for the live run, 404 if missing
    POST /bind        needs X-Dash-Token; body {"session_id": "..."}; switches the live binding
    POST /stop        needs X-Dash-Token; shuts down the dashboard server only (leaves agents untouched)

Logging goes to <state>/server.log only (capped at about 1 MB), never to the terminal.
"""
import argparse
import base64
import errno
import glob
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import collector  # noqa: E402
import store as store_mod  # noqa: E402

VERSION = "1.0.0"
APP = "agent-team-dashboard"
DEFAULT_PORT = 8765
HOST = "127.0.0.1"
PORT_ENV = "AGENT_TEAM_DASHBOARD_PORT"
PROJECTS_ENV = "AGENT_TEAM_DASHBOARD_PROJECTS"
AGY_DIR_ENV = "ANTIGRAVITY_APP_DATA_DIR"
HOSTS = ("claude", "agy")
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
RUN_RE = re.compile(r"^/runs/([^/]*)$")

IDLE_EXIT_SECONDS = 30 * 60
MAX_PASS_SECONDS = 5.0
MAX_RSS_MB = 300.0
LOG_CAP_BYTES = 1024 * 1024
POLL_ACTIVE = 1.0
POLL_IDLE = 2.0
POLL_IDLE_AFTER = 30.0
CANDIDATE_TTL = 5.0
MAX_CANDIDATES = 10
MAX_BODY = 8192
LAUNCH_WAIT = 2.0

log = logging.getLogger("agent-team-dashboard")
log.addHandler(logging.NullHandler())


# ------------------------------------------------------------------------------ paths and files

def default_projects_dir(host="claude"):
    env = os.environ.get(PROJECTS_ENV)
    if env:
        return env
    if host == "agy":
        base = os.environ.get(AGY_DIR_ENV) or os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-cli")
        return os.path.join(base, "brain")
    return os.path.join(os.path.expanduser("~"), ".claude", "projects")


def encode_cwd(path):
    """Claude Code's project dir name: every non-alphanumeric character becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def valid_session_id(sid):
    return isinstance(sid, str) and SESSION_RE.match(sid) is not None


def _session_id_from_transcript(path, host="claude"):
    if host == "agy":
        sid = collector._agy_session_id(path)
        if sid and valid_session_id(sid):
            return sid
    name = os.path.basename(path)
    return name[:-6] if name.endswith(".jsonl") else name


def _agy_transcript_path(projects_dir, session_id, root_real=None):
    if not valid_session_id(session_id):
        return None
    root = root_real if root_real is not None else os.path.realpath(projects_dir)
    sess_real = os.path.realpath(os.path.join(projects_dir, session_id))
    if os.path.dirname(sess_real) != root:
        return None
    p = os.path.join(projects_dir, session_id, ".system_generated", "logs", "transcript.jsonl")
    p_real = os.path.realpath(p)
    if not p_real.startswith(sess_real + os.sep) or not os.path.isfile(p):
        return None
    return p


def find_transcript(projects_dir, session_id, host="claude"):
    """Newest transcript for ``session_id`` (glob-safe: the id is validated and escaped)."""
    if not valid_session_id(session_id):
        return None
    if host == "agy":
        return _agy_transcript_path(projects_dir, session_id)
    pattern = os.path.join(glob.escape(projects_dir), "*", glob.escape(session_id) + ".jsonl")
    best, best_m = None, -1.0
    for p in glob.glob(pattern):
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.isfile(p) and st.st_mtime > best_m:
            best, best_m = p, st.st_mtime
    return best


def _agy_is_main_transcript(path, head_bytes=8192):
    """Main agy sessions start with USER_INPUT; subagent transcripts start with SYSTEM_MESSAGE."""
    try:
        with open(path, "rb") as f:
            head = f.read(head_bytes)
    except OSError:
        return False
    for line in head.splitlines():
        if not line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            if re.search(rb'"type"\s*:\s*"USER_INPUT"', line.split(b'"content"', 1)[0]):
                return True
            continue
        if isinstance(o, dict) and o.get("type") == "USER_INPUT":
            return True
    return False


def agy_transcripts(projects_dir, limit=MAX_CANDIDATES):
    """[(mtime, session_id, path)] of main ``<projects>/*/.system_generated/logs/transcript.jsonl``, newest first."""
    out = []
    try:
        names = os.listdir(projects_dir)
    except OSError:
        return out
    root = os.path.realpath(projects_dir)
    for n in names:
        p = _agy_transcript_path(projects_dir, n, root)
        if not p or not _agy_is_main_transcript(p):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append((st.st_mtime, n, p))
    out.sort(reverse=True)
    return out[:limit]


def top_level_transcripts(directory, limit=MAX_CANDIDATES):
    """[(mtime, session_id, path)] of ``*.jsonl`` directly inside ``directory``, newest first."""
    out = []
    try:
        names = os.listdir(directory)
    except OSError:
        return out
    for n in names:
        if not n.endswith(".jsonl") or not valid_session_id(n[:-6]):
            continue
        p = os.path.join(directory, n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.isfile(p):
            out.append((st.st_mtime, n[:-6], p))
    out.sort(reverse=True)
    return out[:limit]


def project_dirs_for_cwd(projects_dir, cwd):
    enc = encode_cwd(cwd)
    exact = os.path.join(projects_dir, enc)
    if os.path.isdir(exact):
        return [exact]
    try:                                                  # long paths get a "-<hash>" suffix
        return sorted(os.path.join(projects_dir, n) for n in os.listdir(projects_dir)
                      if n.startswith(enc) and os.path.isdir(os.path.join(projects_dir, n)))
    except OSError:
        return []


def utc_iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def cap_log(path, max_bytes=LOG_CAP_BYTES):
    """Truncate server.log when it grew past the cap (the logger and redirected fds append)."""
    try:
        if os.path.getsize(path) > max_bytes:
            os.truncate(path, 0)
            return True
    except OSError:
        pass
    return False


def rss_mb():
    try:
        with open("/proc/self/statm") as f:
            pages = int(f.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") / 1048576.0
    except (OSError, ValueError, IndexError):
        return 0.0


def limit_reason(pass_started, now, rss, max_pass=MAX_PASS_SECONDS, max_rss=MAX_RSS_MB):
    """Why the watchdog should stop the server, or None."""
    if pass_started is not None and now - pass_started > max_pass:
        return "collection pass took %.1fs (limit %.1fs)" % (now - pass_started, max_pass)
    if rss > max_rss:
        return "RSS %.0f MB over limit %.0f MB" % (rss, max_rss)
    return None


# ------------------------------------------------------------------------------ application

class Dashboard:
    """Everything the HTTP handler needs: store, collector binding, token, lifecycle limits."""

    def __init__(self, state_dir=None, projects_dir=None, session_id=None, transcript=None, cwd=None,
                 static_dir=None, saving=True, store=None, pricing=None, token=None,
                 clock=time.monotonic, stall_seconds=collector.STALL_SECONDS,
                 idle_seconds=collector.RUN_IDLE_SECONDS, idle_exit_seconds=IDLE_EXIT_SECONDS,
                 max_pass_seconds=MAX_PASS_SECONDS, max_rss_mb=MAX_RSS_MB, on_fatal=None,
                 rss_func=rss_mb, max_runs=store_mod.MAX_RUNS, max_bytes=store_mod.MAX_BYTES,
                 host="claude"):
        self.host = host
        self.store = store or store_mod.Store(state_dir, max_runs=max_runs, max_bytes=max_bytes, saving=saving)
        self.projects_dir = os.path.abspath(projects_dir or default_projects_dir(host))
        self.cwd = os.path.abspath(cwd or os.getcwd())
        self.static_dir = static_dir or os.path.join(HERE, "static")
        self.pricing = pricing if pricing is not None else collector.load_pricing()
        self.token = token or secrets.token_urlsafe(24)
        self.clock = clock
        self.ckw = {"stall_seconds": stall_seconds, "idle_seconds": idle_seconds, "clock": clock, "host": host}
        self.idle_exit_seconds, self.max_pass, self.max_rss = idle_exit_seconds, max_pass_seconds, max_rss_mb
        self.rss_func = rss_func
        self.watch_interval = 1.0
        self.on_fatal = on_fatal or self._default_fatal
        self.port = None
        self.httpd = None
        self.lock = threading.RLock()
        self.requested = session_id if valid_session_id(session_id) else None
        self.requested_path = os.path.abspath(transcript) if transcript else None
        self.collector = None
        self.bound = None                                 # {"session_id","transcript","guessed"}
        self.error = None
        self.writer = None
        self.first_poll = True
        self.pass_started = None
        self.started_clock = clock()
        self.last_request = self.last_event = self.started_clock
        self.last_summary = 0.0
        self.last_status = None
        self.ticks = 0
        self._cand = (0.0, [])
        self.stop_event = threading.Event()
        self.threads = []
        self.exit_reason = None
        if session_id and not self.requested:
            self.error = "invalid session id"

    # ------------------------------------------------------------ binding

    def _close_writer(self):
        w, self.writer = self.writer, None
        if w is None:
            return
        try:
            snap = self.collector.snapshot() if self.collector else None
            w.close(snap, ended=utc_iso())
        except Exception:
            log.exception("closing run %s failed", w.run_id)

    def _bind_transcript(self, path, session_id, guessed):
        with self.lock:
            self._close_writer()
            self.collector = collector.Collector(path, session_id=session_id, pricing=self.pricing,
                                                 cwd=self.cwd, **self.ckw)
            self.bound = {"session_id": session_id, "transcript": path, "guessed": guessed}
            self.first_poll = True
            self.last_summary = 0.0
            self.last_status = None
            self.error = None
            log.info("bound to %s (%s)%s", session_id, path, " [guessed]" if guessed else "")

    def bind_session(self, session_id):
        """Switch the live binding to ``session_id`` (any resolvable id). Returns (path, changed)."""
        path = find_transcript(self.projects_dir, session_id, host=self.host)
        if path is None:
            return None, False
        with self.lock:
            self.requested, self.requested_path = session_id, None
            b = self.bound
            if b and b["transcript"] == path:
                changed = b["guessed"]
                b["guessed"] = False
                self.error = None
                return path, changed
            self._bind_transcript(path, session_id, False)
            return path, True

    def resolve_binding(self):
        """Bind (or re-bind) on the explicit request, else fall back to the newest transcript."""
        with self.lock:
            b = self.bound
            if b is not None and not b["guessed"]:
                return
            err = None
            if self.requested_path is not None:
                if os.path.isfile(self.requested_path):
                    self._bind_transcript(self.requested_path,
                                          _session_id_from_transcript(self.requested_path, self.host), False)
                    return
                err = "transcript not found: %s" % os.path.basename(self.requested_path)
            elif self.requested is not None:
                path = find_transcript(self.projects_dir, self.requested, host=self.host)
                if path:
                    self._bind_transcript(path, self.requested, False)
                    return
                err = "session %s transcript not found" % self.requested
            if b is not None:                             # keep the guess, retry the request next pass
                self.error = err
                return
            if self.host == "agy":
                found = agy_transcripts(self.projects_dir, 1)
                if found:
                    self._bind_transcript(found[0][2], found[0][1], True)
                    self.error = (err + "; bound to the newest transcript (guessed)") if err else None
                    return
            else:
                for d in project_dirs_for_cwd(self.projects_dir, self.cwd):
                    found = top_level_transcripts(d, 1)
                    if found:
                        self._bind_transcript(found[0][2], found[0][1], True)
                        self.error = (err + "; bound to the newest transcript (guessed)") if err else None
                        return
            self.error = (err + "; no transcript found") if err else "no transcript found"

    def candidates(self):
        now = self.clock()
        if now - self._cand[0] < CANDIDATE_TTL and self._cand[1]:
            return self._cand[1]
        if self.host == "agy":
            rows = agy_transcripts(self.projects_dir)
        else:
            dirs = set(project_dirs_for_cwd(self.projects_dir, self.cwd))
            b = self.bound
            if b:
                dirs.add(os.path.dirname(b["transcript"]))
            rows = []
            for d in sorted(dirs):
                rows.extend(top_level_transcripts(d))
            rows.sort(reverse=True)
        out = [{"session_id": s, "transcript": p, "mtime": m} for m, s, p in rows[:MAX_CANDIDATES]]
        self._cand = (now, out)
        return out

    # ------------------------------------------------------------ collection

    def poll_interval(self):
        return POLL_IDLE if self.clock() - self.last_event > POLL_IDLE_AFTER else POLL_ACTIVE

    def tick(self):
        """One collection pass: resolve binding, poll transcripts, append events, refresh summary."""
        t0 = self.clock()
        self.pass_started = t0
        try:
            self.resolve_binding()
            with self.lock:
                c = self.collector
            if c is None:
                return []
            events = c.poll()
            self.ticks += 1
            if events:
                self.last_event = self.clock()
            first, self.first_poll = self.first_poll, False
            if events and self.store.saving:
                with self.lock:
                    if self.writer is None and self.collector is c:
                        partial = first and any(e.get("type") in ("agent_spawned", "agent_started")
                                                for e in events)
                        self.writer = self.store.start_run(c.session_id, getattr(c, "_cwd", None) or self.cwd,
                                                           partial=partial)
                    w = self.writer
                if w is not None:
                    w.append(events)
            self._refresh_summary(c, bool(events))
            return events
        finally:
            self.pass_started = None
            dur = self.clock() - t0
            if dur > self.max_pass:
                self.on_fatal("collection pass took %.1fs (limit %.1fs)" % (dur, self.max_pass))

    def _refresh_summary(self, c, had_events):
        w = self.writer
        if w is None:
            return
        now = self.clock()
        snap = None
        if had_events or now - self.last_summary >= 5.0:
            snap = c.snapshot()
            status = snap["run"]["status"]
            if had_events or status != self.last_status:
                w.update(snap, ended=snap["run"]["ended"])
                self.last_summary, self.last_status = now, status
                if status == "ended":
                    self.store.prune()

    def live_run(self):
        """True while transcript events arrived within the idle-exit window."""
        return self.clock() - self.last_event < self.idle_exit_seconds

    def idle_exit_due(self):
        now = self.clock()
        return now - self.last_request >= self.idle_exit_seconds and not self.live_run()

    def touch(self):
        self.last_request = self.clock()

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                self.tick()
                if self.ticks % 60 == 0:
                    cap_log(os.path.join(self.store.state_dir, "server.log"))
                if self.idle_exit_due():
                    self.request_shutdown("idle for %d s with no request and no live run" % self.idle_exit_seconds)
                    return
            except Exception:
                log.exception("collector pass failed")
            self.stop_event.wait(self.poll_interval())

    def _watchdog(self):
        while not self.stop_event.wait(self.watch_interval):
            reason = limit_reason(self.pass_started, self.clock(), self.rss_func(), self.max_pass, self.max_rss)
            if reason:
                self.on_fatal(reason)
                return

    def start(self):
        """Start the collector thread and the watchdog thread (daemon threads)."""
        for target, name in ((self._loop, "collector"), (self._watchdog, "watchdog")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self.threads.append(t)

    def _default_fatal(self, reason):
        log.error("watchdog: %s; exiting", reason)
        try:
            remove_pidfile(self.store.state_dir, os.getpid())
        finally:
            logging.shutdown()
            os._exit(3)

    def request_shutdown(self, reason):
        """Ask serve_forever to return (safe from any thread, including a signal handler)."""
        if self.exit_reason is None:
            self.exit_reason = reason
        self.stop_event.set()

        def _down():
            log.info("shutting down: %s", reason)         # logged off the signal handler's stack
            if self.httpd is not None:
                self.httpd.shutdown()
        threading.Thread(target=_down, daemon=True).start()

    def close(self):
        """Finish the run (final summary, prune) and release the socket."""
        self.stop_event.set()
        with self.lock:
            self._close_writer()
        if self.httpd is not None:
            try:
                self.httpd.server_close()
            except OSError:
                pass

    # ------------------------------------------------------------ views

    def server_info(self):
        with self.lock:
            b = self.bound or {}
            return {"version": VERSION, "mode": "live", "session_id": b.get("session_id"),
                    "transcript": b.get("transcript"), "guessed": bool(b.get("guessed")),
                    "candidates": self.candidates(), "run_id": self.writer.run_id if self.writer else None,
                    "saving": self.store.saving, "error": self.error if not self.bound or b.get("guessed") else None}

    def live_state(self):
        with self.lock:
            c = self.collector
        snap = c.snapshot() if c else collector.to_state(collector.new_state(None))
        snap["server"] = self.server_info()
        return snap

    def replay_state(self, run_id):
        summary, state = self.store.load_state(run_id, self.pricing)
        ended = bool(summary.get("ended")) and not summary.get("live")
        snap = collector.to_state(state, run_ended=ended)
        snap["server"] = {"version": VERSION, "mode": "replay", "session_id": summary.get("session_id"),
                          "transcript": None, "guessed": False, "candidates": [], "run_id": run_id,
                          "saving": False, "error": None, "partial": bool(summary.get("partial")),
                          "live": bool(summary.get("live"))}
        return snap

    def read_index(self):
        try:
            with open(os.path.join(self.static_dir, "index.html"), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None


# ------------------------------------------------------------------------------ HTTP

def security_headers(nonce):
    csp = ("default-src 'self'; script-src 'nonce-%s'; style-src 'self' 'nonce-%s'; img-src 'self' data:; "
           "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'" % (nonce, nonce))
    return [("Content-Security-Policy", csp), ("X-Content-Type-Options", "nosniff"),
            ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")]


def new_nonce():
    return base64.b64encode(os.urandom(18)).decode("ascii")


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentTeamDashboard/" + VERSION
    sys_version = ""
    protocol_version = "HTTP/1.0"

    # -- output ----------------------------------------------------------------------------

    def _send(self, status, body, content_type, nonce=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in security_headers(nonce or new_nonce()):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, status, message):
        self._json(status, {"error": message})

    def send_error(self, code, message=None, explain=None):      # JSON + security headers, always
        try:
            self._json(code, {"error": message or HTTPStatus(code).phrase})
        except (OSError, ValueError):
            pass

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    def log_request(self, code="-", size="-"):
        try:
            if int(code) >= 400:
                log.info("%s %s -> %s", self.address_string(), self.requestline, code)
        except (TypeError, ValueError):
            pass

    # -- checks ----------------------------------------------------------------------------

    def _host_ok(self):
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1:
            return False
        port = self.server.server_address[1]
        return hosts[0].strip().lower() in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self.server.server_address[1]
        return origin.strip().lower() in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port)

    def _token_ok(self):
        sent = self.headers.get("X-Dash-Token") or ""
        return hmac.compare_digest(sent.encode("utf-8", "replace"), self.server.app.token.encode("utf-8"))

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return None
        if n < 0 or n > MAX_BODY:
            return None
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8", "replace"))
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    # -- routing ---------------------------------------------------------------------------

    def _dispatch(self, method):
        app = self.server.app
        app.touch()
        if not self._host_ok():
            return self._error(403, "bad Host header")
        path = urlsplit(self.path).path
        m = RUN_RE.match(path)
        known = path in ("/", "/health", "/state", "/runs", "/bind", "/stop") or m
        if not known:
            return self._error(404, "not found")
        allowed = {"/": "GET", "/health": "GET", "/state": "GET", "/runs": "GET", "/bind": "POST", "/stop": "POST"}.get(path)
        if m:
            allowed = ("GET", "DELETE")
        if method not in (allowed if isinstance(allowed, tuple) else (allowed,)):
            return self._error(405, "method not allowed")
        if method in ("DELETE", "POST"):
            if not self._origin_ok() or not self._token_ok():
                return self._error(403, "missing or wrong X-Dash-Token")
        try:
            if path == "/":
                return self._page(app)
            if path == "/health":
                return self._json(200, {"app": APP, "version": VERSION, "pid": os.getpid(), "host": app.host})
            if path == "/state":
                return self._json(200, app.live_state())
            if path == "/runs":
                return self._json(200, {"runs": app.store.list_runs()})
            if path == "/bind":
                return self._bind(app)
            if path == "/stop":
                return self._stop(app)
            run_id = m.group(1)
            if method == "DELETE":
                app.store.delete(run_id)
                return self._json(200, {"deleted": run_id})
            return self._json(200, app.replay_state(run_id))
        except store_mod.StoreError as e:
            return self._error(e.status, e.message)

    def _page(self, app):
        html = app.read_index()
        if html is None:
            return self._error(404, "index.html not found")
        nonce = new_nonce()
        html = html.replace("__CSP_NONCE__", nonce).replace("__DASH_TOKEN__", app.token)
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", nonce)

    def _bind(self, app):
        body = self._read_json()
        sid = body.get("session_id") if body else None
        if not valid_session_id(sid):
            return self._error(400, "session_id missing or invalid")
        path, changed = app.bind_session(sid)
        if path is None:
            return self._error(404, "no transcript for that session")
        with app.lock:
            run_id = app.writer.run_id if app.writer else None
        self._json(200, {"bound": sid, "transcript": path, "changed": changed, "run_id": run_id})

    def _stop(self, app):
        self._json(200, {"stopping": True})
        try:
            self.wfile.flush()
        except OSError:
            pass
        app.request_shutdown("requested via /stop")

    def do_GET(self):
        self._dispatch("GET")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_POST(self):
        self._dispatch("POST")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")


def make_server(app, port=0, host=HOST):
    """Bind the HTTP server (raises OSError when the port is taken). ``port`` 0 = ephemeral."""
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    httpd.app = app
    app.httpd = httpd
    app.port = httpd.server_address[1]
    return httpd


# ------------------------------------------------------------------------------ pidfile, probe, stop

def pidfile_path(state_dir):
    return os.path.join(state_dir, "server.pid")


def infofile_path(state_dir):
    return os.path.join(state_dir, "server.json")


def write_pidfile(state_dir, port, token):
    for path, data in ((pidfile_path(state_dir), ("%d\n" % os.getpid()).encode()),
                       (infofile_path(state_dir),
                        json.dumps({"pid": os.getpid(), "port": port, "version": VERSION, "token": token,
                                    "started": utc_iso()}).encode())):
        store_mod._write_private(path, data)


def remove_pidfile(state_dir, only_pid=None):
    try:
        with open(pidfile_path(state_dir)) as f:
            pid = int(f.read().strip() or 0)
    except (OSError, ValueError):
        pid = 0
    if only_pid is not None and pid not in (0, only_pid):
        return False                                      # belongs to a newer server: leave it
    for p in (pidfile_path(state_dir), infofile_path(state_dir)):
        try:
            os.unlink(p)
        except OSError:
            pass
    return True


def read_cmdline(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def cmdline_is_server(cmdline):
    """True when some argument of the process is a file named server.py (NUL-separated cmdline)."""
    if not cmdline:
        return False
    return any(os.path.basename(a) == "server.py" for a in cmdline.split("\0") if a)


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_pid(pid, cmdline_func=read_cmdline, kill=os.kill, wait=3.0):
    """SIGTERM ``pid`` only when /proc/<pid>/cmdline names server.py. Returns (ok, message)."""
    if pid == os.getpid() or pid <= 1:
        return False, "refusing to stop pid %d" % pid
    cmd = cmdline_func(pid)
    if not cmd:
        return True, "no process %d" % pid                # already gone (or a zombie: empty cmdline)
    if not cmdline_is_server(cmd):
        return False, "pid %d is not a dashboard server (cmdline %r); nothing killed" % (pid, cmd.replace("\0", " ")[:80])
    try:
        kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True, "no process %d" % pid
    except PermissionError:
        return False, "not allowed to stop pid %d" % pid
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not cmdline_func(pid) or not pid_alive(pid):
            return True, "stopped dashboard server (pid %d)" % pid
        time.sleep(0.05)
    return False, "pid %d did not exit within %.0fs after SIGTERM" % (pid, wait)


def stop_server(state_dir, cmdline_func=read_cmdline, kill=os.kill, wait=3.0):
    """--stop: read server.pid, verify the cmdline, SIGTERM, remove the pidfile. (ok, message)."""
    try:
        with open(pidfile_path(state_dir)) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return True, "no dashboard server running"
    cmd = cmdline_func(pid)
    if cmd and not cmdline_is_server(cmd):
        remove_pidfile(state_dir)                         # stale file, pid reused by another program
        return False, "pid %d is not a dashboard server; stale pidfile removed, nothing killed" % pid
    ok, msg = stop_pid(pid, cmdline_func, kill, wait)
    if ok:
        remove_pidfile(state_dir)
    return ok, msg


def probe(port, timeout=1.0):
    """('free', None) | ('ours', health dict) | ('other', None) for 127.0.0.1:port."""
    try:
        conn = http.client.HTTPConnection(HOST, port, timeout=timeout)
        try:
            conn.request("GET", "/health")
            r = conn.getresponse()
            body = r.read(4096)
        finally:
            conn.close()
    except ConnectionRefusedError:
        return "free", None
    except (OSError, http.client.HTTPException):
        return "other", None
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return "other", None
    if r.status == 200 and isinstance(data, dict) and data.get("app") == APP and isinstance(data.get("pid"), int):
        return "ours", data
    return "other", None


def plan_launch(kind, health, version=VERSION, host="claude"):
    """'start' (port free), 'reuse' (same version/host running), 'replace' (other), 'blocked'."""
    if kind == "free":
        return "start"
    if kind == "ours":
        h = health or {}
        return "reuse" if h.get("version") == version and h.get("host", "claude") == host else "replace"
    return "blocked"


def rebind_running(state_dir, port, health, session_id):
    """Ask the running server to bind to ``session_id``. Returns None on success or a reason."""
    if not session_id:
        return None
    try:
        with open(infofile_path(state_dir)) as f:
            info = json.load(f)
        if info.get("pid") != health.get("pid") or info.get("port") != port or not info.get("token"):
            return "token file does not match the running server"
    except (OSError, ValueError, AttributeError):
        return "no token file in %s" % state_dir
    try:
        conn = http.client.HTTPConnection(HOST, port, timeout=2.0)
        try:
            conn.request("POST", "/bind", json.dumps({"session_id": session_id}),
                         {"X-Dash-Token": info["token"], "Content-Type": "application/json"})
            r = conn.getresponse()
            body = r.read(4096)
        finally:
            conn.close()
    except (OSError, http.client.HTTPException) as e:
        return "bind request failed: %s" % e
    if r.status != 200:
        try:
            return json.loads(body).get("error") or "HTTP %d" % r.status
        except (ValueError, AttributeError):
            return "HTTP %d" % r.status
    return None


def url_for(port):
    return "http://%s:%d/" % (HOST, port)


def child_command(opts, port, state_dir):
    cmd = [sys.executable, os.path.abspath(__file__), "--port", str(port), "--state-dir", state_dir,
           "--cwd", opts.cwd or os.getcwd()]
    if opts.session:
        cmd += ["--session", opts.session]
    if opts.transcript:
        cmd += ["--transcript", opts.transcript]
    if opts.projects_dir:
        cmd += ["--projects-dir", opts.projects_dir]
    if opts.no_save:
        cmd.append("--no-save")
    if opts.max_runs is not None:
        cmd += ["--max-runs", str(opts.max_runs)]
    if opts.max_mb is not None:
        cmd += ["--max-mb", str(opts.max_mb)]
    if getattr(opts, "host", "claude") == "agy":
        cmd += ["--host", "agy"]
    return cmd


def launch(opts, port, state_dir, wait=LAUNCH_WAIT):
    """Start, reuse or replace the server and return the ONE line to print. Never raises."""
    try:
        return _launch(opts, port, state_dir, wait)
    except Exception as e:                                # the run must never fail because of us
        return "dashboard unavailable: %s" % (str(e) or type(e).__name__)


def _launch(opts, port, state_dir, wait):
    kind, health = probe(port)
    action = plan_launch(kind, health, host=getattr(opts, "host", "claude"))
    if action == "blocked":
        return "dashboard unavailable: port %d is in use by another program (use --port)" % port
    sid = opts.session or (_session_id_from_transcript(opts.transcript, getattr(opts, "host", "claude"))
                           if opts.transcript else None)
    if action == "reuse":
        why = rebind_running(state_dir, port, health, sid)
        return url_for(port) + (" (could not switch to this session: %s)" % why if why else "")
    if action == "replace":
        ok, msg = stop_pid(health["pid"])
        if not ok:
            return "dashboard unavailable: could not replace the old server (%s)" % msg
        end = time.monotonic() + wait
        while time.monotonic() < end and probe(port)[0] != "free":
            time.sleep(0.05)
    store_mod.Store(state_dir)                            # creates the state dir 0700
    logpath = os.path.join(state_dir, "server.log")
    cap_log(logpath)
    fd = os.open(logpath, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        proc = subprocess.Popen(child_command(opts, port, state_dir), stdin=subprocess.DEVNULL, stdout=fd,
                                stderr=fd, start_new_session=True, close_fds=True)
    finally:
        os.close(fd)
    end = time.monotonic() + wait
    while True:
        kind, health = probe(port, timeout=0.5)
        if kind == "ours" and (health["pid"] == proc.pid or proc.poll() is not None):
            _ionice(proc.pid)
            return url_for(port)
        if proc.poll() is not None:
            return "dashboard unavailable: server exited with code %s (see %s)" % (proc.returncode, logpath)
        if time.monotonic() >= end:
            return "dashboard unavailable: no answer on /health within %.0fs (see %s)" % (wait, logpath)
        time.sleep(0.05)


def open_browser(url):
    """Open ``url`` in the system browser. Silent, detached, never raises. True if an opener started."""
    try:
        import shutil
        for opener in ("xdg-open", "open", "gio"):
            exe = shutil.which(opener)
            if exe:
                cmd = [exe, "open", url] if opener == "gio" else [exe, url]
                subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
                return True
    except Exception:
        pass
    return False


def _ionice(pid):
    try:
        import shutil
        if shutil.which("ionice"):
            subprocess.run(["ionice", "-c3", "-p", str(pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=2, check=False)
    except Exception:
        pass


# ------------------------------------------------------------------------------ main

def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="server.py", description="Agent Team dashboard server (127.0.0.1 only).")
    ap.add_argument("--session", help="Claude Code session id to follow (the main transcript's file name)")
    ap.add_argument("--transcript", help="path of the main transcript .jsonl to follow")
    ap.add_argument("--port", type=int, help="port (default $%s or %d)" % (PORT_ENV, DEFAULT_PORT))
    ap.add_argument("--no-save", action="store_true", help="do not save runs")
    ap.add_argument("--stop", action="store_true", help="stop the running dashboard server")
    ap.add_argument("--launch", action="store_true",
                    help="start detached, wait up to 2 s on /health, print exactly one line")
    ap.add_argument("--open", action="store_true",
                    help="with --launch: open the dashboard URL in the system browser (needs a URL line)")
    ap.add_argument("--state-dir", help="state dir (default $AGENT_TEAM_DASHBOARD_STATE or XDG state)")
    ap.add_argument("--projects-dir", help="transcript root (default ~/.claude/projects)")
    ap.add_argument("--cwd", help="project dir used to guess the newest transcript (default: current dir)")
    ap.add_argument("--max-runs", type=int, help="keep at most this many saved runs (default %d)" % store_mod.MAX_RUNS)
    ap.add_argument("--max-mb", type=int, help="keep at most this many MB of saved runs (default 200)")
    ap.add_argument("--host", choices=HOSTS, default="claude", help="transcript host format (default: claude)")
    opts = ap.parse_args(argv)
    opts.session = (opts.session or "").strip() or None
    return opts


def resolve_port(opts):
    if opts.port is not None:
        return opts.port
    env = os.environ.get(PORT_ENV, "").strip()
    if env:
        try:
            return int(env)
        except ValueError:
            pass
    return DEFAULT_PORT


def setup_logging(state_dir):
    path = os.path.join(state_dir, "server.log")
    cap_log(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.close(fd)
    h = logging.FileHandler(path, mode="a", encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
    sys.excepthook = lambda *exc: log.error("uncaught", exc_info=exc)
    threading.excepthook = lambda a: log.error("uncaught in %s", getattr(a.thread, "name", "?"),
                                              exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def serve(opts, port, state_dir):
    store_mod.Store(state_dir)                            # state dir 0700 before the log file exists
    setup_logging(state_dir)
    try:
        os.nice(10)
    except OSError:
        pass
    app = Dashboard(state_dir=state_dir, projects_dir=opts.projects_dir, session_id=opts.session,
                    transcript=opts.transcript, cwd=opts.cwd, saving=not opts.no_save,
                    max_runs=opts.max_runs if opts.max_runs is not None else store_mod.MAX_RUNS,
                    max_bytes=(opts.max_mb * 1024 * 1024) if opts.max_mb is not None else store_mod.MAX_BYTES,
                    host=opts.host)
    httpd = None
    for attempt in range(3):
        try:
            httpd = make_server(app, port)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                log.error("cannot bind port %d: %s", port, e)
                print("dashboard unavailable: cannot bind port %d: %s" % (port, e))
                return 2
            kind, health = probe(port)
            action = plan_launch(kind, health, host=opts.host)
            if action == "reuse":
                why = rebind_running(state_dir, port, health, opts.session)
                print(url_for(port) + (" (could not switch to this session: %s)" % why if why else ""))
                return 0
            if action == "replace":
                ok, msg = stop_pid(health["pid"])
                log.info("replacing old server: %s", msg)
                if ok:
                    time.sleep(0.2)
                    continue
            log.error("port %d is in use by another program", port)
            print("dashboard unavailable: port %d is in use by another program (use --port)" % port)
            return 2
    if httpd is None:
        print("dashboard unavailable: could not take port %d" % port)
        return 2
    write_pidfile(state_dir, app.port, app.token)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda n, f: app.request_shutdown("signal %d" % n))
    log.info("dashboard %s pid %d listening on %s", VERSION, os.getpid(), url_for(app.port))
    app.store.prune()
    app.start()
    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        app.close()
        remove_pidfile(state_dir, os.getpid())
        log.info("stopped (%s)", app.exit_reason or "serve_forever returned")
        logging.shutdown()
    return 0


def main(argv=None):
    opts = parse_args(argv)
    state_dir = os.path.abspath(opts.state_dir) if opts.state_dir else store_mod.default_state_dir()
    if opts.stop:
        ok, msg = stop_server(state_dir)
        print(msg)
        return 0 if ok else 1
    port = resolve_port(opts)
    if opts.launch:
        line = launch(opts, port, state_dir)
        print(line)
        if opts.open and line.startswith("http://"):
            open_browser(line.split(" ", 1)[0])
        return 0
    return serve(opts, port, state_dir)


if __name__ == "__main__":
    sys.exit(main())
