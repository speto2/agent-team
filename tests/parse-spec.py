#!/usr/bin/env python3
"""Reference parser for the input rules of skills/agent-team (references/input-spec.md).

This is the TEST ANSWER KEY, not a runtime dependency of the skill: the skill
is parsed by the LLM at run time; this file pins down what the rules mean so
tests can compare. Python 3.12 stdlib only; no network; no LLM.

Usage:
  python3 tests/parse-spec.py [--host claude|agy|nohost] "<args text>"
  python3 tests/parse-spec.py --test [--cases FILE]

Output (one JSON object):
  {"stop": null|"usage"|"per-role"|"allowed-host"|"allowed-values",
   "goal": str,
   "roles": [{"name": str, "spec": {"model": str|null, "effort": str|null}|null}],
   "model_spec": {"model": str|null, "effort": str|null}|null,
   "extra_line": str|null,
   "dashboard": bool,
   "dashboard_line": str|null}
Dashboard flag: a standalone "--dashboard" word (whitespace or a text end on both sides) anywhere
in the text is removed, with one adjacent space, before the model and roles splits, and sets
"dashboard": true (default false). "--dashboards", "x--dashboard" and "--dashboard," are not the
flag and stay in the text. The flag is parsed the same on every host. "dashboard_line" is the line
SKILL.md prints for the flag on a host that is neither Claude Code nor agy (read from SKILL.md); it
is null on Claude Code and agy (their launch commands print their own line), without the flag, and
when the run stops.
Model and effort values are printed in the case written in host-mapping.md and
are read from that file at run time (the "- Claude Code model:" and
"- Claude Code effort:" bullets); the script exits with an error if they are
missing. On a stop, fields hold what was parsed up to that point (best effort);
tests should rely on "stop" first.

Hosts: "claude" can set model and effort (values checked against the Claude Code
lists, message "Allowed on this host:" (read from SKILL.md at run time)); "nohost" cannot (any listed value is
accepted and ignored, message "Allowed values:").

Plain words: ONLY a deterministic subset is recognised. The LLM following
SKILL.md may accept wider phrasing; this parser covers the canonical forms:
  all subagents:   "use <model> [<effort>] [effort] for all (the) (sub)agents"
                   "all (the) (sub)agents (should|must|will) use <model> [<effort>] [effort]"
                   "... use <effort> effort for all subagents" / "... use <effort> effort"
  only some:       "have|let|make|get|tell|ask (the) <role> (to) use <model|effort>"
                   "(the|only) <role> (should|must|will) use <model|effort>"
                   -> per-role stop (a subject of agents/subagents/team/everyone is not a role)
A model word inside a recognised phrase may be misspelled: difflib ratio >= 0.8
against a listed model. Effort words must be exact (case-insensitive).
Order of stops follows SKILL.md: structural usage errors, then per-role, then
value checks (model spec first, then roles in order).
"""
import difflib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAPPING = ROOT / "skills/agent-team/references/host-mapping.md"
CASES = Path(__file__).resolve().parent / "spec-cases.tsv"
SKILL = ROOT / "skills/agent-team/SKILL.md"
INPUT_SPEC = ROOT / "skills/agent-team/references/input-spec.md"
DASHBOARD_REF = ROOT / "skills/agent-team/references/dashboard.md"
GROUP_SUBJECTS = {"agents", "subagents", "sub-agents", "team", "everyone", "all"}


def load_lines():
    """Exact stop lines, read from references/input-spec.md so they never drift."""
    if not INPUT_SPEC.is_file():
        sys.exit(f"parse-spec: cannot find {INPUT_SPEC}")
    found = re.findall(r"then (?:the )?line `([^`]+)`", INPUT_SPEC.read_text(encoding="utf-8"))
    pick = {}
    for key, prefix in (("per_role", "Per-role models go in"), ("host", "Allowed on"), ("values", "Allowed values:")):
        hit = [f for f in found if f.startswith(prefix)]
        if not hit:
            sys.exit(f"parse-spec: no stop line starting {prefix!r} in {INPUT_SPEC}")
        pick[key] = hit[0]
    return pick


LINES = load_lines()
PER_ROLE_LINE = LINES["per_role"]


def load_dashboard_note():
    """The line printed for --dashboard on a host that is neither Claude Code nor agy, read from references/dashboard.md."""
    if not DASHBOARD_REF.is_file():
        sys.exit(f"parse-spec: cannot find {DASHBOARD_REF}")
    m = re.search(r"any other host, print `(dashboard unavailable: [^`]+)`", DASHBOARD_REF.read_text(encoding="utf-8"))
    if not m:
        sys.exit(f"parse-spec: no 'any other host, print `dashboard unavailable: ...`' in {DASHBOARD_REF}")
    return m.group(1)


DASHBOARD_NOTE = load_dashboard_note()
# Standalone word: at the start of the text or after whitespace, and followed by whitespace or the end.
# The whitespace before it goes with it ("one adjacent space"); a leading flag leaves its trailing space,
# which parse_text() strips.
DASHBOARD_RE = re.compile(r"(?:^|\s)--dashboard(?=\s|$)")


