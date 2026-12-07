#!/usr/bin/env python3
"""check-run.py - validate one /agent-team run transcript (no network, stdlib only).

Usage:
  check-run.py FILE [--all] [--json] [--expect-stop | --expect-run]
               [--expect-line TEXT]... [--expect-model "MODEL[ EFFORT]"]
               [--expect-roles "a,b,c"]

FILE is a Claude Code session JSONL (~/.claude/projects/<proj>/*.jsonl) or the
output of `claude -p --output-format stream-json --verbose` (auto-detected; both
use the same message shape). Only main-thread entries count: entries with
isSidechain true or a non-null parent_tool_use_id are skipped. Read in one pass.

Run selection: a run starts at a user message holding
<command-name>/agent-team</command-name> or text starting "/agent-team". The LAST
run is checked; --all checks every run. No marker at all (typical for -p output)
means the whole file is one run.

Checks (PASS/FAIL/SKIP per run):
  R1  run kind: usage-stop (usage block, no Agent call) or plan run; FAIL if the
      usage block was printed but Agent calls happened; --expect-stop/--expect-run
  R2  each --expect-line text appears in the assistant text (SKIP if none given)
  R3  line "Team plan" before the first Agent call
  R4  line "Goal: ..." before the first Agent call
  R5  header "| Role | Agent | Model | Task | Output |" before the first Agent call
  R6  Agent calls match table rows (one per row; a retry only after an is_error
      result for that row's earlier call)
  R7  Model cell matches the call's model/effort (agent/environment default: none
      set; "(ignored: host cannot set it)": skipped)
  R8  Agent cell matches subagent_type (custom name exact; default =
      general-purpose or Explore; "none (fallback)" = no calls)
  R9  final report has **Result**, **Roles**, **Conflicts resolved**,
      **Verification**, **Unverified, failed or left** in that order, no # headings
  R10 --expect-model: every Agent call has that model (and effort if given)
  R11 --expect-roles: table roles equal this comma-separated list, in order

Exit: 0 all pass (or skip), 1 any FAIL, 2 usage error / unreadable file.

--json prints {"file","format","pass","runs":[{"index","kind","agent_calls",
"rows":[{"role","agent","model","calls"}],"checks":[{"id","status","msg"}],
"pass"}]}. status is PASS, FAIL or SKIP.
"""
import argparse
import json
import re
import sys

HEADER = ["Role", "Agent", "Model", "Task", "Output"]
LABELS = ["Result", "Roles", "Conflicts resolved", "Verification",
          "Unverified, failed or left"]
USAGE = "Usage: /agent-team"
IGNORED = "(ignored: host cannot set it)"
AGENT_TOOLS = ("Agent", "Task")
MARKER = "<command-name>/agent-team</command-name>"


# ---------------------------------------------------------------- reading
def _is_start(msg_content):
    """True if a user message content opens an /agent-team run."""
    texts = []
    if isinstance(msg_content, str):
        texts.append(msg_content)
    elif isinstance(msg_content, list):
        texts += [b.get("text", "") for b in msg_content
                  if isinstance(b, dict) and b.get("type") == "text"]
    return any(MARKER in t or t.lstrip().startswith("/agent-team") for t in texts)


def read_runs(path, want_all):
    """One pass. Returns (format, [events per run]). Event tuples:
    ("start",), ("text", s), ("use", id, input), ("result", id, is_error),
    ("other",)  - a user text that is not a tool_result."""
    fmt = "session"
    runs, cur, seen_start = [], [], False
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("type")
            if t == "result" or (t == "system" and d.get("subtype") == "init"):
                fmt = "stream-json"
            if t not in ("user", "assistant"):
                continue
            if d.get("isSidechain") or d.get("parent_tool_use_id"):
                continue
            msg = d.get("message") or {}
            content = msg.get("content")
            if t == "user" and _is_start(content):
                if cur and seen_start:
                    runs.append(cur)
                    if not want_all:
                        runs = []
                cur, seen_start = [("start",)], True
                continue
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if t == "assistant" and bt == "text":
                    cur.append(("text", b.get("text") or ""))
                elif t == "assistant" and bt == "tool_use":
                    cur.append(("use", b.get("id"), b.get("name"),
                                b.get("input") or {}))
                elif t == "user" and bt == "tool_result":
                    cur.append(("result", b.get("tool_use_id"),
                                bool(b.get("is_error"))))
                elif t == "user":
                    cur.append(("other",))
    if cur:
        runs.append(cur)
    if not want_all:
        runs = runs[-1:]
    return fmt, runs


