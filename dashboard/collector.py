"""Collector for the /agent-team dashboard: tails Claude Code transcripts into normalized events.

Pure logic: standard library only, no network, read-only access to transcript files.

Data flow
    transcript lines --Collector.poll()--> normalized events --fold()--> state --to_state()--> snapshot JSON

* ``Collector(session_path)`` follows the main transcript ``<id>.jsonl`` and every
  ``<id>/subagents/agent-*.jsonl`` beside it. ``poll()`` reads what was appended since the last
  call, returns the new normalized events (already folded into ``Collector.state``).
* ``fold(state, event)`` is the ONLY way state changes, shared by live polling and by replay of a
  saved ``events.jsonl`` (``state_from_events``). Cost is computed inside ``fold`` from the
  event's tokens, so saved events stay valid when pricing.json changes.
* ``to_state(state, ...)`` / ``Collector.snapshot()`` build the JSON served at ``/state``.

Redaction: prompts, assistant text and tool_result bodies are never stored. Bash keeps only the
first word and the command length. Tool inputs keep only file paths (relative to the session cwd
or a basename) and short labels.

Not thread-safe by itself except that ``Collector.poll`` and ``Collector.snapshot`` share a lock.
"""
import datetime
import glob
import json
import os
import posixpath
import re
import threading
import time
import urllib.parse

SCHEMA = 1
MAX_LINE_BYTES = 16 * 1024 * 1024
READ_CHUNK = 1 << 20
STALL_SECONDS = 120.0
RUN_IDLE_SECONDS = 300.0
NO_META_POLLS = 3          # polls to wait for agent-X.meta.json before binding an agent without it
AGENT_TOOLS = ("Agent", "Task")
FILE_TOOLS = {"Read": (("file_path",), "read"), "Edit": (("file_path",), "edit"),
              "MultiEdit": (("file_path",), "edit"), "Write": (("file_path",), "write"),
              "NotebookEdit": (("notebook_path", "file_path"), "edit")}
AGY_FILE_TOOLS = {"read_file": "read", "edit_file": "edit", "write_file": "write"}
_AGY_CONV_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
TOKEN_KEYS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
IGNORED_TYPES = frozenset((
    "attachment", "system", "api-request", "api-request-blob", "api-request-shape", "api-request-route",
    "last-prompt", "mode", "permission-mode", "session-owner", "atis-latch", "ai-title", "custom-title",
    "agent-name", "agent-color", "pr-link", "tools-used", "file-history-snapshot", "file-history-delta",
    "data-flow-records", "data-flow-incomplete", "cost-state", "relocated", "derived-from",
    "continued-in", "bridge-session", "worktree-state", "progress", "summary"))
MAX_UNKNOWN_TYPES = 20


# --------------------------------------------------------------------------------------- pricing

_PRICING = None


def load_pricing(path=None):
    """Load pricing.json (default: the one next to this file). Missing file -> no known models."""
    global _PRICING
    if path is None and _PRICING is not None:
        return _PRICING
    p = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "pricing.json")
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {"models": {}}
    if path is None:
        _PRICING = data
    return data


def _price_entry(pricing, model):
    models = (pricing or {}).get("models") or {}
    if not isinstance(model, str):
        return None
    if model in models:
        return models[model]
    base = re.sub(r"\[[^\]]*\]$", "", model)          # "claude-x[1m]" -> "claude-x"
    base = re.sub(r"-\d{8}$", "", base)               # "claude-x-20251001" -> "claude-x"
    return models.get(base)


def compute_cost(pricing, model, tokens):
    """USD cost of ONE request (or None when the model/rate is unknown).

    tokens: dict with input, output, cache_read, cache_write_5m, cache_write_1h. The 5m and 1h cache
    writes are priced separately and are NOT added on top of cache_creation_input_tokens (the
    collector already split that total). A model with a ``long_context`` block (Haiku 5.5) switches
    to that price set when the request's prompt (input + cache read + cache writes) exceeds the
    threshold, so cost must be computed per request, never from aggregated tokens.
    """
    entry = _price_entry(pricing, model)
    if not isinstance(entry, dict):
        return None
    t = {k: int(tokens.get(k) or 0) for k in TOKEN_KEYS}
    rates = entry
    lc = entry.get("long_context")
    if isinstance(lc, dict):
        prompt = t["input"] + t["cache_read"] + t["cache_write_5m"] + t["cache_write_1h"]
        if prompt > lc.get("threshold_prompt_tokens", float("inf")):
            rates = lc
    total = 0.0
    for k in TOKEN_KEYS:
        if not t[k]:
            continue
        r = rates.get(k)
        if not isinstance(r, (int, float)):
            return None
        total += t[k] * r
    return total / 1e6


# ------------------------------------------------------------------------------- state and fold

LOOP_KEEP = 8   # tool signatures kept per agent for loop detection
QUIET_TOOLS = ("SubagentHandback",)   # never shown as last activity, never counted for loops

def new_state(session_id=None):
    return {
        "session_id": session_id, "started": None, "last_event": None,
        "agents": {}, "order": [], "files": {}, "unpriced": {},
        "counters": {"lines": 0, "unknown_lines": 0, "malformed_lines": 0, "oversize_lines": 0,
                     "foreign_lines": 0, "resets": 0, "files": 0, "unknown_types": {}},
        "_seen_msgs": set(),
    }


