#!/usr/bin/env python3
"""run-evals.py - live behaviour eval runner for the agent-team skill.

Runs `claude -p "/agent-team <args>"` in a throwaway git-repo fixture, captures
stream-json, and grades it with tests/check-run.py. Expected stop/goal/roles/
model come from tests/parse-spec.py, so cases only list the args text.

Usage:
  run-evals.py [--full] [--case NAME]... [-k SUBSTR] [--list] [--dry-run]
               [--model M] [--full-model M] [--jobs N] [--budget USD]
               [--no-cache] [--keep] [--cases FILE] [--timeout SEC]

  default      only `stop` cases (usage errors stop before any subagent: cheap)
  --full       also run `full` cases (spawn subagents; costs more)
  --case/-k    exact name (repeatable) / name substring filter
  --list       print the selected cases and exit; --dry-run prints the claude
               commands and spends nothing
  --model      coordinator model for stop cases (default haiku);
               --full-model for full cases (default: same as --model)
  --budget     per-case --max-budget-usd cap (default 0.25 stop, 1.50 full;
               a case may set "budget" in its JSON column;
               with --budget the lower of the two applies)
  --max-total  stop launching new live cases once summed cost reaches USD
  --no-cache   ignore and overwrite cached captures

Cache: tests/eval/.cache/<sha256>.jsonl, key = skills/agent-team/* + args
+ kind + model + `claude --version`. A cache hit spends nothing.

Hermetic setup: cwd is a temp dir with a tiny git repo (calc.py + failing test)
and .claude/skills/agent-team (a copy of repo skills/agent-team; a symlink
would be read-denied as outside the cwd). Flags passed to claude:
--setting-sources project, --strict-mcp-config, --no-session-persistence,
--output-format stream-json --verbose, --model, --max-budget-usd,
Full cases add --permission-mode acceptEdits and --allowedTools FULL_ALLOWED_TOOLS (python, git,
npm test and read-only helpers such as ls/cat/tail).
Cost is the result event's total_cost_usd: a session total that includes subagents.
Each line also shows "denied N" when tool calls were refused (permission_denials).

Exit: 0 all selected cases pass, 1 any fail, 2 usage/config/runtime error.
Python 3.12 stdlib only.
"""
import argparse
import concurrent.futures as cf
import hashlib
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SKILL = os.path.join(ROOT, "skills", "agent-team")
CACHE = os.path.join(HERE, ".cache")
CHECK_RUN = os.path.join(ROOT, "tests", "check-run.py")
PARSE_SPEC = os.path.join(ROOT, "tests", "parse-spec.py")
DEFAULT_BUDGET = {"stop": 0.25, "full": 1.50}
# Full cases run in a throwaway fixture with acceptEdits. Every part of a compound
# Bash command must match a rule, so read-only helpers are listed too.
FULL_ALLOWED_TOOLS = ["Bash(python3:*)", "Bash(python:*)", "Bash(git:*)",
                      "Bash(npm test:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)",
                      "Bash(tail:*)", "Bash(grep:*)", "Bash(wc:*)", "Bash(echo:*)",
                      "Bash(true)"]

FIXTURE_FILES = {
    "calc.py": "def add(a, b):\n    return a - b\n",
    "test_calc.py": ("import unittest\nfrom calc import add\n\n\n"
                     "class T(unittest.TestCase):\n"
                     "    def test_add(self):\n"
                     "        self.assertEqual(add(2, 3), 5)\n\n\n"
                     "if __name__ == '__main__':\n    unittest.main()\n"),
    "README.md": "Tiny fixture: `python3 -m unittest` has one failing test.\n",
}


def die(msg, code=2):
    print("run-evals: " + msg, file=sys.stderr)
    sys.exit(code)