# ---------------------------------------------------------------- parsing
def strip_deco(line):
    return line.strip().strip("#*` ").strip()


def split_row(line):
    return [c.strip().strip("`").strip() for c in line.strip().strip("|").split("|")]


def parse_table(text_lines):
    """-> (header_found, rows[list of 3+ cells], malformed_count)."""
    for i, ln in enumerate(text_lines):
        if ln.lstrip().startswith("|") and split_row(ln)[:5] == HEADER:
            rows, bad = [], 0
            for r in text_lines[i + 1:]:
                if not r.lstrip().startswith("|"):
                    break
                cells = split_row(r)
                if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    continue
                if len(cells) < 5:
                    bad += 1
                else:
                    rows.append(cells)
            return True, rows, bad
    return False, [], 0


def word_in(role, text):
    return re.search(r"(?<![\w-])" + re.escape(role) + r"(?![\w-])", text,
                     re.I) is not None


def score(role, inp):
    desc, prompt = inp.get("description") or "", inp.get("prompt") or ""
    if re.match(r"\s*Role:\s*" + re.escape(role) + r"(?![\w-])", prompt, re.I):
        return 3
    if word_in(role, desc):
        return 2
    if word_in(role, prompt):
        return 1
    return 0


def final_text(events):
    """Last contiguous run of assistant text (ends at the last text event)."""
    out, seen = [], False
    for e in reversed(events):
        if e[0] == "text":
            out.append(e[1])
            seen = True
        elif seen:
            break
    return "\n".join(reversed(out))