def load_values():
    if not MAPPING.is_file():
        sys.exit(f"parse-spec: cannot find {MAPPING}")
    text = MAPPING.read_text(encoding="utf-8")
    out = {}
    for key in ("model", "effort"):
        m = re.search(rf"^- Claude Code {key}: (.+)$", text, re.M)
        vals = re.findall(r"`([^`]+)`", m.group(1)) if m else []
        if not vals:
            sys.exit(f"parse-spec: no '- Claude Code {key}:' values in {MAPPING}")
        out[key] = vals
    m_agy = re.search(r"^- agy model: (.+)$", text, re.M)
    agy_models = re.findall(r"`([^`]+)`", m_agy.group(1)) if m_agy else []
    if not agy_models:
        sys.exit(f"parse-spec: no '- agy model:' values in {MAPPING}")
    return out["model"], out["effort"], agy_models


MODELS, EFFORTS, AGY_MODELS = load_values()


def host_lists(host):
    if host == "agy":
        return AGY_MODELS, []
    return MODELS, EFFORTS


def canon(word, values):
    for v in values:
        if v.lower() == word.lower():
            return v
    return None


def fuzzy_model(word, models=MODELS, efforts=EFFORTS):
    exact = canon(word, models)
    if exact:
        return exact
    if canon(word, efforts):
        return None
    best = max(models, key=lambda v: difflib.SequenceMatcher(None, word.lower(), v).ratio())
    if difflib.SequenceMatcher(None, word.lower(), best.lower()).ratio() >= 0.8:
        return best
    return None


def consume(tokens, bare_effort, models=MODELS, efforts=EFFORTS):
    """Read '<model> [<effort>] [effort]' or '<effort> effort' from tokens.
    Returns (model, effort, n_tokens) or None."""
    if not tokens:
        return None
    t = [x.lower() for x in tokens]
    model = fuzzy_model(tokens[0], models, efforts)
    if model:
        n, effort = 1, None
        if len(t) > 1 and canon(tokens[1], efforts):
            effort, n = canon(tokens[1], efforts), 2
        if len(t) > n and t[n] == "effort" and effort:
            n += 1
        return model, effort, n
    eff = canon(tokens[0], efforts)
    if eff:
        if len(t) > 1 and t[1] == "effort":
            return None, eff, 2
        if bare_effort:
            return None, eff, 1
    return None


AGENTS = r"(?:all|every)\s+(?:of\s+)?(?:the\s+)?(?:sub-?)?agents"
PAT_A = re.compile(r"\buse\s+((?:[\w-]+\s+){0,2}[\w-]+)\s+for\s+" + AGENTS + r"\b", re.I)
PAT_B = re.compile(r"\b" + AGENTS + r"\s+(?:(?:should|must|will|shall)\s+)?use\s+", re.I)
PAT_P1 = re.compile(r"\b(?:have|let|make|get|tell|ask)\s+(?:the\s+)?(?P<who>[\w-]+(?:\s[\w-]+){0,2}?)\s+(?:to\s+)?use\s+(?P<w>[\w-]+)", re.I)
PAT_P2 = re.compile(r"\b(?:the|only)\s+(?P<who>[\w-]+(?:\s[\w-]+){0,2}?)\s+(?:should|must|will)\s+use\s+(?P<w>[\w-]+)", re.I)


def plain_words(text, models=MODELS, efforts=EFFORTS):
    """Returns (text_without_phrases, spec|None, per_role_bool)."""
    spans, model, effort = [], None, None
    for m in PAT_A.finditer(text):
        toks = m.group(1).split()
        r = consume(toks, True, models, efforts)
        if r and r[2] == len(toks):
            spans.append((m.start(), m.end()))
            model, effort = r[0] or model, r[1] or effort
    for m in PAT_B.finditer(text):
        toks = list(re.finditer(r"[\w-]+", text[m.end():]))[:3]
        words, ends, prev = [], [], 0
        for t in toks:  # tokens must be separated by whitespace only
            if text[m.end() + prev:m.end() + t.start()].strip():
                break
            words.append(t.group())
            ends.append(m.end() + t.end())
            prev = t.end()
        r = consume(words, False, models, efforts)
        if r:
            spans.append((m.start(), ends[r[2] - 1]))
            model, effort = r[0] or model, r[1] or effort
    for a, b in sorted(spans, reverse=True):
        text = text[:a] + text[b:]
    text = re.sub(r" {2,}", " ", text).strip()
    per_role = False
    for pat in (PAT_P1, PAT_P2):
        for m in pat.finditer(text):
            who = m.group("who").lower()
            if who in GROUP_SUBJECTS:
                continue
            if fuzzy_model(m.group("w"), models, efforts) or canon(m.group("w"), efforts):
                per_role = True
    spec = {"model": model, "effort": effort} if (model or effort) else None
    return text, spec, per_role


def fmt_values(host="claude"):
    models, efforts = host_lists(host)
    eff_s = ", ".join(efforts) if efforts else "none"
    return f"models {', '.join(models)}; efforts {eff_s}"


