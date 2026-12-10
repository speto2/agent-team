# Plan: agent-team live dashboard (rev 2, after council review)

**Source**: user request (no PRD) + council review (Skeptic, Pragmatist, Critic)
**Complexity**: Medium-Large (about 700-900 lines Python, 400-500 lines HTML/JS, plus tests)
**Status**: plan only. No code written. A fresh agent will build it from this file.

## Summary

An opt-in, stdlib-only local web app. When the user runs `/agent-team --dashboard`, one background
command starts a small Python server on a fixed localhost port. The server reads (never writes)
Claude Code transcripts, derives the agents, their links, file touches, state, errors and token
cost, and pushes the state to a single HTML page once per second. Finished runs are saved by the
dashboard in its own store, can be replayed, and can be deleted from the page. It adds no model
tokens and no API calls and must not change what the agents do.

## Decisions (confirmed by the user)

1. Launch: the SKILL.md run step runs ONE Bash command that starts the server in the background.
2. Opt-in only: flag `--dashboard`. Default runs are unchanged.
3. Claude Code host only. Other hosts are out of scope (another agent will add them later).
   Linux-first: `setsid`, `/proc` and XDG paths are assumed. macOS/Windows are not supported in v1;
   state this in `dashboard/README.md`.
4. Replay past runs. The page has a section to delete saved runs.
5. No auto-open of a browser. The server listens on a fixed port on `127.0.0.1`. The user opens
   the URL. Default port: `8765`, override with `--port` or `AGENT_TEAM_DASHBOARD_PORT`.
6. All new code and tests live in a new top-level folder `dashboard/`.
7. Keep the visual graph (agents and the files they touch) and the estimated USD cost. Both stay
   in the build, but come after the basic live view works (see Milestones).

## Council changes applied in this revision

- Dedupe by `message.id` is mandatory, across main and subagent files.
- Explicit session binding; "newest transcript" is no longer a silent fallback.
- Fully specified detached launch, stop command, pidfile, version check.
- Better run-end detection and a `stalled` agent state.
- Stricter delete endpoint, page hardening, redacted saves, retention caps.
- Simpler transport (full-state push every second instead of SSE diffs).
- Milestone order: collector -> crude live page -> store/replay/delete -> graph, cost, polish.
- Replay of a real transcript replaces a token-spending test run; live run only once, at the end.

## Facts verified from this machine (Claude Code 2.1.333)

- Main transcript: `~/.claude/projects/<encoded-cwd>/<session-id>.jsonl`. For this repo the
  encoded dir is `-home-ty-Documents-Agent-Team`.
- Subagents write their own files: `~/.claude/projects/<encoded-cwd>/<session-id>/subagents/agent-<agentId>.jsonl`
  plus `agent-<agentId>.meta.json`. Lines in the subagent file have `isSidechain: true` and `agentId`.
- `meta.json` keys seen: `agentType`, `isBuiltIn`, `description`, `toolUseId` (id of the parent's
  `Agent` tool_use block, use it to draw parent -> child edges), `spawnDepth`, `model`,
  `pickedEffortModel`, `finished` (bool, may appear only at the end, and may never appear for
  killed or aborted agents), `requestShape`.
