# Agent Team dashboard

An opt-in, local, read-only live view of an `/agent-team` run. It shows the agents and how they
link, their state (queued, running, done, error, stalled), the files they touch, errors, tokens and
an estimated cost, and keeps finished runs so you can replay or delete them. It is stdlib-only
Python 3.12 (no packages, no CDN, no network beyond `127.0.0.1`), it never writes to host
transcripts, and it adds no model tokens and no API calls.

**Claude Code and `agy`, Linux-first.** It relies on `setsid`, `/proc` and XDG paths. macOS and
Windows are not supported in v1. Other hosts print `dashboard unavailable: Claude Code and agy only`.

## Start

Type `/agent-team <goal> --dashboard` in Claude Code or `agy`. The standalone word `--dashboard` can be
anywhere in the text; without it nothing changes. Before the first role starts, the skill runs ONE
shell command (on `agy`, `run_command` with `BypassSandbox: true`, because `server.py` binds
`127.0.0.1:8765`, writes to `${XDG_STATE_HOME:-~/.local/state}/agent-team-dashboard`, and detaches)
that finds `dashboard/` next to the installed skill, starts the server detached, waits
at most about 2 seconds for `/health`, and prints exactly one line: the URL, or
`dashboard unavailable: <reason>`. The launch command passes `--open`, so on success the URL also
opens in the system browser (`xdg-open`, `open` or `gio`); if none exists or it fails, open the URL yourself.

```
http://127.0.0.1:8765/
```

* **Cost to a run:** one extra shell command and one extra output line. The skill never waits on,
  reads from or depends on the dashboard, and a failed start never fails the run.
* **Where `dashboard/` is found:** `install.sh` links only `~/.claude/skills/agent-team` (or
  `~/.gemini/config/skills/agent-team` for `agy`) to `<repo>/skills/agent-team` and does not copy or
  link `dashboard/`. The launch command resolves `realpath` of the installed skill and goes
  `../../dashboard`, which is `<repo>/dashboard`. If the skill is not installed that way (for example
  a project skill or a copied folder) the line is `dashboard unavailable: not found`.
* **Session:** Claude Code passes `--session "$CLAUDE_CODE_SESSION_ID"`; `agy` passes
  `--host agy --session "$ANTIGRAVITY_CONVERSATION_ID"`. If that is empty the server guesses the
  newest transcript for its working directory, and the page header says "session guessed". A second
  `/agent-team --dashboard` run reuses a running server of the same version and re-binds it to the
  new session; a server of another version is replaced.
* **By hand:** `python3 dashboard/server.py --session <id>` (add `--host agy` for `agy`) runs it in
  the foreground; `python3 dashboard/server.py --launch ...` detaches it and prints the one line.

## Stop

Click **Stop dashboard** in the web page header (and confirm) to shut down the dashboard server from
the browser; it calls `POST /stop` and only stops the dashboard process, leaving any running agents
unaffected.

From the terminal:

```
python3 dashboard/server.py --stop
```

It reads `server.pid`, checks that `/proc/<pid>/cmdline` contains `server.py`, sends SIGTERM and
removes the pidfile. It never signals a process it cannot identify. The server also exits by itself
after 30 minutes with no HTTP request and no live run, so it does not stay around between runs. It
also exits (and logs why) if one collection pass takes more than 5 seconds or its RSS passes 300 MB;
the run is unaffected, so launch it again.

## Port, options and environment

| What | Default | Override |
|---|---|---|
| Port (127.0.0.1 only) | `8765` | `--port N` or `AGENT_TEAM_DASHBOARD_PORT` |
| State directory | `${XDG_STATE_HOME:-~/.local/state}/agent-team-dashboard/` | `--state-dir D` or `AGENT_TEAM_DASHBOARD_STATE` |
| Transcript root (read only) | `~/.claude/projects` (Claude Code); `$ANTIGRAVITY_APP_DATA_DIR/brain` (default `~/.gemini/antigravity-cli/brain`, `agy`) | `--projects-dir D` or `AGENT_TEAM_DASHBOARD_PROJECTS` |
| Saved runs kept | 50 | `--max-runs N` |
| Saved size kept | 200 MB | `--max-mb N` |
| Saving | on | `--no-save` |