def check_spec(words, host):
    """Returns canonical spec dict or None if the values are not allowed."""
    models, efforts = host_lists(host)
    m = canon(words[0], models)
    e = canon(words[1], efforts) if len(words) > 1 else None
    if m is None or (len(words) > 1 and e is None):
        return None
    return {"model": m, "effort": e}


def parse(text, host="claude"):
    """Strip the standalone --dashboard flag first (before every split), then parse the rest."""
    text = text.strip()
    flag = DASHBOARD_RE.search(text) is not None
    res = parse_text(DASHBOARD_RE.sub("", text), host)
    res["dashboard"] = flag
    # Claude Code and agy launch the dashboard (their own output line); any other host prints a note and goes on.
    # Nothing is printed when the run stops on a usage or value error.
    res["dashboard_line"] = DASHBOARD_NOTE if flag and host not in ("claude", "agy") and res["stop"] is None else None
    return res


def parse_text(text, host="claude"):
    res = {"stop": None, "goal": "", "roles": [], "model_spec": None, "extra_line": None}
    text = text.strip()
    model_text = None
    if " model:" in text:
        i = text.rfind(" model:")
        model_text = text[i + len(" model:"):].strip()
        text = text[:i]
    models, efforts = host_lists(host)
    text, plain_spec, per_role = plain_words(text, models, efforts)
    if " roles:" in text:
        i = text.rfind(" roles:")
        items, text = text[i + len(" roles:"):], text[:i]
    else:
        items = None
    goal = text.strip()
    res["goal"] = goal

    # items: (name, spec_words|None); spec_words [] means "()" with empty spec
    roles = []
    if items is not None:
        for raw in items.split(","):
            raw = raw.strip()
            if not raw:
                continue
            m = re.match(r"^(.*?)\(([^()]*)\)$", raw)
            if m:
                roles.append((m.group(1).strip(), m.group(2).split()))
            else:
                roles.append((raw, None))
    seen, uniq = set(), []
    for name, sw in roles:
        if name not in seen:
            seen.add(name)
            uniq.append((name, sw))
    roles = uniq
    res["roles"] = [{"name": n, "spec": None} for n, _ in roles]

    model_words = None
    if model_text is not None:
        model_words = model_text.split()
        plain_spec = None  # model: wins over plain words
    elif plain_spec:
        # plain-words spec is checked exactly like a `model:` spec (effort alone fails)
        res["model_spec"] = dict(plain_spec)
        model_words = [w for w in (plain_spec["model"], plain_spec["effort"]) if w]

    def bad(w):
        return w is not None and (len(w) == 0 or len(w) > 2)

    if (not goal or (items is not None and not roles)
            or any(sw is not None and not n for n, sw in roles)
            or bad(model_words) or any(bad(sw) for _, sw in roles)):
        res["stop"] = "usage"
        return res
    if per_role:
        res["stop"], res["extra_line"] = "per-role", PER_ROLE_LINE
        return res

    can_set = host in ("claude", "agy")
    stop = "allowed-host" if can_set else "allowed-values"
    head = LINES["host"] if can_set else LINES["values"]
    for i, (n, sw) in enumerate([(None, model_words)] + roles):
        if sw is None:
            continue
        spec = check_spec(sw, host)
        if spec is None:
            res["stop"], res["extra_line"] = stop, f"{head} {fmt_values(host)}"
            return res
        if n is None:
            res["model_spec"] = spec
        else:
            res["roles"][i - 1]["spec"] = spec
    return res


def render_spec(s):
    if not s:
        return None
    return " ".join(x for x in (s["model"], s["effort"]) if x)


def run_tests(path):
    rows = []
    for ln, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) != 4:
            sys.exit(f"{path}:{ln}: expected 4 tab-separated columns, got {len(cols)}")
        rows.append((ln, *cols))
    fails = 0
    for ln, name, host, args, expect in rows:
        got = parse(args, host)
        flat = {
            "stop": got["stop"], "goal": got["goal"],
            "roles": [r["name"] + (f" ({render_spec(r['spec'])})" if r["spec"] else "") for r in got["roles"]],
            "model": render_spec(got["model_spec"]), "extra": got["extra_line"],
            "dashboard": got["dashboard"], "dashboard_line": got["dashboard_line"],
        }
        want = json.loads(expect)
        diffs = [f"{k}: want {v!r} got {flat[k]!r}" for k, v in want.items() if flat.get(k, "<bad key>") != v]
        if diffs:
            fails += 1
            print(f"FAIL {name} (line {ln})\n     " + "\n     ".join(diffs))
        else:
            print(f"PASS {name}")
    print(f"{len(rows) - fails}/{len(rows)} passed, {fails} failed")
    return 1 if fails else 0


def main(argv):
    host, text, test, cases = "claude", "", False, CASES
    args = list(argv)
    while args:
        a = args.pop(0)
        if a == "--host":
            host = args.pop(0)
            if host not in ("claude", "agy", "nohost"):
                sys.exit("parse-spec: --host must be claude, agy, or nohost")
        elif a == "--test":
            test = True
        elif a == "--cases":
            cases = Path(args.pop(0))
        else:
            text = a
    if test:
        return run_tests(cases)
    print(json.dumps(parse(text, host), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
