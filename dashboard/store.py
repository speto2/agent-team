"""Store for the /agent-team dashboard: saved runs, replay, delete, prune.

Layout (all under the state dir; directories 0700, files 0600)::

    <state>/server.pid  server.json  server.log      (written by server.py)
    <state>/runs/<run-id>/events.jsonl                (normalized, REDACTED events, appended)
    <state>/runs/<run-id>/summary.json                (rewritten atomically)

State dir: explicit argument, else env ``AGENT_TEAM_DASHBOARD_STATE``, else
``${XDG_STATE_HOME:-~/.local/state}/agent-team-dashboard``. The store never touches ``~/.claude``.

A run id is ``YYYYMMDD-HHMMSS-<6 hex>`` and is validated with a strict regex before any filesystem
use. Deletion refuses symlinks and re-checks ``os.path.realpath`` containment.

Replay is ``collector.state_from_events`` over the saved events: the same ``fold`` code as live mode.
Standard library only. Thread-safe (one lock around every mutating operation).
"""
import datetime
import errno
import json
import os
import re
import secrets
import shutil
import sys
import threading

APP_DIR = "agent-team-dashboard"
STATE_ENV = "AGENT_TEAM_DASHBOARD_STATE"
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
MAX_RUNS = 50
MAX_BYTES = 200 * 1024 * 1024
MAX_STR = 300

# Keys that collector.fold reads. Everything else is dropped on save (defence in depth: the collector
# already redacts, the store never trusts that).
EVENT_KEYS = {
    "agent_spawned": ("parent", "depth", "tool_use_id", "name", "agent_type", "description", "model"),
    "agent_started": ("agent_id", "parent", "depth", "name", "agent_type", "description", "model", "resume"),
    "tool_started": ("tool_use_id", "tool", "label", "cmd_len"),
    "tool_finished": ("tool_use_id", "is_error"),
    "file_touched": ("path", "op"),
    "usage": ("msg_id", "model", "advisor", "input", "output", "cache_read", "cache_write_5m",
              "cache_write_1h"),
    "agent_finished": ("status",),
}
COMMON_KEYS = ("type", "ts", "agent")
_BASH_LABEL = re.compile(r"^Bash(: \S{1,30})?$")
_RUN_CMD_LABEL = re.compile(r"^run_command(: \S{1,30})?$")


class StoreError(Exception):
    """Error with an HTTP-style status: 400 bad id / symlink, 404 missing, 409 live run."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def default_state_dir(env=None):
    env = os.environ if env is None else env
    explicit = env.get(STATE_ENV)
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    base = env.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, APP_DIR)


def utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_run_id(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return "%s-%s" % (now.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3))


def valid_run_id(run_id):
    return isinstance(run_id, str) and len(run_id) == 22 and RUN_ID_RE.match(run_id) is not None


def _collector():
    """The collector module (a sibling file); imported lazily so store.py has no import-time deps."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import collector
    return collector


def _clip(v):
    return v[:MAX_STR] if isinstance(v, str) else v


def redact_event(ev):
    """Whitelisted, size-capped copy of ``ev`` (or None when it is not a known event type)."""
    if not isinstance(ev, dict):
        return None
    allowed = EVENT_KEYS.get(ev.get("type"))
    if allowed is None:
        return None
    out = {}
    for k in COMMON_KEYS + allowed:
        if k not in ev:
            continue
        v = ev[k]
        if v is None or isinstance(v, (bool, int, float)):
            out[k] = v
        elif isinstance(v, str):
            out[k] = _clip(v)
        # lists, dicts and anything else are dropped
    if out.get("type") == "tool_started":
        label = out.get("label")
        for shell_tool, rx in (("Bash", _BASH_LABEL), ("run_command", _RUN_CMD_LABEL)):
            if out.get("tool") == shell_tool or (isinstance(label, str) and label.startswith(shell_tool)):
                if not (isinstance(label, str) and rx.match(label)):
                    out["label"] = shell_tool
                break
    return out


def _write_private(path, data):
    """Atomically replace ``path`` with ``data`` (bytes), mode 0600, never following a symlink."""
    tmp = "%s.tmp.%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _dir_size(path):
    total = 0
    try:
        for name in os.listdir(path):
            try:
                st = os.lstat(os.path.join(path, name))
            except OSError:
                continue
            total += st.st_size
    except OSError:
        pass
    return total