def _new_agent(key, parent, depth):
    return {"id": key, "agent_id": None, "parent": parent, "depth": depth, "name": None,
            "agent_type": None, "description": None, "model": None, "model_alias": None,
            "status": "queued", "spawned_at": None, "started_at": None, "finished_at": None,
            "last_ts": None, "messages": 0, "tools_started": 0, "tools_errors": 0,
            "open_tools": {}, "tokens": dict.fromkeys(TOKEN_KEYS, 0), "cost": 0.0, "priced_msgs": 0,
            "files": set(), "recent": [], "last_label": None, "err_streak": 0}


def _ensure(state, key, ev):
    node = state["agents"].get(key)
    if node is None:
        if key == "main":
            node = _new_agent("main", None, 0)
            node["name"] = "main"
            node["status"] = "running"
        else:
            node = _new_agent(key, ev.get("parent") or "main", ev.get("depth") if isinstance(ev.get("depth"), int) else 1)
        state["agents"][key] = node
        state["order"].append(key)
    return node


def _fill(node, ev):
    """Set descriptive fields from an event without overwriting what is already known."""
    for src, dst in (("name", "name"), ("agent_type", "agent_type"), ("description", "description"),
                     ("model", "model_alias")):
        if ev.get(src) and not node[dst]:
            node[dst] = ev[src]


def fold(state, event, pricing=None):
    """Apply one normalized event to ``state`` (mutates and returns it). Unknown types are ignored."""
    t = event.get("type")
    if t not in ("agent_spawned", "agent_started", "tool_started", "tool_finished", "file_touched",
                 "usage", "agent_finished"):
        return state
    ts = event.get("ts")
    if isinstance(ts, str):
        if state["started"] is None:
            state["started"] = ts
        if state["last_event"] is None or ts > state["last_event"]:
            state["last_event"] = ts
    _ensure(state, "main", {})
    key = event.get("agent") or "main"
    node = _ensure(state, key, event)
    if isinstance(ts, str) and (node["last_ts"] is None or ts > node["last_ts"]):
        node["last_ts"] = ts

    if t == "agent_spawned":
        _fill(node, event)
        if key != "main":                    # emitted by the real parent: authoritative over a guess
            node["parent"] = event.get("parent") or node["parent"]
            if isinstance(event.get("depth"), int):
                node["depth"] = event["depth"]
        if node["spawned_at"] is None:
            node["spawned_at"] = ts
    elif t == "agent_started":
        _fill(node, event)
        if isinstance(event.get("agent_id"), str):
            node["agent_id"] = event["agent_id"]
        if node["started_at"] is None:
            node["started_at"] = ts
        if node["status"] == "queued" or (event.get("resume") and node["status"] in ("done", "error")):
            node["status"] = "running"
            node["finished_at"] = None
    elif t == "agent_finished":
        if node["status"] not in ("done", "error"):
            node["status"] = "error" if event.get("status") == "error" else "done"
            node["finished_at"] = ts
            node["open_tools"].clear()
    else:
        if node["status"] == "queued" or (event.get("resume") and node["status"] in ("done", "error")):
            node["status"] = "running"
            node["finished_at"] = None
        if node["started_at"] is None and key != "main":
            node["started_at"] = ts          # first timestamped activity of the agent
        if t == "tool_started":
            node["tools_started"] += 1
            label = event.get("label") or event.get("tool") or "tool"
            node["open_tools"][event.get("tool_use_id")] = label
            if event.get("tool") not in QUIET_TOOLS:    # bookkeeping calls say nothing about the work
                node["last_label"] = label
                _record_call(node, event.get("tool"), label, event.get("cmd_len"))
        elif t == "tool_finished":
            node["open_tools"].pop(event.get("tool_use_id"), None)
            if event.get("is_error"):
                node["tools_errors"] += 1
                node["err_streak"] += 1
            else:
                node["err_streak"] = 0
        elif t == "file_touched":
            path, op = event.get("path"), event.get("op")
            if isinstance(path, str) and path:
                f = state["files"].setdefault(path, {"reads": 0, "edits": 0, "writes": 0, "agents": set()})
                f[{"read": "reads", "write": "writes"}.get(op, "edits")] += 1
                f["agents"].add(key)
                node["files"].add(path)
                last = node["recent"][-1] if node["recent"] else None
                if last and last["sig"] is not None and not last["path"]:
                    last["path"] = True
                    last["sig"] += (path,)       # same tool + same label on another file is another call
        elif t == "usage":
            _fold_usage(state, node, event, pricing)
    return state


def _record_call(node, tool, label, cmd_len):
    """Remember the signature of a tool call (bounded). Labels hold no arguments, so a bare label
    (``Grep``, ``WebFetch``) cannot tell two calls apart: its signature is None and never repeats."""
    cl = cmd_len if isinstance(cmd_len, int) and not isinstance(cmd_len, bool) else 0
    sig = (tool, label, cl) if (label != tool or cl) else None
    node["recent"].append({"sig": sig, "label": label, "path": False})
    del node["recent"][:-LOOP_KEEP]