Other flags: `--host claude|agy`, `--session ID`, `--transcript PATH`, `--cwd D`, `--launch`, `--open` (with `--launch`: open the URL in the system browser), `--stop`. If the port is
held by another program the launch line says so. The skill's launch command passes no `--port`, so
to change the port set `AGENT_TEAM_DASHBOARD_PORT` in the environment the host runs in, or start
the server yourself first with `--launch --port N`.

## State directory and retention

```
agent-team-dashboard/
  runs/<YYYYMMDD-HHMMSS-xxxxxx>/events.jsonl   normalized, redacted events, appended as they happen
  runs/<id>/summary.json                       start/end, session id, cwd, agents, tokens, cost, errors, partial
  server.pid  server.json  server.log          pid, port/version/delete token, log (capped near 1 MB)
```

Directories are mode 0700 and files 0600. At most 50 runs or 200 MB are kept (both configurable);
the oldest runs are pruned when the server starts and after each run ends. A run attached midway is
saved with `partial: true`. The page lists past runs with Replay and Delete (with a confirm step);
only runs inside this state directory can be deleted, never the live run and never anything under
`~/.claude` or the `agy` brain directory.

## Privacy

The dashboard reads your host transcripts (Claude Code under `~/.claude/projects/` or `agy` under
`<ANTIGRAVITY_APP_DATA_DIR>/brain/<id>/.system_generated/logs/transcript.jsonl`), which contain
prompts, tool results and full commands, but persists and serves only a redacted subset:

* Saved and shown: agent names, types, short descriptions (cut to 300 characters) and models; tool
  names; file paths as relative paths or basenames; for `Bash` or `run_command` only the first word
  of the command and its length; token counts; timestamps; the session id and working directory in
  `summary.json`.
* Never saved or shown: prompts, assistant text, tool results, full commands.
* `--no-save` keeps runs off disk (the live view still works). To use it with the skill, start the
  server yourself first, for example `python3 dashboard/server.py --launch --no-save --session <id>`;
  later `--dashboard` runs reuse that server.
* The delete endpoint needs a random per-process token in the `X-Dash-Token` header. The token is
  embedded in the page and written to `server.json`, so any local process of yours can read it. That
  is acceptable on a single-user machine and is not a defence against other local users or malware.
* The server accepts only `Host: 127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding), sends a
  CSP with a per-load nonce, `frame-ancestors 'none'`, `nosniff` and `no-store`, and sets text with
  `textContent` only, because file names and descriptions come from agents and are untrusted.

## Cost estimate

Every dollar figure is an **estimate**. Prices come from `pricing.json` (source URL and fetch date
inside) and cover input, output, cache read and the 5 minute and 1 hour cache writes. `pricing.json`
lists Claude models only, so Gemini/`agy` models (and any other model not in the file) show tokens
and a `null` cost, never a guess. Batch discounts, fast mode and the
US-only inference multiplier are not modelled, and Claude Code's own figure can differ by a
percent or two (see Pricing below). Token totals are deduplicated by `message.id`.

## Tests

```
python3 -m unittest discover dashboard/tests
```

Offline and free: collector (dedupe, partial and malformed lines, stalled agents, run end), store
(round trip, crash safety, retention, traversal and symlink refusal, modes, redaction) and server
(`/health`, Host check, delete and bind rules, idle exit, watchdog, stop logic; HTTP tests use an ephemeral port). The flag parsing
for `--dashboard` is tested by `python3 tests/parse-spec.py --test`.
`python3 -I dashboard/tools/dedupe_check.py` compares the collector's token totals with an
independent unique-id sum over your own local transcripts (read only).

Layout:

```
dashboard/
  server.py               HTTP server, launch/stop, watchdog, idle exit
  collector.py            pure logic: transcript lines -> normalized events -> state -> snapshot
  store.py                save, list, replay, delete, prune (own folder only)
  pricing.json            per-model USD prices with source URL and fetch date
  static/index.html       the page (inline CSS and JS)
  tools/dedupe_check.py   read-only check of message-id dedupe against real transcripts
  tests/                  unittest for collector, store and server; tests/fixtures/basic/ is a
                          hand-made transcript with 2 subagents, no real prompts or paths