- Assistant lines carry `message.model`, `message.id` and `message.usage` with: `input_tokens`,
  `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, and
  `cache_creation.ephemeral_1h_input_tokens` / `ephemeral_5m_input_tokens`.
- **Duplicate lines exist (reported by the council Critic, builder must re-confirm in Task 1):** in
  the largest local transcript, 190 assistant lines carried only 68 unique `message.id` values.
  Counting every line would inflate tokens and cost. The same id may also appear in the main and
  subagent files.
- `cache_creation_input_tokens` is the sum of the 5m and 1h sub-fields. Never add both.
- tool_use blocks sit in `message.content[]` with `name` and `input` (for example `Bash` has
  `command`). `tool_result` blocks have `is_error`.
- Many other line types exist (`attachment`, `api-request`, `system`, ...). The parser MUST ignore
  unknown types and malformed lines.
- A real transcript can be about 4.5 MB for one session. Claude Code deletes old transcripts
  (`cleanupPeriodDays`), so saved events are what makes replay durable.
- Repo is Markdown + Python 3.12 stdlib + Bash. No package manifest. `docs/` and `PLAN.md` are
  gitignored local planning. `.claude/plans/` is NOT gitignored.

## Facts NOT yet verified (builder must settle in Task 1)

- Dedupe behaviour above (confirm counts; define the dedupe key: `message.id`, falling back to
  `requestId` or `uuid`).
- Which fields of Read/Edit/Write/Glob/Grep/Bash tool inputs hold file paths (expected
  `file_path`, `path`, `pattern`). Bash paths are best-effort only.
- Whether the skill can learn its own session id (env var, transcript path, or other). If not,
  see "Session binding" below.
- Current per-model prices (see Task 2).
- How `tests/parse-spec.py` and `tests/spec-cases.tsv` handle flags, since `--dashboard` must be
  added. Read both files before editing.
- How `install.sh` places files, so `dashboard/` is found after install (copy, symlink, or repo).
- Whether `/compact` or a resumed session writes a new transcript file or a summary line.

## Definitions

- **Run** = one `/agent-team --dashboard` invocation, bound to one session id. A resumed or
  compacted session starts a new run. The run starts at the first `Agent` tool_use after the
  server is bound, and ends per "Run end" below.
- **Session binding**: the skill passes `--session <id>` when it can learn it. If it cannot, the
  server binds to the newest top-level transcript for the launch cwd, AND the page header shows
  the bound session id and transcript path, with a warning "session guessed" so a mismatch is
  visible. Never bind silently. Support a run picker if several top-level transcripts changed in
  the last few minutes (cheap: a dropdown of candidates).
- **Agent states**: `queued` (tool_use seen, no subagent file yet), `running`, `done`, `error`,
  `stalled` (file untouched for N seconds, default 120, no finish marker, not done). A `running`
  agent may have a failed-tool counter above zero.

## Architecture

```
dashboard/
  README.md                  what it is, how to start/stop, port, state dir, platform scope, privacy note
  server.py                  entry point: http.server (ThreadingHTTPServer), CLI args, lifecycle, --stop
  collector.py               tail transcripts, dedupe, fold events into state (pure logic, no network)
  store.py                   save, list, load, delete, prune past runs (own folder only)
  pricing.json               per-model USD per million tokens + source URL + date
  static/index.html          single page, inline CSS/JS/SVG, no CDN, no libraries
  tests/
    test_collector.py        unittest
    test_store.py            unittest
    test_server.py           unittest (ephemeral port): /health, Host 403, delete rules only
    fixtures/                small hand-made JSONL + meta.json sets (pass/error/nested/odd lines)