def _loop(node, active):
    """Loop verdict from the last LOOP_KEEP tool calls: same signature 3 times in a row, or 4 of the
    last 6, or 3+ failed tool results in a row. Never looping once the agent is done or errored."""
    sigs = [(e["sig"], e["label"]) for e in node["recent"]]
    run, label = 0, None
    if sigs and sigs[-1][0] is not None:
        label = sigs[-1][1]
        for sg, _ in reversed(sigs):
            if sg != sigs[-1][0]:
                break
            run += 1
    win = sigs[-6:]
    top, top_label = 0, None
    for sg, lb in win:
        if sg is not None:
            c = sum(1 for x, _ in win if x == sg)
            if c > top:
                top, top_label = c, lb
    count = max(top, run)
    reason = None
    if run >= 3:
        reason = "%s \u00d7%d in a row" % (label, run)
    elif top >= 4:
        reason = "%s \u00d7%d in last %d calls" % (top_label, top, len(win))
    elif node["err_streak"] >= 3:
        reason = "%d failed tool calls in a row" % node["err_streak"]
        count = max(count, node["err_streak"])
    if not active or reason is None:
        return {"looping": False, "count": count, "reason": None}
    return {"looping": True, "count": count, "reason": reason}


def _fold_usage(state, node, ev, pricing):
    mid = ev.get("msg_id")
    if mid is not None:
        if mid in state["_seen_msgs"]:
            return
        state["_seen_msgs"].add(mid)
    tokens = {k: int(ev.get(k) or 0) for k in TOKEN_KEYS}
    for k in TOKEN_KEYS:
        node["tokens"][k] += tokens[k]
    model = ev.get("model")
    if not ev.get("advisor"):
        node["messages"] += 1
        if model and model != "<synthetic>":
            node["model"] = model
    cost = compute_cost(pricing if pricing is not None else load_pricing(), model, tokens)
    if cost is None:
        m = model or "unknown"
        state["unpriced"][m] = state["unpriced"].get(m, 0) + 1
    else:
        node["cost"] += cost
        node["priced_msgs"] += 1


def state_from_events(events, session_id=None, pricing=None):
    """Replay saved events into a fresh state (same fold as the live collector)."""
    state = new_state(session_id)
    for ev in events:
        fold(state, ev, pricing)
    return state


def _parse_ts(ts):
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def _elapsed(start, end):
    a, b = _parse_ts(start), _parse_ts(end)
    if a is None or b is None:
        return None
    try:
        return max(0.0, round((b - a).total_seconds(), 3))
    except TypeError:
        return None


def to_state(state, stalled=(), run_ended=False):
    """JSON-serialisable snapshot of ``state``.

    ``stalled``: agent keys to show as "stalled" (only applied to queued/running agents).
    ``run_ended``: the run-end rule fired (decided by the Collector, needs wall-clock idle time).
    """
    has_events = state["last_event"] is not None or bool(state["agents"])
    status = "empty" if not has_events else ("ended" if run_ended else "running")
    agents, totals = [], dict.fromkeys(TOKEN_KEYS, 0)
    cost, priced, tools_started, tools_errors = 0.0, 0, 0, 0
    for key in state["order"]:
        n = state["agents"][key]
        st = n["status"]
        if key == "main" and run_ended:
            st = "done"
        elif key in stalled and st in ("queued", "running"):
            st = "stalled"
        action = None
        if st not in ("done", "error") and n["open_tools"]:
            action = list(n["open_tools"].values())[-1]
        activity = ((action if action not in QUIET_TOOLS else None) or n["last_label"] or n["description"] or None)
        activity = activity[:60] if isinstance(activity, str) else None
        start = state["started"] if key == "main" else (n["started_at"] or n["spawned_at"])
        end = n["finished_at"] or (state["last_event"] if key == "main" else n["last_ts"])
        tok = dict(n["tokens"])
        tok["total"] = sum(n["tokens"].values())
        for k in TOKEN_KEYS:
            totals[k] += n["tokens"][k]
        cost += n["cost"]
        priced += n["priced_msgs"]
        tools_started += n["tools_started"]
        tools_errors += n["tools_errors"]
        agents.append({
            "id": key, "agent_id": n["agent_id"], "parent": n["parent"], "depth": n["depth"],
            "name": n["name"], "agent_type": n["agent_type"], "description": n["description"],
            "model": n["model"] or n["model_alias"], "status": st, "current_action": action,
            "spawned_at": n["spawned_at"], "started_at": n["started_at"], "finished_at": n["finished_at"],
            "last_ts": n["last_ts"], "elapsed_s": _elapsed(start, end), "messages": n["messages"],
            "turns": n["messages"], "activity": activity, "loop": _loop(n, st not in ("done", "error")),
            "tools": {"started": n["tools_started"], "errors": n["tools_errors"], "open": len(n["open_tools"])},
            "tokens": tok, "cost_usd": n["cost"] if n["priced_msgs"] else None, "files": len(n["files"])})
    totals["total"] = sum(totals[k] for k in TOKEN_KEYS)
    ids = {a["id"] for a in agents}
    nodes = [{"id": a["id"], "label": a["name"] or (a["description"] or "")[:40] or a["agent_type"] or a["id"],
              "status": a["status"], "depth": a["depth"], "turns": a["turns"], "activity": a["activity"],
              "loop": dict(a["loop"])} for a in agents]
    edges = [{"from": a["parent"], "to": a["id"]} for a in agents if a["parent"] in ids]
    files = [{"path": p, "reads": f["reads"], "edits": f["edits"], "writes": f["writes"],
              "agents": sorted(f["agents"])} for p, f in sorted(state["files"].items())]
    c = state["counters"]
    return {
        "schema": SCHEMA, "session_id": state["session_id"],
        "run": {"status": status, "started": state["started"], "last_event": state["last_event"],
                "ended": state["last_event"] if status == "ended" else None},
        "agents": agents, "graph": {"nodes": nodes, "edges": edges}, "files": files,
        "totals": {"tokens": totals, "cost_usd": cost if priced else None,
                   "cost_partial": bool(state["unpriced"]), "unpriced_models": sorted(state["unpriced"]),
                   "tools": {"started": tools_started, "errors": tools_errors}},
        "counters": {**{k: v for k, v in c.items() if k != "unknown_types"},
                     "unknown_types": dict(c["unknown_types"])},
    }