```

## Findings

All verified on this machine against Claude Code 2.1.341 transcripts under
`~/.claude/projects/` (352 sessions, 29,609 assistant lines), read-only. Items marked UNVERIFIED
could not be settled from local data.

### Dedupe by message id

The transcript writes one `assistant` line per content block and every line of one API message
repeats the same `message.usage`. Summing per line over-counts.

`python3 -I dashboard/tools/dedupe_check.py` over all 352 sessions:

| | per line (naive) | per `message.id` (unique) |
|---|---|---|
| assistant lines / ids | 29,609 | 14,363 |
| output tokens | 33,433,831 | 13,327,941 (naive is 2.51x) |
| cache read tokens | 3,236,273,885 | 1,544,612,267 |
| cache creation tokens | 149,015,106 | 66,797,664 |
| input tokens | 764,632 | 280,466 |

* Duplicates with different usage: 0. The same id in two different files: 0 (subagent files never
  repeat a main-file id), but a global set is still used.
* Largest single session (4.5 MB, 4 files): 230 assistant lines, 82 unique ids. Main file alone:
  190 lines, 68 ids (matches the council figure). Naive output 236,959 vs unique 63,863.
* Cross-check against the transcript's own `cost-state` line: for 133 of the 346 sessions that have
  one, the unique sums equal its token totals exactly. The others differ because `cost-state` is
  cumulative, includes advisor calls and other models, or the transcript was resumed.
* Advisor tokens are NOT in top-level `usage`. They are `usage.iterations[]` entries with
  `type: "advisor_message"` and their own `model`; `type: "message"` entries mirror the top level.
  The collector emits one extra `usage` event per advisor iteration.
* The collector replayed 351 real sessions (files under 30 MB, 5 polls each) and matched an
  independent unique-id sum on input, output, cache read and cache write in every one.
* Money: `cost-state` for one Haiku 5.5 session says `costUSD` 0.010929325, which equals
  28 x 0.10 + 7,285 x 0.50 + 159,365 x 0.01 + 45,523 x 0.125 (per MTok) exactly, so the fetched
  prices and the 5m/1h split are right. For Opus 5.5 in the same session our computed total is about
  0.3 to 1.6 percent below Claude Code's figure; the cause is unexplained (thinking tokens or
  retries are possible). Costs are estimates.

### Tool input fields that hold paths

| Tool | Field(s) | Notes |
|---|---|---|
| Read, Edit, Write | `file_path` | extra: `offset`, `limit`, `old_string`, `new_string`, `content` |
| Glob | `pattern`, optional `path` | `path` is a directory, `pattern` is not a path |
| Grep | `pattern`, optional `path`, `glob` | only `path` is a path |
| Bash | `command` | paths inside are best effort only; the dashboard keeps first word and length |
| Agent | `description`, `prompt`, `subagent_type`, `model`, `effort`, `run_in_background`, `name` | prompt is never stored |
| NotebookEdit, MultiEdit | UNVERIFIED (none seen); collector accepts `notebook_path` or `file_path` | |

Collector rule: `file_touched` only for Read (read), Edit/MultiEdit/NotebookEdit (edit), Write
(write). Path is relative to the line's `cwd` when inside it, else the basename. Glob/Grep and Bash
paths are ignored.

`tool_result` blocks: `is_error` is `true`, `false`, or absent (about 4,988 cases); absent means
success. Tool name for subagent launch is `Agent` (older repo fixtures use `Task`; both accepted).

### Session id

* `CLAUDE_CODE_SESSION_ID` is set in the Bash tool environment (seen in a subagent; it equals the
  parent session id, i.e. the main transcript file name). UNVERIFIED in the top-level session's Bash
  tool, but it is the same harness environment. `CLAUDE_CONFIG_DIR` is not set.
* Transcript path: `~/.claude/projects/<encoded-cwd>/<session>.jsonl`. Encoding: every
  non-alphanumeric character becomes `-` (`/home/ty/Documents/Agent Team` ->
  `-home-ty-Documents-Agent-Team`). Odd variants exist (trailing `-` plus hash), so find the file with
  the glob `~/.claude/projects/*/<session>.jsonl` rather than computing the directory.
* Subagent lines carry the PARENT's `sessionId`, so a session id binds main and subagent files.

### Compact and resume

* `/compact` appends to the same file and session: a `system` line `subtype: "compact_boundary"`
  (`parentUuid: null`, `logicalParentUuid`, `compactMetadata{trigger, preTokens, ...}`) then a `user`
  line with `isCompactSummary: true`. 21 such boundaries seen. No new file, no id change.
* Resume creates a NEW file named by the new session id whose first lines are COPIES of the old
  session's lines, still carrying the OLD `sessionId` (example: 597 old-id lines, then 17 own).
  The collector therefore ignores any line whose `sessionId` differs from the bound session and
  counts it as `foreign_lines` (465 assistant lines of that kind across the 352 sessions). Per the plan, a resumed
  session starts a new run.

### Agents: linking and finish signals

* `agent-<agentId>.meta.json.toolUseId` equals the parent's `Agent` tool_use id. The parent's
  tool_result `toolUseResult.agentId` gives the same link (statuses `async_launched`,
  `teammate_spawned`, `completed`; errors are plain strings). Node id used by the dashboard is the
  tool_use id (known the moment the agent is spawned); `agent_id` is filled in when the file shows up.
* Meta keys: always `agentType`, `description`, `spawnDepth`; mostly `toolUseId` (503 of 516),
  `finished` (500), `model` (alias like `sonnet` or a full id), `name`, `effort`, `teamName`;
  `parentAgentId` only at `spawnDepth` 2 (its `toolUseId` is in the parent subagent's file).
* Finish signals used: `meta.finished: true`; a `<task-notification>` (queue-operation `enqueue`
  line or a `user` line with `origin.kind == "task-notification"`) with `<tool-use-id>` and
  `<status>`; the tool_result of a `SubagentHandback`; a sync `Agent` result with status `completed`;
  an `is_error` Agent result (agent type not found) marks the agent `error`.
* Line types seen and ignored on purpose: attachment, system (many subtypes), api-request*,
  last-prompt, mode, permission-mode, cost-state, file-history-*, queue-operation (except enqueue
  notifications) and about 20 others. Anything else counts as `unknown_lines` and is skipped.

### parse-spec.py, spec-cases.tsv and flags (needed for `--dashboard`)

* `tests/parse-spec.py` is the answer-key parser for the `## Input` section of
  `skills/agent-team/SKILL.md`. Its own CLI flags are only `--host claude|nohost`, `--test`,
  `--cases FILE`. It knows nothing about `--dashboard`: the only markers are the literal substrings
  ` model:` and ` roles:` (split at the last occurrence) plus plain-word model/effort phrases;
  everything else becomes goal text, so today `--dashboard` would end up inside the goal.
* `tests/spec-cases.tsv` has 4 tab-separated columns: name, host, args text, expected JSON
  (keys `stop`, `goal`, `roles`, `model`, `extra`; only listed keys are compared). Lines starting
  with `#` and blank lines are ignored.
* So Task 7 must add a `--dashboard` rule to SKILL.md Input and to `parse-spec.py` (strip a
  standalone `--dashboard` token before the roles/model split and report it), plus new TSV cases.

### install.sh placement

`bash install.sh --host claude|agy [--uninstall] [--dry-run]` makes ONE symlink:
`~/.claude/skills/agent-team` -> `<repo>/skills/agent-team` (agy: `~/.gemini/config/skills/agent-team`).
`dashboard/` is not linked or copied. From the skill, `realpath ~/.claude/skills/agent-team` followed
by `../..` gives `<repo>`, so `<repo>/dashboard` is reachable without changing install.sh. The
script refuses when the target exists and is not the matching symlink.

### Pricing

See `pricing.json`: source `https://platform.claude.com/docs/en/about-claude/pricing` (the old
docs.anthropic.com URL 301-redirects there), fetched 2026-12-10, 21 model ids. Only four ids are
printed on the models page (`claude-fable-5-2`, `claude-opus-5-5`, `claude-sonnet-5-5`,
`claude-haiku-5-5`); the rest are marked `id_source` `derived_from_model_page_slug` or
`derived_from_name`. Models not in the file give a `null` cost, never a guess. Not modelled: batch
discount, fast mode, the 1.1x US-only inference multiplier.

## Collector contract

```python
c = collector.Collector(session_path, session_id=None, pricing=None, stall_seconds=120.0,
                        idle_seconds=300.0, clock=time.monotonic, max_line_bytes=16*1024*1024)
events = c.poll()      # new normalized events, already folded into c.state
snap = c.snapshot()    # JSON-serialisable dict for /state
collector.fold(state, event, pricing=None)       # the only way state changes
collector.state_from_events(events, session_id=None, pricing=None)
collector.to_state(state, stalled=(), run_ended=False)
collector.new_state(session_id=None); collector.load_pricing(path=None)
collector.compute_cost(pricing, model, tokens)   # USD for ONE request, or None
```

Events (one JSON object per line in `events.jsonl`; all have `type`, `ts` (transcript timestamp or
null) and `agent` (node key, `"main"` for the main session)):

* `agent_spawned` `parent depth tool_use_id name agent_type description model`
* `agent_started` `agent_id parent depth name agent_type description model` (a subagent file was bound)
* `tool_started` `tool_use_id tool label [cmd_len]`
* `tool_finished` `tool_use_id is_error`
* `file_touched` `path op` (`read|edit|write`)
* `usage` `msg_id model advisor input output cache_read cache_write_5m cache_write_1h`
* `agent_finished` `status` (`done|error`)

Snapshot (`Collector.snapshot()`, served at `/state`; real output for `tests/fixtures/basic`,
trimmed to one agent, one graph edge and one file):

```json
{"schema": 1, "session_id": "sess-basic",
 "run": {"status": "running", "started": "2026-01-01T10:00:02Z", "last_event": "2026-01-01T10:01:00Z", "ended": null},
 "agents": [{"id": "tu_agent1", "agent_id": "a1", "parent": "main", "depth": 1, "name": "rev",
   "agent_type": "reviewer", "description": "Review code", "model": "claude-sonnet-5-5",
   "status": "done", "current_action": null, "spawned_at": "2026-01-01T10:00:07Z",
   "started_at": "2026-01-01T10:00:12Z", "finished_at": "2026-01-01T10:01:00Z",
   "last_ts": "2026-01-01T10:01:00Z", "elapsed_s": 48.0, "messages": 2,
   "tools": {"started": 2, "errors": 0, "open": 0},
   "tokens": {"input": 1070, "output": 135, "cache_read": 100, "cache_write_5m": 0, "cache_write_1h": 0, "total": 1305},
   "cost_usd": 0.0065, "files": 1}],
 "graph": {"nodes": [{"id": "main", "label": "main", "status": "running", "depth": 0}],
           "edges": [{"from": "main", "to": "tu_agent1"}]},
 "files": [{"path": "b.py", "reads": 0, "edits": 1, "writes": 0, "agents": ["tu_agent1"]}],
 "totals": {"tokens": {"input": 1205, "output": 202, "cache_read": 3600, "cache_write_5m": 300, "cache_write_1h": 200, "total": 5507},
            "cost_usd": 0.0121215, "cost_partial": false, "unpriced_models": [], "tools": {"started": 6, "errors": 1}},
 "counters": {"lines": 20, "unknown_lines": 1, "malformed_lines": 1, "oversize_lines": 0, "foreign_lines": 1,
              "resets": 0, "files": 3, "unknown_types": {"brand-new-thing": 1}}}
```

Types: `status` is `queued|running|done|error|stalled` (`run.status`: `empty|running|ended`);
`agents[0]` is always `main` when the run is not empty; `parent` is null only for `main`;
`cost_usd` is null when nothing priced (per agent and in `totals`), `cost_partial` is true when some
usage had an unknown model (those models are in `unpriced_models`); timestamps are the transcript's
ISO strings or null; `elapsed_s` is a float or null; `current_action` is a short label or null.

Things the store and server must know:

* `agent_started` is an event type added beyond the plan's list (binds a subagent file to its node).
* `fold` takes an optional `pricing`; cost is computed at fold time and events carry no cost.
* `Collector.state` is internal and holds sets, so it is NOT JSON-safe: persist events, serve `snapshot()`.
* `stalled` and `ended` depend on a monotonic clock and exist only in live snapshots; a replay
  shows queued/running/done/error only. `counters` are not rebuilt by a replay either.
* `poll()` and `snapshot()` share a lock; do not mutate `Collector.state` from outside.