```

### Collector (read-only)
- Discover files: main transcript + `<session>/subagents/*.jsonl` + `*.meta.json`. Re-scan the
  subagents dir each poll.
- Poll every 1 s while active, back off to 2 s when idle. Read bytes from a saved offset, split on
  `\n`, then decode with `errors="replace"` (a multibyte character may straddle a read). Keep the
  partial last line in a buffer; cap one line at about 16 MB and drop it if larger. Open files
  read-only; never touch, lock or modify transcripts.
- Track `(inode, size)` per file. If the inode changes or the size shrinks, reset the offset and
  that file's dedupe state.
- Dedupe usage by `message.id` (global set across files, see Facts). Memory for the set is small.
- Normalize to events: `agent_spawned`, `tool_started`, `tool_finished(is_error)`,
  `file_touched(path, op)`, `usage(model, tokens...)`, `agent_finished`.
- Use transcript `timestamp` fields (UTC ISO) for durations and ordering. Use `time.monotonic()`
  for idle/stall logic. Never use local wall time on the server.
- Current action: latest unfinished tool_use as a short label (`Bash`, `Read: a.py`). For Bash
  show only the first word of the command plus its length, never the full command. Never show
  tool_result bodies.
- Graph data: nodes = main agent, subagents, files. Edges = parent -> child (via `toolUseId`),
  agent -> file (read/write/edit).
- Totals: tokens per agent and overall (input, output, cache read, cache write 5m/1h) and
  estimated USD from `pricing.json`. Unknown model -> show tokens, cost "unknown", never guess.
- **Run end:** the main transcript's last assistant turn has no unanswered `tool_use`, every
  subagent is `finished` or `stalled`, and the main transcript has been idle for 5 minutes
  (monotonic). Never end a run while any `tool_use` is unanswered. Also end on SIGTERM / `--stop`.
- Watchdog: if one collection pass takes more than 5 s, or RSS exceeds a limit (default 300 MB),
  log it and exit (the run is unaffected; the user relaunches).
- Memory: keep the folded state in memory (small); the event log lives on disk (store). Do not cap
  by dropping old events.

### Store (saves and replay)
- Location: `${XDG_STATE_HOME:-~/.local/state}/agent-team-dashboard/` with `runs/<run-id>/`,
  `server.pid`, `server.log`. Directories mode 0700, files mode 0600.
- Per run: `events.jsonl` (normalized and REDACTED events appended incrementally, so a crash does
  not lose the run) and `summary.json` (start/end UTC, session id, cwd, agent count, tokens,
  cost, errors, partial: bool).
- **Redaction (saves and page):** store tool name, basename or relative path, and for Bash only
  first word + command length. Never store prompts, tool_result bodies or full commands.
- Flag `--no-save` disables saving.
- Retention: keep at most 50 runs or 200 MB (configurable), prune oldest on server start and after
  each run ends. Cap `server.log` at about 1 MB (truncate or rotate on start).
- `run-id` = `YYYYMMDD-HHMMSS-<6 hex>`. Validate with a strict regex before any filesystem use.
- Replay = feed saved events through the same state-folding code as live mode (one code path).
- Delete = remove only that run's folder inside the runs dir, after `os.path.realpath`
  containment check; refuse symlinks. Never delete anything under `~/.claude`. Refuse to delete
  the live run (409). Missing id -> 404.
- A run attached mid-way is saved with `partial: true`.

### Server
- `ThreadingHTTPServer` with daemon threads, bound to `127.0.0.1` only. Fixed default port 8765.
- `GET /health` returns JSON `{"app": "agent-team-dashboard", "version": "<x>", "pid": n}`.
  If the port is taken and `/health` answers with that app string: if the version matches, print
  the URL and exit 0 (reuse; a new run replaces the live view); if the version differs, stop the
  old server (via pidfile, see Stop) and start the new one. If the port is held by another program,
  exit non-zero with a clear message.
- Routes: `GET /` page; `GET /health`; `GET /state` (JSON, full live state; the page polls it every
  1 s, no SSE, no diffing); `GET /runs`; `GET /runs/<id>` (snapshot for replay);
  `DELETE /runs/<id>`.
- **Security:**
  - Reject requests whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding).
  - `DELETE` requires a per-process random token sent in a custom header `X-Dash-Token`
    (a non-simple header, so cross-origin requests fail preflight). The token is embedded in the
    served page. Note in the README: any local process can read it, which is acceptable on a
    single-user machine.
  - Strict run-id regex, realpath containment, no directory listing.
  - Response headers: `Content-Security-Policy: default-src 'self'` (inline script allowed only via
    a per-load nonce), `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`,
    `Cache-Control: no-store`.
- **Stop:** `server.py --stop` reads `server.pid`, verifies `/proc/<pid>/cmdline` contains
  `server.py` before sending SIGTERM, then removes the pidfile. Never kill a PID without that check.
- Idle auto-exit: exit after 30 minutes with no HTTP request and no live run (so it dies between
  runs; document this).
- Logging goes to `server.log` in the state dir, never to the agent run's terminal.
- Resource use: run under `nice` (and `ionice -c3` if present); one collector thread.

### Launch command (written into SKILL.md exactly; the builder finalises paths in Task 7)
```
setsid nohup nice python3 "<dashboard>/server.py" --session "<id>" >"<state>/server.log" 2>&1 </dev/null &
```
- All three fds are redirected, otherwise the Bash tool waits for them and the run hangs.
- After starting, wait at most about 2 s for `GET /health`, then print exactly one line: the URL, or
  `dashboard unavailable: <reason>`. Never fail the run if python3 is missing, the port is taken,
  or `dashboard/` is not found next to the installed skill; continue the run without it.
- Cost to the run: one extra Bash call and one line of output. State this in the README.
- The skill must not wait on, read from, or depend on the dashboard.

### Page (`static/index.html`)
- Escape everything: set text with `textContent`, never `innerHTML`. File paths and descriptions
  come from agents and are untrusted (stored XSS against the delete button).
- Header: bound session id and path (with "session guessed" warning if applicable), total tokens,
  estimated cost labelled "estimate", agent counts by state, run timer, connection status
  (live / replay), count of unknown transcript lines skipped by the parser (visible banner if
  non-zero, so a format change is noticed).
- Graph (inline SVG, layered layout computed in JS; no library): agent nodes with state colour AND
  a text/icon badge (do not rely on colour alone); file nodes smaller, linked by read/edit/write
  style; error nodes outlined, pulsing at most once. Cap file nodes at about 300; beyond that,
  group files by directory into one node each. Click a node: side panel with description, model,
  state, current action, per-agent tokens and cost, files touched (full per-agent list), last
  error (truncated).
- Past runs panel: list with time, agent count, cost, errors, partial flag; "Replay" and "Delete"
  (with a confirm step) buttons; deleting the run currently viewed returns to live view.
- Offline, no external requests, keyboard accessible, readable in light and dark.

## Milestones (build in this order; each must pass its tests before the next)

1. **M1 Live list:** Task 1, 2, 3, then a crude page: agents table with state, current action,
   tokens, error count, session header. This is the minimum acceptable first page.
2. **M2 Saves:** store, replay, delete, retention, security headers, stop, launch wiring.
3. **M3 Graph and cost:** SVG graph with file nodes (capped/grouped), side panel, USD estimate,
   unknown-lines banner, polish.

## Files to change

| File | Action | Why |
|---|---|---|
| `dashboard/**` (see Architecture) | CREATE | all new code, fixtures and tests live here |
| `skills/agent-team/SKILL.md` | UPDATE | document `--dashboard`; add the launch command to the Run step; Claude-Code-only note |
| `skills/agent-team/references/host-mapping.md` | UPDATE | note dashboard is Claude Code only |
| `tests/parse-spec.py`, `tests/spec-cases.tsv` | UPDATE | accept and test the `--dashboard` flag (read first) |
| `install.sh` | UPDATE | install `dashboard/` and make the launch path resolve after install (read first) |
| `README.md` | UPDATE | project tree, usage, testing; keep `tests/check-agent-team.sh` C11 passing |
| `tests/check-agent-team.sh` | UPDATE only if needed | static checks must still pass with the SKILL.md change |
| `.gitignore` | no change expected | saves live outside the repo |

## Tasks (in order)

### Task 1: Verify unknowns and capture fixtures
- Action: settle every item under "Facts NOT yet verified". Build small fixtures from a real run
  with prompts and paths scrubbed. Record findings in `dashboard/README.md`.
- Validate: a script over a real transcript prints deduped token totals. They must equal the sum of
  unique-message usage and be lower than the naive per-line sum (proves dedupe matters).

### Task 2: Pricing table
- Action: `dashboard/pricing.json` with USD per million tokens for input, output, cache read,
  cache write 5m, cache write 1h, per model id. Source: Anthropic's current pricing docs; record
  source URL and fetch date, and mark every figure an estimate in the UI. If the docs cannot be
  fetched, ask the user for prices; do NOT use remembered prices.
- Validate: unit test for cost math on a known token set; unknown model -> `null` cost; the 5m/1h
  split is not double-counted.

### Task 3: Collector with tests (TDD)
- Mirror: `tests/test_check_run.py` (unittest, `test_*` methods, pass/fail fixture files).
- Tests: partial last line; split multibyte character; malformed line; unknown type; duplicate
  message id (same file and across files); subagent file appears late; failed tool_result; agent
  with no subagent file yet; killed agent never finishes -> `stalled`; inode change / shrink resets
  offset; oversize line dropped; file-touch extraction; nested spawn (`spawnDepth` 2); empty
  run; run-end rule never fires with an unanswered tool_use.
- Validate: `python3 -m unittest discover dashboard/tests`.
- Regression test: replay a real transcript and compare its token total with the output of the
  `session-report` skill (or an independent unique-id sum) to catch double counting.

### Task 4: Store with tests
- Tests: save then load round trip; incremental append survives a simulated crash; list ordering;
  delete removes only the target; invalid and traversal ids (`../x`, empty, long, absolute),
  symlink refusal; live-run delete -> 409; missing -> 404; prune by count and size; 0600/0700 modes;
  redaction (no full commands, no results in saved events); `--no-save`.

### Task 5: Server with tests
- Tests on an ephemeral port (keep these few): `/health` shape and version; `/state` returns folded
  state from a replayed fixture; bad `Host` -> 403; `DELETE` without `X-Dash-Token` -> 403; valid
  delete works; port-in-use reuse path; version mismatch triggers replace logic (unit-level);
  `--stop` refuses a PID whose cmdline does not match.

### Task 6: Page
- Build per spec above, in milestone order (M1 table first, M3 graph last). Validate by serving a
  fixture and viewing it in Orca's embedded browser: states and errors visible, replay and delete
  work, no network requests besides localhost, injected `<script>` in a file name renders as text.

### Task 7: Launch wiring and docs
- Action: add `--dashboard` to the parser spec and SKILL.md with the exact launch command. It must
  detach fully, print one line, and never block or fail the run. Update README tree, `install.sh`,
  and `dashboard/README.md` (start, stop, ports, state dir, retention, privacy note: what is
  persisted, Linux-first scope, one extra Bash call per run).
- Validate: `bash tests/check-agent-team.sh skills/agent-team`, `python3 tests/parse-spec.py --test`,
  `python3 tests/test_check_run.py`, `python3 -m unittest discover dashboard/tests`.

### Task 8: End-to-end and overhead check
- Step 1 (free): replay an existing real transcript through the collector and server; confirm the
  page, totals and graph; measure CPU and RSS (expect under about 2% CPU, tens of MB).
- Step 2 (spends model tokens, ask the user first): one real `/agent-team --dashboard` run. Confirm
  all spawned agents appear, states change live, tokens/cost match a manual sum, an induced tool
  error shows, the launch does not hang the Bash tool, and the run's outcome matches a run
  without the flag.

## Validation (all must pass)

```bash
bash tests/check-agent-team.sh skills/agent-team
python3 tests/parse-spec.py --test
python3 tests/test_check_run.py
python3 -m unittest discover dashboard/tests
```

## Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| Transcript format is internal and may change | High | tolerant parser, skip unknown lines, "unknown lines" banner, fixtures from the real format, version noted in README |
| Wrong session shown (two sessions in one cwd, common in Orca) | High | explicit `--session`, visible bound id, "guessed" warning, run picker |
| Double-counted tokens | High (seen) | mandatory dedupe by `message.id` across files, regression test against an independent sum |
| Launch hangs the Bash tool (inherited fds) | Medium | `setsid nohup ... >log 2>&1 </dev/null &`, bounded 2 s health wait |
| Wrong `done`/`error`/run-end state | Medium | `stalled` state, run-end needs no unanswered tool_use plus 5 min idle |
| Cost estimate wrong (prices change, unknown model, cache tiers) | Medium | pricing.json with source and date, labelled "estimate", unknown model shows tokens only |
| Delete endpoint abused by a web page (CSRF / DNS rebinding) | Medium | Host check, `X-Dash-Token` custom header, id regex, realpath containment, CSP, frame-ancestors |
| Secrets leak into saves or page | Medium | redact: no full commands, no results, basenames/relative paths, 0600/0700, `--no-save`, privacy note |
| Stored XSS via file names or descriptions | Medium | `textContent` only, CSP with nonce |
| Dashboard slows or breaks the run | Low-Med | separate detached process, read-only, nice/ionice, watchdog exit on slow pass or high RSS |
| Stale server on old code | Medium | version in `/health`, launcher replaces mismatched server |
| Disk growth from saves and log | Low | 50 runs / 200 MB prune, log cap |
| Port 8765 used by another program | Low | health-string check, `--port` override |
| `dashboard/` missing after install | Medium | lookup defined in Task 7, fail soft with one line |

## Acceptance

- [ ] `/agent-team --dashboard` prints one line (URL or "dashboard unavailable"); without the flag nothing changes.
- [ ] Page shows agent graph with file links, current action, state (incl. stalled), errors, total tokens and estimated cost, live.
- [ ] Bound session id is visible; a guessed binding is flagged.
- [ ] Past runs are saved, replayable, and deletable from the page; only dashboard saves are deletable; `--stop` works.
- [ ] Token totals match an independent unique-message sum (no double counting).
- [ ] No network access beyond localhost; no third-party dependencies; no `innerHTML` with agent text.
- [ ] All validation commands pass; README tree and C11 check IDs still agree.
- [ ] Measured overhead is small and agent-team results are unchanged.