def load_parse_spec():
    spec = importlib.util.spec_from_file_location("parse_spec", PARSE_SPEC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_cases(path):
    cases = []
    opts = {}
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            cols = line.split("\t")
            while len(cols) < 5:
                cols.append("")
            name, kind, host, args, extra = cols[:5]
            if kind not in ("stop", "full") or host not in ("claude", "nohost"):
                die("%s:%d: bad kind/host" % (path, n))
            try:
                opts = json.loads(extra) if extra.strip() else {}
            except ValueError as e:
                die("%s:%d: bad JSON: %s" % (path, n, e))
            cases.append({"name": name, "kind": kind, "host": host,
                          "args": args.strip(), "opts": opts})
    names = [c["name"] for c in cases]
    if len(set(names)) != len(names):
        die("duplicate case names in " + path)
    return cases


def expectations(case, ps):
    """check-run.py flags derived from parse-spec output (+ case overrides)."""
    p = ps.parse(case["args"], "claude")
    flags = []
    if case["kind"] == "stop":
        if not p["stop"]:
            die("case %s is kind stop but parse-spec reports no stop" % case["name"])
        flags.append("--expect-stop")
        lines = list(case["opts"].get("expect_lines", []))
        el = p.get("extra_line")
        if el and p["stop"].startswith("allowed-"):
            # the coordinator may lay the value lists out over several lines,
            # so only the "Allowed ...:" lead-in is compared
            el = el.split(":", 1)[0] + ":"
        if el:
            lines.append(el)
        for t in lines:
            flags += ["--expect-line", t]
    else:
        if p["stop"]:
            die("case %s is kind full but parse-spec reports stop %s"
                % (case["name"], p["stop"]))
        flags.append("--expect-run")
        roles = case["opts"].get("expect_roles") or ",".join(r["name"] for r in p["roles"])
        if roles:
            flags += ["--expect-roles", roles]
        ms = case["opts"].get("expect_model")
        if ms is None and p["model_spec"]:
            m = p["model_spec"]
            ms = " ".join(x for x in (m.get("model"), m.get("effort")) if x)
        if ms:
            flags += ["--expect-model", ms]
    return flags


def claude_version():
    try:
        r = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30)
        return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        die("cannot run claude --version: %s" % e)


def cache_key(case, model, version):
    h = hashlib.sha256()
    for root, dirs, files in os.walk(SKILL):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(root, name)
            rel = os.path.relpath(full, SKILL)
            h.update(rel.encode() + b"\0")
            with open(full, "rb") as fh:
                h.update(fh.read())
            h.update(b"\0")
    for part in (case["args"], case["kind"], model, version):
        h.update(part.encode() + b"\0")
    # claude flags (budget excluded) and fixture code: changing either must not reuse old captures
    h.update("\0".join(build_cmd(case, model, 0)).encode() + b"\0")
    h.update(inspect.getsource(make_fixture).encode())
    return h.hexdigest()


def budget_for(case, cli_budget):
    b = case["opts"].get("budget", DEFAULT_BUDGET[case["kind"]])
    return min(b, cli_budget) if cli_budget else b


def project_dir_for(fx):
    """~/.claude/projects dir Claude Code makes for cwd fx (non-alphanumerics -> '-'),
    or None unless it is a stray eval dir directly under ~/.claude/projects."""
    name = "".join(c if c.isalnum() else "-" for c in os.path.realpath(fx))
    root = os.path.realpath(os.path.expanduser("~/.claude/projects"))
    path = os.path.join(root, name)
    if name.startswith("-tmp-agent-team-eval-") and os.path.dirname(path) == root:
        return path
    return None


def build_cmd(case, model, budget):
    cmd = ["claude", "-p", "/agent-team " + case["args"],
           "--output-format", "stream-json", "--verbose",
           "--model", model,
           "--setting-sources", "project",
           "--strict-mcp-config",
           "--no-session-persistence",
           "--max-budget-usd", "%g" % budget]
    if case["kind"] == "full":
        cmd += ["--permission-mode", "acceptEdits",
                "--allowedTools", *FULL_ALLOWED_TOOLS]
    return cmd