class RunWriter:
    """Appends events of one live run and keeps its summary.json current."""

    def __init__(self, store, run_id, summary):
        self.store, self.run_id, self.summary = store, run_id, summary
        self.dir = os.path.join(store.runs_dir, run_id)
        self.fd = os.open(os.path.join(self.dir, "events.jsonl"),
                          os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        self.closed = False

    def append(self, events):
        """Append redacted events (one write per call, so a crash loses at most the last line)."""
        lines = []
        for ev in events:
            r = redact_event(ev)
            if r is not None:
                lines.append(json.dumps(r, separators=(",", ":"), ensure_ascii=False))
        if not lines or self.closed:
            return 0
        os.write(self.fd, ("\n".join(lines) + "\n").encode("utf-8"))
        return len(lines)

    def update(self, snapshot, ended=None):
        """Refresh summary.json from a collector snapshot. ``ended``: ISO time or None (still going)."""
        if self.closed:
            return self.summary
        self.summary = summarize(self.summary, snapshot, ended)
        self.store._write_summary(self.run_id, self.summary)
        return self.summary

    def close(self, snapshot=None, ended=None):
        """Finish the run: final summary, release the live flag, prune old runs."""
        if self.closed:
            return self.summary
        if snapshot is not None:
            self.update(snapshot, ended or utc_now_iso())
        elif ended:
            self.summary = dict(self.summary, ended=ended)
            self.store._write_summary(self.run_id, self.summary)
        self.closed = True
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.store._release(self.run_id)
        self.store.prune()
        return self.summary


def summarize(base, snapshot, ended=None):
    """Summary dict from a collector snapshot. ``agents`` counts subagents (main excluded)."""
    agents = [a for a in snapshot.get("agents") or [] if a.get("id") != "main"]
    totals = snapshot.get("totals") or {}
    run = snapshot.get("run") or {}
    tok = (totals.get("tokens") or {}).get("total") or 0
    out = dict(base)
    out.update({
        "started": run.get("started") or base.get("started") or utc_now_iso(),
        "ended": ended,
        "agents": len(agents),
        "tokens": int(tok),
        "cost_usd": totals.get("cost_usd"),
        "errors": int((totals.get("tools") or {}).get("errors") or 0)
        + sum(1 for a in agents if a.get("status") == "error"),
    })
    return out


class Store:
    def __init__(self, state_dir=None, max_runs=MAX_RUNS, max_bytes=MAX_BYTES, saving=True):
        self.state_dir = os.path.abspath(state_dir or default_state_dir())
        self.runs_dir = os.path.join(self.state_dir, "runs")
        self.max_runs, self.max_bytes, self.saving = max_runs, max_bytes, saving
        self._lock = threading.RLock()
        self._live = set()
        self.ensure_dirs()

    # ------------------------------------------------------------------ dirs

    def ensure_dirs(self):
        for d in (self.state_dir, self.runs_dir):
            if not os.path.isdir(d):
                os.makedirs(d, mode=0o700, exist_ok=True)
            try:
                os.chmod(d, 0o700)                       # makedirs is masked by umask
            except OSError:
                pass

    def _run_path(self, run_id):
        """Validated path of a run dir. 400 for a bad id or a symlink; containment re-checked."""
        if not valid_run_id(run_id):
            raise StoreError(400, "invalid run id")
        path = os.path.join(self.runs_dir, run_id)
        if os.path.islink(path):
            raise StoreError(400, "refusing symlink")
        root = os.path.realpath(self.runs_dir)
        if os.path.dirname(os.path.realpath(path)) != root:
            raise StoreError(400, "run path escapes the runs dir")
        return path

    def _existing_path(self, run_id):
        path = self._run_path(run_id)
        if not os.path.isdir(path):
            raise StoreError(404, "run not found")
        return path

    # ------------------------------------------------------------------ live runs

    def start_run(self, session_id=None, cwd=None, partial=False, started=None):
        """Create a run dir and return its RunWriter, or None when saving is off (--no-save)."""
        if not self.saving:
            return None
        with self._lock:
            self.ensure_dirs()
            for _ in range(10):
                run_id = new_run_id()
                path = os.path.join(self.runs_dir, run_id)
                try:
                    os.mkdir(path, 0o700)
                    break
                except FileExistsError:
                    continue
            else:
                raise StoreError(500, "could not allocate a run id")
            os.chmod(path, 0o700)
            summary = {"run_id": run_id, "started": started or utc_now_iso(), "ended": None,
                       "session_id": session_id, "cwd": cwd, "agents": 0, "tokens": 0,
                       "cost_usd": None, "errors": 0, "partial": bool(partial)}
            self._live.add(run_id)
            w = RunWriter(self, run_id, summary)
            self._write_summary(run_id, summary)
            return w

    def _release(self, run_id):
        with self._lock:
            self._live.discard(run_id)

    def is_live(self, run_id):
        with self._lock:
            return run_id in self._live

    def _write_summary(self, run_id, summary):
        with self._lock:
            path = os.path.join(self.runs_dir, run_id)
            if not os.path.isdir(path):                   # deleted under us: nothing to update
                return
            data = json.dumps({k: v for k, v in summary.items() if k != "live"}, indent=1).encode("utf-8")
            _write_private(os.path.join(path, "summary.json"), data)

    # ------------------------------------------------------------------ read

    def _read_summary(self, run_id):
        path = os.path.join(self.runs_dir, run_id, "summary.json")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                data = json.loads(f.read(1 << 20).decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def get_summary(self, run_id):
        self._existing_path(run_id)
        s = self._read_summary(run_id) or {"run_id": run_id, "started": None, "ended": None,
                                           "session_id": None, "cwd": None, "agents": 0, "tokens": 0,
                                           "cost_usd": None, "errors": 0, "partial": True}
        s = dict(s)
        s["run_id"] = run_id
        s["live"] = self.is_live(run_id)
        s.setdefault("partial", False)
        return s

    def list_runs(self):
        """Summaries, newest first (run ids sort by their UTC timestamp). Bad entries are skipped."""
        try:
            names = os.listdir(self.runs_dir)
        except OSError:
            return []
        out = []
        for name in sorted(names, reverse=True):
            if not valid_run_id(name):
                continue
            try:
                out.append(self.get_summary(name))
            except StoreError:
                continue
        return out

    def load_events(self, run_id):
        """Saved events of a run. A truncated or malformed line (crash mid-write) is skipped."""
        path = self._existing_path(run_id)
        events = []
        try:
            fd = os.open(os.path.join(path, "events.jsonl"), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as e:
            if e.errno in (errno.ENOENT,):
                return events
            raise StoreError(400, "unreadable run") from e
        with os.fdopen(fd, "rb") as f:
            for raw in f:
                try:
                    ev = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    events.append(ev)
        return events

    def load_state(self, run_id, pricing=None):
        """(summary, folded collector state) for a saved run: the same fold as live mode."""
        collector = _collector()
        summary = self.get_summary(run_id)
        events = self.load_events(run_id)
        return summary, collector.state_from_events(events, summary.get("session_id"), pricing)

    # ------------------------------------------------------------------ delete / prune

    def delete(self, run_id):
        with self._lock:
            path = self._existing_path(run_id)
            if run_id in self._live:
                raise StoreError(409, "run is live")
            shutil.rmtree(path)
        return run_id

    def prune(self, max_runs=None, max_bytes=None):
        """Delete the oldest non-live runs beyond the count or size limits. Returns deleted ids."""
        max_runs = self.max_runs if max_runs is None else max_runs
        max_bytes = self.max_bytes if max_bytes is None else max_bytes
        deleted = []
        with self._lock:
            try:
                names = [n for n in os.listdir(self.runs_dir) if valid_run_id(n)
                         and not os.path.islink(os.path.join(self.runs_dir, n))]
            except OSError:
                return deleted
            names.sort()                                   # oldest first
            sizes = {n: _dir_size(os.path.join(self.runs_dir, n)) for n in names}
            total = sum(sizes.values())
            remaining = list(names)
            for n in names:
                if len(remaining) <= max_runs and total <= max_bytes:
                    break
                if n in self._live:
                    continue
                try:
                    shutil.rmtree(self._run_path(n))
                except (OSError, StoreError):
                    continue
                remaining.remove(n)
                total -= sizes[n]
                deleted.append(n)
        return deleted