# ---------------------------------------------------------------- checks
def check_run(events, idx, args):
    checks = []

    def add(cid, status, msg):
        checks.append({"id": cid, "status": status, "msg": msg})

    uses = [e for e in events if e[0] == "use" and e[2] in AGENT_TOOLS]
    first_use = next((i for i, e in enumerate(events)
                      if e[0] == "use" and e[2] in AGENT_TOOLS), len(events))
    all_text = "\n".join(e[1] for e in events if e[0] == "text")
    pre_lines = "\n".join(e[1] for e in events[:first_use]
                          if e[0] == "text").splitlines()
    kind = "stop" if USAGE in all_text and not uses else "plan"
    out = {"index": idx, "kind": kind, "agent_calls": len(uses), "rows": []}

    # R1
    if USAGE in all_text and uses:
        add("R1", "FAIL", f"usage block printed but {len(uses)} Agent call(s) started")
    elif args.expect_stop and kind != "stop":
        add("R1", "FAIL", "expected a usage stop, run proceeded")
    elif args.expect_run and kind == "stop":
        add("R1", "FAIL", "expected a plan run, got a usage stop")
    elif kind == "stop":
        add("R1", "PASS", "usage stop, no Agent calls")
    else:
        add("R1", "PASS", f"plan run, {len(uses)} Agent call(s)")

    # R2
    if not args.expect_line:
        add("R2", "SKIP", "no --expect-line")
    else:
        lines = all_text.splitlines()
        miss = [x for x in args.expect_line if not any(x in ln for ln in lines)]
        add("R2", "FAIL" if miss else "PASS",
            f"missing: {miss}" if miss else f"{len(args.expect_line)} line(s) found")

    def skip_rest(why):
        for cid in ("R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11"):
            if not any(c["id"] == cid for c in checks):
                add(cid, "SKIP", why)

    if kind == "stop":
        skip_rest("usage stop")
        return finish(out, checks)

    # R3-R5
    stripped = [strip_deco(x) for x in pre_lines]
    add("R3", "PASS" if "Team plan" in stripped else "FAIL",
        "Team plan line before first Agent call" if "Team plan" in stripped
        else "no 'Team plan' line before first Agent call")
    goal = next((x for x in pre_lines if re.match(r"\W*Goal: \S", x.strip())), None)
    add("R4", "PASS" if goal else "FAIL",
        "Goal line before first Agent call" if goal
        else "no 'Goal: <goal>' line before first Agent call")
    found, rows, bad = parse_table(pre_lines)
    add("R5", "PASS" if found else "FAIL",
        "table header before first Agent call" if found
        else "no '| Role | Agent | Model | Task | Output |' header before first Agent call")

    # R6: assign each call to its best-scoring row
    roles = [r[0] for r in rows]
    results = {}
    for e in events:
        if e[0] == "result":
            results[e[1]] = e[2]
    fallback = bool(rows) and all(r[1].lower().startswith("none") for r in rows)
    if not found or not rows:
        add("R6", "FAIL", f"no table rows to match ({len(uses)} Agent call(s))")
        calls = {}
    else:
        calls = {i: [] for i in range(len(rows))}
        unmatched = 0
        for u in uses:
            sc = [score(r, u[3]) for r in roles]
            best = max(sc)
            if best == 0:
                unmatched += 1
            else:
                calls[sc.index(best)].append(u)
        probs = []
        if bad:
            probs.append(f"{bad} malformed row(s)")
        if unmatched:
            probs.append(f"{unmatched} Agent call(s) match no row")
        for i, r in enumerate(rows):
            cl = calls[i]
            if fallback:
                if cl:
                    probs.append(f"fallback role '{r[0]}' started an Agent")
                continue
            if not cl:
                probs.append(f"role '{r[0]}' has no Agent call")
                continue
            noerr = [c[1] for c in cl[:-1] if not results.get(c[1])]
            if noerr:
                probs.append(f"role '{r[0]}' has {len(cl)} calls; retry without error result")
        add("R6", "FAIL" if probs else "PASS",
            "; ".join(probs) if probs else
            f"{len(rows)} row(s), {len(uses)} Agent call(s)")

    # R7 / R8 on the first call of each row
    p7, p8, n7, n8 = [], [], 0, 0
    for i, r in enumerate(rows):
        cl = calls.get(i) or []
        out["rows"].append({"role": r[0], "agent": r[1], "model": r[2],
                            "calls": len(cl)})
        if not cl:
            continue
        inp = cl[0][3]
        model, effort = inp.get("model"), inp.get("effort")
        cell = r[2].strip()
        low = cell.lower()
        if IGNORED in low:
            pass
        elif low in ("agent default", "environment default"):
            n7 += 1
            if model or effort:
                p7.append(f"{r[0]}: cell '{cell}' but call sets model={model} effort={effort}")
        else:
            n7 += 1
            m = re.fullmatch(r"(\w+), effort (\w+)", low) or re.fullmatch(r"(\w+)", low)
            if not m:
                p7.append(f"{r[0]}: unparseable Model cell '{cell}'")
            else:
                want_m = m.group(1)
                want_e = m.group(2) if m.lastindex == 2 else None
                if str(model or "").lower() != want_m:
                    p7.append(f"{r[0]}: model {model!r}, cell says {want_m}")
                elif str(effort or "").lower() != (want_e or ""):
                    p7.append(f"{r[0]}: effort {effort!r}, cell says {want_e!r}")
        agent = r[1].strip("` ")
        st = inp.get("subagent_type")
        if agent.lower().startswith("none"):
            continue
        n8 += 1
        if agent.lower() == "default":
            if st not in ("general-purpose", "Explore"):
                p8.append(f"{r[0]}: cell 'default', subagent_type {st!r}")
        elif st != agent:
            p8.append(f"{r[0]}: cell {agent!r}, subagent_type {st!r}")
    if not rows or not any(calls.values()):
        add("R7", "SKIP", "no matched calls")
        add("R8", "SKIP", "no matched calls")
    else:
        add("R7", "FAIL" if p7 else ("PASS" if n7 else "SKIP"),
            "; ".join(p7) if p7 else f"{n7} row(s) match" if n7 else "all cells ignored")
        add("R8", "FAIL" if p8 else ("PASS" if n8 else "SKIP"),
            "; ".join(p8) if p8 else f"{n8} row(s) match" if n8 else "no agents to check")

    # R9
    ft = final_text(events)
    if not ft.strip():
        add("R9", "FAIL", "no final assistant text after the last tool call")
    else:
        flines = ft.splitlines()
        pos, probs = [], []
        for lab in LABELS:
            hit = next((i for i, ln in enumerate(flines)
                        if re.match(r"\s*(?:[-*]\s+)?\*\*" + re.escape(lab) + r"\*\*", ln)), None)
            head = next((ln for ln in flines
                         if re.match(r"\s*#+\s*\**\s*" + re.escape(lab), ln, re.I)), None)
            if head:
                probs.append(f"'{lab}' used as # heading")
            if hit is None:
                probs.append(f"missing **{lab}**")
            pos.append(hit)
        got = [p for p in pos if p is not None]
        if got != sorted(got) or len(set(got)) != len(got):
            probs.append("labels out of order")
        add("R9", "FAIL" if probs else "PASS",
            "; ".join(probs) if probs else "5 labels in order")

    # R10
    if not args.expect_model:
        add("R10", "SKIP", "no --expect-model")
    else:
        w = args.expect_model.lower().split()
        bad_ = [u[3].get("description") or "?" for u in uses
                if str(u[3].get("model") or "").lower() != w[0]
                or (len(w) > 1 and str(u[3].get("effort") or "").lower() != w[1])]
        add("R10", "FAIL" if bad_ or not uses else "PASS",
            f"call(s) not matching {args.expect_model!r}: {bad_}" if bad_
            else "no Agent calls" if not uses else f"{len(uses)} call(s) match")

    # R11
    if not args.expect_roles:
        add("R11", "SKIP", "no --expect-roles")
    else:
        want = [x.strip() for x in args.expect_roles.split(",") if x.strip()]
        add("R11", "PASS" if roles == want else "FAIL",
            f"roles {roles} vs expected {want}" if roles != want else f"{len(want)} role(s) match")
    return finish(out, checks)