# ------------------------------------------------------------------------------------ collector

def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def _tokens(u):
    """Normalise a usage dict. cache_creation_input_tokens is the SUM of the 5m and 1h parts, so a
    missing breakdown counts as 5m and a remainder is added to 5m; parts are never added twice."""
    total = _int(u.get("cache_creation_input_tokens"))
    w5 = w1 = 0
    cc = u.get("cache_creation")
    if isinstance(cc, dict):
        w5, w1 = _int(cc.get("ephemeral_5m_input_tokens")), _int(cc.get("ephemeral_1h_input_tokens"))
    if w5 + w1 < total:
        w5 += total - (w5 + w1)
    return {"input": _int(u.get("input_tokens")), "output": _int(u.get("output_tokens")),
            "cache_read": _int(u.get("cache_read_input_tokens")), "cache_write_5m": w5, "cache_write_1h": w1}


def _short(v, n):
    return v[:n] if isinstance(v, str) and v else None


def _shell_label(tool_name, cmd):
    word = cmd.split(None, 1)[0] if isinstance(cmd, str) and cmd.strip() else ""
    if "=" in word:
        word = "env"                                      # VAR=secret cmd ...: do not keep the assignment
    word = posixpath.basename(word)[:30]
    return ("%s: %s" % (tool_name, word) if word else tool_name), {"cmd_len": len(cmd) if isinstance(cmd, str) else 0}


def _unwrap_arg(v):
    if isinstance(v, str) and len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _agy_session_id(path):
    logs_dir = os.path.dirname(os.path.abspath(path))
    sys_dir = os.path.dirname(logs_dir)
    if os.path.basename(logs_dir) == "logs" and os.path.basename(sys_dir) == ".system_generated":
        return os.path.basename(os.path.dirname(sys_dir)) or None
    return None


def _agy_brain_dir(path):
    if not _agy_session_id(path):
        return None
    logs_dir = os.path.dirname(os.path.abspath(path))
    return os.path.dirname(os.path.dirname(os.path.dirname(logs_dir)))


def _agy_is_error(status, content, tool=None):
    if isinstance(status, str) and status.upper() in ("ERROR", "FAILED", "CANCELLED"):
        return True
    if not isinstance(content, str) or not content:
        return False
    body = re.sub(r"^(?:(?:Created|Completed)\s+At:[^\n]*\n\s*)+", "", content.lstrip())
    if re.match(r"^(?:error|failed|exception)\b[:\s]", body, re.I):
        return True
    if tool == "run_command":
        m = re.match(r"Command exited with code (\d+)", body)
        return bool(m and int(m.group(1)) != 0)
    return False


def _parse_subagent_generic(content, brain_dir=None):
    if not isinstance(content, str) or not content:
        return None, None
    conv_id = uri = None
    idx = content.find("{")
    if idx >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(content, idx)
            if isinstance(obj, dict):
                conv_id, uri = obj.get("conversationId"), obj.get("logAbsoluteUri")
        except ValueError:
            pass
    if not isinstance(conv_id, str):
        cm = re.search(r'"conversationId"\s*:\s*"([^"]+)"', content)
        conv_id = cm.group(1) if cm else None
    if not isinstance(uri, str):
        um = re.search(r'"logAbsoluteUri"\s*:\s*"([^"]+)"', content)
        uri = um.group(1) if um else None
    if not isinstance(conv_id, str) or not _AGY_CONV_RE.match(conv_id):
        return None, None
    if not isinstance(uri, str) or not uri:
        return conv_id, None
    parsed = urllib.parse.urlsplit(uri)
    if parsed.scheme.lower() != "file" or parsed.netloc not in ("", "localhost"):
        return conv_id, None
    raw_path = urllib.parse.unquote(parsed.path)
    if "\x00" in raw_path or not os.path.isabs(raw_path):
        return conv_id, None
    sub_path = os.path.normpath(raw_path)
    if not os.path.isabs(sub_path) or os.path.basename(sub_path) != "transcript.jsonl":
        return conv_id, None
    if brain_dir is not None:
        brain_real = os.path.realpath(brain_dir)
        sub_real = os.path.realpath(sub_path)
        expected_real = os.path.normpath(
            os.path.join(brain_real, conv_id, ".system_generated", "logs", "transcript.jsonl"))
        if not sub_real.startswith(brain_real + os.sep) or sub_real != expected_real:
            return conv_id, None
    return conv_id, sub_path


class _Tail:
    __slots__ = ("path", "key", "inode", "offset", "buf", "skipping")

    def __init__(self, path, key):
        self.path, self.key = path, key
        self.inode, self.offset, self.buf, self.skipping = None, 0, b"", False