def make_fixture(kind):
    d = tempfile.mkdtemp(prefix="agent-team-eval-")
    if kind == "full":
        for name, text in FIXTURE_FILES.items():
            with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
                fh.write(text)
    # A copy, not a symlink: reads through a symlink that leaves the cwd are denied.
    shutil.copytree(SKILL, os.path.join(d, ".claude", "skills", "agent-team"))
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="eval", GIT_AUTHOR_EMAIL="e@x",
               GIT_COMMITTER_NAME="eval", GIT_COMMITTER_EMAIL="e@x")
    subprocess.run(["git", "init", "-q"], cwd=d, check=True, env=env)
    subprocess.run(["git", "add", "-A", "."], cwd=d, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "fixture", "--allow-empty"],
                   cwd=d, check=True, env=env)
    return d


def result_info(path):
    """(cost, is_error, has_result, denied) from the stream-json result events.

    A run with subagents emits several result events; total_cost_usd and
    permission_denials are session totals, so take the largest of each.
    """
    cost, err, has, denied = None, False, False, 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "result":
                has = True
                c = ev.get("total_cost_usd", ev.get("cost_usd"))
                if isinstance(c, (int, float)):
                    cost = c if cost is None else max(cost, c)
                err = bool(ev.get("is_error"))
                denied = max(denied, len(ev.get("permission_denials") or []))
    return cost, err, has, denied


def grade(capture, flags):
    r = subprocess.run([sys.executable, CHECK_RUN, capture, "--json"] + flags,
                       capture_output=True, text=True)
    if r.returncode == 2 or not r.stdout.strip():
        return None, "check-run error: " + (r.stderr.strip() or r.stdout.strip())[:200]
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return None, "check-run bad JSON"
    failing = [c["id"] for run in data.get("runs", []) for c in run["checks"]
               if c["status"] == "FAIL"]
    if not data.get("runs"):
        failing = ["no-run"]
    return failing, ""


def run_case(case, ctx):
    flags = expectations(case, ctx["ps"])
    model = ctx["full_model"] if case["kind"] == "full" else ctx["model"]
    budget = budget_for(case, ctx["budget"])
    key = cache_key(case, model, ctx["version"])
    capture = os.path.join(CACHE, key + ".jsonl")
    cached = os.path.exists(capture) and not ctx["no_cache"]
    out = {"name": case["name"], "kind": case["kind"], "cached": cached,
           "cost": 0.0, "failing": [], "error": "", "denied": 0}
    if not cached:
        if ctx["max_total"] and ctx["spent"][0] >= ctx["max_total"]:
            out["error"] = "skipped: --max-total reached"
            return out
        fx = None
        tmp = capture + ".tmp"
        try:
            fx = make_fixture(case["kind"])
            with open(tmp, "w", encoding="utf-8") as fh:
                p = subprocess.run(build_cmd(case, model, budget), cwd=fx,
                                   stdout=fh, stderr=subprocess.PIPE, text=True,
                                   stdin=subprocess.DEVNULL, timeout=ctx["timeout"])
            cost, err, has, out["denied"] = result_info(tmp)
            out["cost"] = cost or 0.0
            with ctx["lock"]:
                ctx["spent"][0] += out["cost"]
            if not has:
                out["error"] = "no result event (exit %s): %s" % (p.returncode, p.stderr.strip()[:200])
                os.replace(tmp, capture + ".failed")
                return out
            if err:
                out["error"] = "result is_error (budget/turn cap or API error)"
                os.replace(tmp, capture + ".failed")
                return out
            os.replace(tmp, capture)
        except subprocess.TimeoutExpired:
            out["error"] = "timeout after %ss" % ctx["timeout"]
            return out
        finally:
            if fx:
                if ctx["keep"]:
                    print("kept fixture: " + fx, file=sys.stderr)
                else:
                    shutil.rmtree(fx, ignore_errors=True)
                    pd = project_dir_for(fx)  # this run's own session dir only
                    if pd:
                        shutil.rmtree(pd, ignore_errors=True)
            if os.path.exists(tmp):
                os.remove(tmp)
    failing, err = grade(capture, flags)
    if failing is None:
        out["error"] = err
    else:
        out["failing"] = failing
    return out