def finish(out, checks):
    out["checks"] = checks
    out["pass"] = not any(c["status"] == "FAIL" for c in checks)
    return out


# ---------------------------------------------------------------- main
def run(argv, stdout=None):
    stdout = stdout or sys.stdout
    ap = argparse.ArgumentParser(prog="check-run.py", description=(__doc__ or "check-run.py: validate an /agent-team run transcript").split("\n\n")[0],
                                 epilog="See the module docstring for check IDs.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--all", action="store_true", help="check every run in the file")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--expect-stop", action="store_true")
    g.add_argument("--expect-run", action="store_true")
    ap.add_argument("--expect-line", action="append", default=[], metavar="TEXT")
    ap.add_argument("--expect-model", metavar="MODEL[ EFFORT]")
    ap.add_argument("--expect-roles", metavar="a,b,c")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    try:
        fmt, runs = read_runs(args.file, args.all)
    except OSError as e:
        print(f"check-run: cannot read {args.file}: {e}", file=sys.stderr)
        return 2
    if not runs:
        print("check-run: no assistant/user entries in file", file=sys.stderr)
        return 2
    results = [check_run(ev, i, args) for i, ev in enumerate(runs)]
    ok = all(r["pass"] for r in results)
    if args.json:
        json.dump({"file": args.file, "format": fmt, "pass": ok, "runs": results},
                  stdout, indent=1)
        stdout.write("\n")
    else:
        for r in results:
            stdout.write(f"== run {r['index']}: {r['kind']}, {r['agent_calls']} Agent call(s) ({fmt})\n")
            for c in r["checks"]:
                stdout.write(f"{c['status']} {c['id']} {c['msg']}\n")
        n = [c["status"] for r in results for c in r["checks"]]
        stdout.write(f"{n.count('PASS')} pass, {n.count('FAIL')} fail, {n.count('SKIP')} skip\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
