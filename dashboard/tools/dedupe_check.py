#!/usr/bin/env python3
"""Validate message-id dedupe against real Claude Code transcripts (read-only).

Claude Code writes ONE assistant line per content block, and every line of the
same API message repeats the same ``message.usage``. Summing usage per line
therefore over-counts. This tool prints, per session:

* naive  - usage summed over every assistant line (the wrong way)
* unique - usage summed once per ``message.id`` (the right way)
* the last ``cost-state`` line of the transcript (Claude Code's own running
  totals) for comparison, when present

It only opens files for reading and never writes anywhere.

Usage (from the repo root):
    python3 -I dashboard/tools/dedupe_check.py                 # all sessions
    python3 -I dashboard/tools/dedupe_check.py --project DIR   # one project dir
    python3 -I dashboard/tools/dedupe_check.py --session ID    # one session id
    python3 -I dashboard/tools/dedupe_check.py --json          # machine output
"""
import argparse
import glob
import json
import os
import sys

FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens",
          "cache_creation_input_tokens")


def session_files(main):
    sub = os.path.join(os.path.splitext(main)[0], "subagents")
    return [main] + sorted(glob.glob(os.path.join(glob.escape(sub), "agent-*.jsonl")))


def scan(main):
    sid = os.path.splitext(os.path.basename(main))[0]
    naive = dict.fromkeys(FIELDS, 0)
    unique = dict.fromkeys(FIELDS, 0)
    seen = {}          # message id -> (file index, usage tuple)
    lines = uniq = crossfile = diffusage = foreign = 0
    cost_state = None
    for fi, path in enumerate(session_files(main)):
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    o = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(o, dict):
                    continue
                if o.get("type") == "cost-state":
                    cost_state = o
                    continue
                if o.get("type") != "assistant":
                    continue
                if o.get("sessionId") not in (None, sid):
                    foreign += 1        # copied lines of a resumed-from session
                    continue
                msg = o.get("message") or {}
                u = msg.get("usage")
                if not isinstance(u, dict):
                    continue
                vals = tuple(int(u.get(f) or 0) for f in FIELDS)
                lines += 1
                for f, v in zip(FIELDS, vals):
                    naive[f] += v
                mid = msg.get("id") or o.get("requestId") or o.get("uuid")
                if mid in seen:
                    if seen[mid][0] != fi:
                        crossfile += 1
                    if seen[mid][1] != vals:
                        diffusage += 1
                    continue
                seen[mid] = (fi, vals)
                uniq += 1
                for f, v in zip(FIELDS, vals):
                    unique[f] += v
    return {"session": sid, "files": len(session_files(main)),
            "assistant_lines": lines, "unique_ids": uniq,
            "cross_file_dupes": crossfile, "dupes_with_different_usage": diffusage,
            "foreign_lines_skipped": foreign, "naive": naive, "unique": unique,
            "cost_state": summarize_cost_state(cost_state)}


def summarize_cost_state(o):
    if not o:
        return None
    tot = dict.fromkeys(FIELDS, 0)
    for mu in (o.get("modelUsage") or {}).values():
        tot["input_tokens"] += int(mu.get("inputTokens") or 0)
        tot["output_tokens"] += int(mu.get("outputTokens") or 0)
        tot["cache_read_input_tokens"] += int(mu.get("cacheReadInputTokens") or 0)
        tot["cache_creation_input_tokens"] += int(mu.get("cacheCreationInputTokens") or 0)
    return {"tokens": tot, "total_cost_usd": o.get("totalCostUSD")}


def find_sessions(args):
    if args.project:
        roots = [args.project]
    else:
        roots = glob.glob(os.path.expanduser("~/.claude/projects/*"))
    out = []
    for r in roots:
        out += glob.glob(os.path.join(glob.escape(r), "*.jsonl"))
    if args.session:
        out = [p for p in out if os.path.basename(p).startswith(args.session)]
    return sorted(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", help="one ~/.claude/projects/<dir>")
    ap.add_argument("--session", help="session id (prefix ok)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    results = [scan(p) for p in find_sessions(args)]
    if args.json:
        json.dump(results, sys.stdout, indent=2)
        print()
        return 0
    tn = tu = 0
    print("%-9s %5s %6s %6s %5s %5s  %-26s %-26s" % (
        "session", "files", "lines", "unique", "xfile", "diff", "naive out/cread",
        "unique out/cread"))
    for r in results:
        print("%-9s %5d %6d %6d %5d %5d  %-26s %-26s" % (
            r["session"][:8], r["files"], r["assistant_lines"], r["unique_ids"],
            r["cross_file_dupes"], r["dupes_with_different_usage"],
            "%d/%d" % (r["naive"]["output_tokens"], r["naive"]["cache_read_input_tokens"]),
            "%d/%d" % (r["unique"]["output_tokens"], r["unique"]["cache_read_input_tokens"])))
        tn += r["naive"]["output_tokens"]
        tu += r["unique"]["output_tokens"]
        cs = r["cost_state"]
        if cs:
            same = cs["tokens"] == r["unique"]
            print("          cost-state tokens %s unique sums%s" % (
                "EQUAL" if same else "differ from",
                "" if same else " (cumulative/other models/advisor: " + json.dumps(cs["tokens"]) + ")"))
    print("sessions=%d  output tokens: naive=%d unique=%d (naive/unique=%.2f)" % (
        len(results), tn, tu, (tn / tu) if tu else 0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