def main(argv):
    ap = argparse.ArgumentParser(description="live behaviour evals for agent-team")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--case", action="append", default=[])
    ap.add_argument("-k", dest="substr")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--full-model")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--budget", type=float)
    ap.add_argument("--max-total", type=float, default=0.0)
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--cases", default=os.path.join(HERE, "cases.tsv"))
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    cases = load_cases(a.cases)
    sel = []
    for c in cases:
        if c["host"] != "claude":
            continue
        if a.case and c["name"] not in a.case:
            continue
        if a.substr and a.substr not in c["name"]:
            continue
        if c["kind"] == "full" and not (a.full or a.case):
            continue
        sel.append(c)
    unknown = [n for n in a.case if n not in [c["name"] for c in cases]]
    if unknown:
        die("unknown case: " + ", ".join(unknown))
    if not sel:
        die("no cases selected")
    ps = load_parse_spec()
    ctx = {"ps": ps, "model": a.model, "full_model": a.full_model or a.model,
           "budget": a.budget, "max_total": a.max_total,
           "spent": [0.0], "lock": threading.Lock(), "no_cache": a.no_cache, "keep": a.keep,
           "timeout": a.timeout, "version": "dry" if a.dry_run or a.list else claude_version()}
    if a.list:
        for c in sel:
            print("%-26s %-5s %s" % (c["name"], c["kind"], c["args"] or "(empty)"))
        return 0
    if a.dry_run:
        for c in sel:
            flags = expectations(c, ps)
            m = ctx["full_model"] if c["kind"] == "full" else ctx["model"]
            b = budget_for(c, a.budget)
            print("# %s (%s) cache %s" % (c["name"], c["kind"], cache_key(c, m, ctx["version"])[:12]))
            print("(cd <tmp fixture> && " + " ".join(shlex_quote(x) for x in build_cmd(c, m, b)) + ")")
            print("  check-run.py <capture> --json " + " ".join(shlex_quote(x) for x in flags))
        return 0
    os.makedirs(CACHE, exist_ok=True)
    results = []
    with cf.ThreadPoolExecutor(max_workers=max(1, a.jobs)) as pool:
        futs = {pool.submit(run_case, c, ctx): c for c in sel}
        for f in cf.as_completed(futs):
            try:
                r = f.result()
            except Exception as e:  # runtime problem, not a case failure
                c = futs[f]
                r = {"name": c["name"], "kind": c["kind"], "cached": False, "cost": 0.0,
                     "failing": [], "error": "%s: %s" % (type(e).__name__, e)}
            results.append(r)
            print(fmt(r), flush=True)
    fails = sum(1 for r in results if r["failing"])
    errs = sum(1 for r in results if r["error"])
    total = sum(r["cost"] for r in results)
    print("%d case(s): %d pass, %d fail, %d error; %d cached; cost $%.4f"
          % (len(results), len(results) - fails - errs, fails, errs,
             sum(1 for r in results if r["cached"]), total))
    return 2 if errs else (1 if fails else 0)


def shlex_quote(s):
    import shlex
    return shlex.quote(s)


def fmt(r):
    if r["error"]:
        st, detail = "ERROR", r["error"]
    elif r["failing"]:
        st, detail = "FAIL", " ".join(r["failing"])
    else:
        st, detail = "PASS", ""
    tag = "cached" if r["cached"] else "$%.4f" % r["cost"]
    if r.get("denied"):
        detail = ("denied %d " % r["denied"]) + detail
    return "%-5s %-26s %-6s %s" % (st, r["name"], tag, detail)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