class Collector:
    """Follows one session's transcripts. ``poll()`` -> new events; ``snapshot()`` -> state JSON."""

    def __init__(self, session_path, session_id=None, pricing=None, stall_seconds=STALL_SECONDS,
                 idle_seconds=RUN_IDLE_SECONDS, clock=time.monotonic, max_line_bytes=MAX_LINE_BYTES,
                 host="claude", cwd=None):
        self.path = os.fspath(session_path)
        self.host = host
        stem = os.path.basename(self.path)
        stem = stem[:-6] if stem.endswith(".jsonl") else stem
        if session_id is None and host == "agy":
            session_id = _agy_session_id(self.path)
        self.session_id = session_id or stem
        self.subdir = os.path.join(os.path.dirname(os.path.abspath(self.path)), stem, "subagents")
        self.pricing = pricing if pricing is not None else load_pricing()
        self.stall_seconds, self.idle_seconds = stall_seconds, idle_seconds
        self.clock, self.max_line = clock, max_line_bytes
        self.state = new_state(self.session_id)
        self._lock = threading.RLock()
        self._main = _Tail(self.path, "main")
        self._tails = {}                  # subagent file path -> _Tail
        self._seen_tools, self._done_tools = set(), set()
        self._spawn = {}                  # Agent tool_use id -> node key (same string)
        self._agent_key = {}              # agentId -> node key
        self._handback = {}               # SubagentHandback tool_use id -> node key
        self._finished = set()
        self._act = {}                    # node key -> monotonic time of last activity
        self._nometa = {}
        self._metas = {}                  # agent id -> (mtime, meta dict)
        self._conv_ids = {"main": self.session_id}
        self._conv_to_key = {}
        self._pending_tools = {}
        self._t0 = self.clock()
        self._events = None
        self._cwd = cwd

    # ---------------------------------------------------------------- public

    def poll(self):
        """Read everything appended since the last call. Returns the new normalized events."""
        with self._lock:
            self._events = events = []
            self._read_tail(self._main)
            if self.host == "agy":
                seen = set()
                while True:
                    pending = [t for p, t in list(self._tails.items()) if p not in seen]
                    if not pending:
                        break
                    for t in pending:
                        seen.add(t.path)
                        self._read_tail(t)
            else:
                self._discover()
                for t in list(self._tails.values()):
                    self._read_tail(t)
                self._check_meta_finished()
            self.state["counters"]["files"] = sum(1 for t in [self._main, *self._tails.values()] if t.inode is not None)
            self._events = None
            return events

    def snapshot(self):
        with self._lock:
            now = self.clock()
            stalled = {k for k, n in self.state["agents"].items()
                       if k != "main" and n["status"] in ("queued", "running")
                       and now - self._act.get(k, self._t0) > self.stall_seconds}
            return to_state(self.state, stalled, self._run_ended(now, stalled))

    # ---------------------------------------------------------------- run end / stall

    def _run_ended(self, now, stalled):
        st = self.state
        if st["last_event"] is None:
            return False
        main = st["agents"].get("main")
        if main and main["open_tools"]:
            return False                                  # an unanswered tool_use: never ended
        if now - self._act.get("main", self._t0) < self.idle_seconds:
            return False
        for k, n in st["agents"].items():
            if k != "main" and n["status"] in ("queued", "running") and k not in stalled:
                return False
        return True

    # ---------------------------------------------------------------- emitting

    def _emit(self, **ev):
        ev.setdefault("ts", None)
        fold(self.state, ev, self.pricing)
        self._events.append(ev)

    def _touch(self, key):
        self._act[key] = self.clock()

    # ---------------------------------------------------------------- file reading

    def _read_tail(self, t):
        try:
            st = os.stat(t.path)
        except OSError:
            return
        if t.inode is not None and (st.st_ino != t.inode or st.st_size < t.offset):
            t.offset, t.buf, t.skipping = 0, b"", False
            self.state["counters"]["resets"] += 1
        t.inode = st.st_ino
        if st.st_size == t.offset:
            return
        try:
            with open(t.path, "rb") as f:
                f.seek(t.offset)
                while True:
                    chunk = f.read(READ_CHUNK)
                    if not chunk:
                        break
                    t.offset += len(chunk)
                    self._feed(t, chunk)
        except OSError:
            return

    def _feed(self, t, data):
        if t.skipping:                                    # discarding the tail of an oversize line
            i = data.find(b"\n")
            if i < 0:
                return
            data, t.skipping = data[i + 1:], False
        parts = (t.buf + data).split(b"\n")
        t.buf = parts.pop()                               # incomplete last line stays buffered as bytes
        for raw in parts:
            self._line(t, raw)
        if len(t.buf) > self.max_line:
            self.state["counters"]["oversize_lines"] += 1
            t.buf, t.skipping = b"", True

    def _line(self, t, raw):
        if not raw.strip():
            return
        c = self.state["counters"]
        c["lines"] += 1
        if len(raw) > self.max_line:
            c["oversize_lines"] += 1
            return
        try:
            o = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            c["malformed_lines"] += 1
            return
        if not isinstance(o, dict):
            c["malformed_lines"] += 1
            return
        if self.host == "agy":
            self._agy_line(t, o, c)
            return
        sid = o.get("sessionId")
        if sid is not None and sid != self.session_id:
            c["foreign_lines"] += 1                       # copied from a resumed-from session
            return
        typ = o.get("type")
        ts = o.get("timestamp") if isinstance(o.get("timestamp"), str) else None
        line_cwd = o.get("cwd") if isinstance(o.get("cwd"), str) and o.get("cwd") else None
        if line_cwd:
            self._cwd = line_cwd
        cwd = line_cwd or self._cwd
        if typ == "assistant":
            self._touch(t.key)
            self._assistant(o, t.key, ts, cwd)
        elif typ == "user":
            self._touch(t.key)
            self._user(o, t.key, ts)
        elif typ == "queue-operation":
            if o.get("operation") == "enqueue" and isinstance(o.get("content"), str):
                self._notification(o["content"], ts)
        elif isinstance(typ, str) and (typ in IGNORED_TYPES or typ.startswith("artifact-")):
            pass
        else:
            c["unknown_lines"] += 1
            ut = c["unknown_types"]
            name = typ if isinstance(typ, str) else "<none>"
            if name in ut or len(ut) < MAX_UNKNOWN_TYPES:
                ut[name] = ut.get(name, 0) + 1

    # ---------------------------------------------------------------- assistant lines

    def _assistant(self, o, key, ts, cwd):
        msg = o.get("message")
        if not isinstance(msg, dict):
            return
        mid = msg.get("id") or o.get("requestId") or o.get("uuid")
        u = msg.get("usage")
        if isinstance(u, dict) and (mid is None or mid not in self.state["_seen_msgs"]):
            self._usage(mid, msg.get("model"), u, key, ts)
        blocks = msg.get("content")
        if isinstance(blocks, list):
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    self._tool_use(b, key, ts, cwd)

    def _usage(self, mid, model, u, key, ts):
        rows = [(mid, model, u, False)]
        for i, it in enumerate(u.get("iterations") or []):
            if isinstance(it, dict) and it.get("type") == "advisor_message":
                rows.append(("%s#adv%d" % (mid, i), it.get("model"), it, True))
        for msg_id, mdl, row, advisor in rows:
            tok = _tokens(row)
            if mdl == "<synthetic>" or not any(tok.values()) or msg_id in self.state["_seen_msgs"]:
                continue
            self._emit(type="usage", ts=ts, agent=key, msg_id=msg_id, model=mdl or "unknown",
                       advisor=advisor, **tok)

    def _rel(self, p, cwd):
        if not isinstance(p, str) or not p:
            return None
        base = posixpath.basename(p.rstrip("/")) or None
        root = (cwd or "").rstrip("/")
        if root and p.startswith(root + "/"):
            rel = p[len(root) + 1:]
        elif not p.startswith("/"):
            rel = p
        else:
            return base
        return base if ".." in rel.split("/") else (rel or base)

    def _label(self, name, inp):
        """Short human label + extras for tool_started. Never includes commands, patterns or contents."""
        extra = {}
        if name == "Bash":
            return _shell_label("Bash", inp.get("command"))
        if name in FILE_TOOLS:
            for field in FILE_TOOLS[name][0]:
                p = inp.get(field)
                if isinstance(p, str) and p:
                    return "%s: %s" % (name, posixpath.basename(p.rstrip("/"))[:60]), extra
            return name, extra
        if name in AGENT_TOOLS:
            d = _short(inp.get("description"), 40)
            return ("Agent: " + d if d else "Agent"), extra
        return name[:60], extra

    def _tool_use(self, b, key, ts, cwd):
        tid, name = b.get("id"), b.get("name")
        if not isinstance(tid, str) or not isinstance(name, str) or tid in self._seen_tools:
            return
        self._seen_tools.add(tid)
        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
        label, extra = self._label(name, inp)
        self._emit(type="tool_started", ts=ts, agent=key, tool_use_id=tid, tool=name, label=label, **extra)
        if name in FILE_TOOLS:
            for field in FILE_TOOLS[name][0]:
                if isinstance(inp.get(field), str):
                    path = self._rel(inp[field], cwd)
                    if path:
                        self._emit(type="file_touched", ts=ts, agent=key, path=path, op=FILE_TOOLS[name][1])
                    break
        if name in AGENT_TOOLS:
            self._spawn_agent(tid, key, inp, ts)
        elif name == "SubagentHandback":
            self._handback[tid] = key

    def _spawn_agent(self, tid, parent, inp, ts):
        if tid in self._spawn:
            return
        self._spawn[tid] = tid
        pnode = self.state["agents"].get(parent)
        depth = (pnode["depth"] if pnode else 0) + 1
        self._emit(type="agent_spawned", ts=ts, agent=tid, parent=parent, depth=depth, tool_use_id=tid,
                   name=_short(inp.get("name"), 60), agent_type=_short(inp.get("subagent_type"), 80),
                   description=_short(inp.get("description"), 120), model=_short(inp.get("model"), 80))
        self._touch(tid)

    # ---------------------------------------------------------------- user lines

    def _user(self, o, key, ts):
        msg = o.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        origin = o.get("origin")
        note = isinstance(origin, dict) and origin.get("kind") == "task-notification"
        if isinstance(content, str):
            if note:
                self._notification(content, ts)
            return
        if not isinstance(content, list):
            return
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_result":
                self._tool_result(b, o.get("toolUseResult"), key, ts)
            elif b.get("type") == "text" and note and isinstance(b.get("text"), str):
                self._notification(b["text"], ts)

    def _tool_result(self, b, tur, key, ts):
        tid = b.get("tool_use_id")
        if not isinstance(tid, str):
            return
        is_err = b.get("is_error") is True
        if tid not in self._done_tools:
            self._done_tools.add(tid)
            self._emit(type="tool_finished", ts=ts, agent=key, tool_use_id=tid, is_error=is_err)
        if tid in self._spawn:
            if isinstance(tur, dict):
                aid = tur.get("agentId")
                if isinstance(aid, str):
                    self._agent_key.setdefault(aid, tid)
                if tur.get("status") == "completed" and not is_err:
                    self._finish(tid, "done", ts)
            if is_err:
                self._finish(tid, "error", ts)
        elif tid in self._handback:
            self._finish(self._handback[tid], "error" if is_err else "done", ts)

    def _notification(self, text, ts):
        m = re.search(r"<tool-use-id>\s*([^<\s]+)\s*</tool-use-id>", text)
        if not m or m.group(1) not in self._spawn:
            return                                        # e.g. a background Bash task: not an agent
        s = re.search(r"<status>\s*([^<\s]+)\s*</status>", text)
        ok = bool(s) and s.group(1).lower() in ("completed", "complete", "success", "done")
        self._finish(m.group(1), "done" if ok else "error", ts)

    def _finish(self, key, status, ts):
        if key == "main" or key in self._finished:
            return
        self._finished.add(key)
        self._emit(type="agent_finished", ts=ts, agent=key, status=status)

    # ---------------------------------------------------------------- subagent files

    def _read_meta(self, aid):
        p = os.path.join(self.subdir, "agent-%s.meta.json" % aid)
        try:
            mtime = os.stat(p).st_mtime_ns
        except OSError:
            return None
        cached = self._metas.get(aid)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None                                   # being written; retry next poll
        if not isinstance(meta, dict):
            return None
        self._metas[aid] = (mtime, meta)
        return meta

    def _discover(self):
        pending = []
        for p in sorted(glob.glob(os.path.join(glob.escape(self.subdir), "agent-*.jsonl"))):
            if p in self._tails:
                continue
            aid = os.path.basename(p)[len("agent-"):-len(".jsonl")]
            meta = self._read_meta(aid)
            if meta and isinstance(meta.get("toolUseId"), str):
                k = meta["toolUseId"]
            elif aid in self._agent_key:
                k = self._agent_key[aid]
            elif meta is not None:
                k = "agent-" + aid
            else:
                self._nometa[p] = self._nometa.get(p, 0) + 1
                if self._nometa[p] < NO_META_POLLS:
                    continue                              # meta.json may still be on its way
                k = "agent-" + aid
            pending.append((p, aid, k, meta or {}))
        # Bind parents before children (file names are random, so sorted order proves nothing).
        progress = True
        while pending and progress:
            progress, rest = False, []
            for item in pending:
                pid = item[3].get("parentAgentId")
                if isinstance(pid, str) and pid not in self._agent_key:
                    rest.append(item)
                    continue
                self._bind(*item)
                progress = True
            pending = rest
        for item in pending:                              # parent file not there (yet): fold fixes the
            self._bind(*item)                             # parent when the real agent_spawned arrives

    def _bind(self, path, aid, key, meta):
        self._agent_key[aid] = key
        pid = meta.get("parentAgentId")
        parent = self._agent_key.get(pid, "main") if isinstance(pid, str) else "main"
        depth = meta.get("spawnDepth") if isinstance(meta.get("spawnDepth"), int) else None
        if depth is None:
            pn = self.state["agents"].get(parent)
            depth = (pn["depth"] if pn else 0) + 1
        self._tails[path] = _Tail(path, key)
        self._emit(type="agent_started", ts=None, agent=key, agent_id=aid, parent=parent, depth=depth,
                   name=_short(meta.get("name"), 60), agent_type=_short(meta.get("agentType"), 80),
                   description=_short(meta.get("description"), 120), model=_short(meta.get("model"), 80))
        self._touch(key)

    def _check_meta_finished(self):
        for t in self._tails.values():
            if t.key in self._finished:
                continue
            aid = os.path.basename(t.path)[len("agent-"):-len(".jsonl")]
            meta = self._read_meta(aid)
            if meta and meta.get("finished") is True:
                node = self.state["agents"].get(t.key)
                self._finish(t.key, "done", node["last_ts"] if node else None)

    # ---------------------------------------------------------------- agy lines

    def _agy_line(self, t, o, c):
        typ = o.get("type")
        ts = o.get("created_at") if isinstance(o.get("created_at"), str) else None
        if typ == "PLANNER_RESPONSE":
            self._touch(t.key)
            self._agy_planner(t, o, ts)
        elif typ == "GENERIC":
            self._touch(t.key)
            self._agy_generic(t, o, ts)
        elif typ == "SYSTEM_MESSAGE":
            self._touch(t.key)
            self._agy_system(o, ts)
        elif typ == "USER_INPUT":
            self._touch(t.key)
        else:
            c["unknown_lines"] += 1
            ut = c["unknown_types"]
            name = typ if isinstance(typ, str) else "<none>"
            if name in ut or len(ut) < MAX_UNKNOWN_TYPES:
                ut[name] = ut.get(name, 0) + 1

    def _agy_label(self, name, args):
        if name == "run_command":
            return _shell_label("run_command", args.get("CommandLine"))
        if name in AGY_FILE_TOOLS:
            p = args.get("Path")
            if isinstance(p, str) and p:
                return "%s: %s" % (name, posixpath.basename(p.rstrip("/"))[:60]), {}
            return name, {}
        if name == "invoke_subagent":
            role = _short(args.get("Role"), 40)
            return ("invoke_subagent: " + role if role else "invoke_subagent"), {}
        return name[:60], {}

    def _agy_planner(self, t, o, ts):
        step = o.get("step_index")
        conv_id = self._conv_ids.get(t.key, self.session_id)
        mid = ("%s:%s" % (conv_id, step)) if step is not None else None
        tok = {"input": _int(o.get("input_tokens")), "output": _int(o.get("output_tokens")),
               "cache_read": _int(o.get("cache_read_tokens")), "cache_write_5m": 0, "cache_write_1h": 0}
        model = o.get("model") if isinstance(o.get("model"), str) and o.get("model") else "unknown"
        if any(tok.values()) and (mid is None or mid not in self.state["_seen_msgs"]):
            self._emit(type="usage", ts=ts, agent=t.key, msg_id=mid, model=model, advisor=False, **tok)
        calls = o.get("tool_calls")
        has_calls = isinstance(calls, list) and len(calls) > 0
        if has_calls:
            if t.key != "main" and t.key in self._finished:
                node = self.state["agents"].get(t.key)
                fin_ts = node["finished_at"] if node else None
                if fin_ts is None or (ts is not None and ts > fin_ts):
                    self._finished.discard(t.key)
                    self._emit(type="agent_started", ts=ts, agent=t.key, resume=True)
            step_tag = step if step is not None else 0
            for i, tc in enumerate(calls):
                if not isinstance(tc, dict):
                    continue
                name = tc.get("name")
                if not isinstance(name, str) or not name:
                    continue
                tid = "%s:s%s:t%d" % (t.key, step_tag, i)
                if tid in self._seen_tools:
                    continue
                self._seen_tools.add(tid)
                raw_args = tc.get("args")
                args = {k: _unwrap_arg(v) for k, v in raw_args.items()} if isinstance(raw_args, dict) else {}
                label, extra = self._agy_label(name, args)
                self._emit(type="tool_started", ts=ts, agent=t.key, tool_use_id=tid, tool=name,
                           label=label, **extra)
                self._pending_tools.setdefault(t.key, []).append((tid, name))
                if name in AGY_FILE_TOOLS:
                    p = args.get("Path")
                    if isinstance(p, str):
                        rel = self._rel(p, self._cwd)
                        if rel:
                            self._emit(type="file_touched", ts=ts, agent=t.key, path=rel,
                                       op=AGY_FILE_TOOLS[name])
                elif name == "invoke_subagent":
                    self._agy_spawn(tid, t.key, args, ts)
        if t.key != "main" and not has_calls:
            status = o.get("status")
            if isinstance(status, str) and status.upper() in ("ERROR", "FAILED", "CANCELLED"):
                self._finish(t.key, "error", ts)
            elif status in (None, "DONE"):
                node = self.state["agents"].get(t.key)
                if node and (node["messages"] > 0 or node["tools_started"] > 0):
                    self._finish(t.key, "done", ts)

    def _agy_spawn(self, tid, parent, args, ts):
        if tid in self._spawn:
            return
        self._spawn[tid] = tid
        pnode = self.state["agents"].get(parent)
        depth = (pnode["depth"] if pnode else 0) + 1
        self._emit(type="agent_spawned", ts=ts, agent=tid, parent=parent, depth=depth, tool_use_id=tid,
                   name=_short(args.get("Role"), 60), agent_type=_short(args.get("TypeName"), 80),
                   model=_short(args.get("Model"), 80))
        self._touch(tid)

    def _agy_generic(self, t, o, ts):
        q = self._pending_tools.get(t.key)
        if not q:
            return
        content = o.get("content") if isinstance(o.get("content"), str) else ""
        idx = 0
        if "Created the following subagent:" in content:
            for i, (_, n) in enumerate(q):
                if n == "invoke_subagent":
                    idx = i
                    break
        tid, name = q.pop(idx)
        is_err = _agy_is_error(o.get("status"), content, name)
        if tid not in self._done_tools:
            self._done_tools.add(tid)
            self._emit(type="tool_finished", ts=ts, agent=t.key, tool_use_id=tid, is_error=is_err)
        if name == "invoke_subagent":
            if is_err:
                self._finish(tid, "error", ts)
                return
            conv_id, sub_path = _parse_subagent_generic(content, _agy_brain_dir(self.path))
            if conv_id and sub_path:
                self._conv_ids[tid] = conv_id
                self._conv_to_key[conv_id] = tid
                pnode = self.state["agents"].get(t.key)
                depth = (pnode["depth"] if pnode else 0) + 1
                if sub_path not in self._tails:
                    self._tails[sub_path] = _Tail(sub_path, tid)
                    self._emit(type="agent_started", ts=ts, agent=tid, agent_id=conv_id,
                               parent=t.key, depth=depth)
                    self._touch(tid)

    def _agy_system(self, o, ts):
        content = o.get("content")
        if not isinstance(content, str):
            return
        for m in re.finditer(r"\[Message\][^\n]*?\bsender=([^\s\]]+)", content):
            tid = self._conv_to_key.get(m.group(1))
            if tid:
                self._finish(tid, "done", ts)
