# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

The author and other developers running `/agent-team --dashboard` from this public repository in Claude Code or Antigravity (`agy`). They open the dashboard locally in a browser tab or side window to watch live multi-agent runs as they happen and to replay or manage saved runs afterward.

## Product Purpose

Give developers an opt-in, local, read-only live view of an `/agent-team` run. Make live team activity immediately legible at a glance: which agents are queued, running, done, stalled, or errored, and how they connect to the files they read, edit, and write in the interactive graph, alongside tokens, estimated cost, tool errors, and run history.

## Positioning

Zero-dependency, zero-network, read-only observability built directly into the `/agent-team` skill: stdlib Python 3.12 and a single self-contained HTML file served on `127.0.0.1` that tails host transcripts without modifying them, adding model tokens, or making API calls.

## Operating Context

- Launched on demand by `/agent-team <goal> --dashboard` on Claude Code or `agy` (Linux-first), served at `http://127.0.0.1:8765/`.
- Connects via Server-Sent Events (SSE) for live updates; supports switching to and replaying saved runs, returning to live view, picking among recently active sessions, and deleting saved runs.
- Viewed alongside an IDE or terminal during active coding sessions, so both light and dark system themes must work cleanly.

## Capabilities and Constraints

- Single self-contained HTML/CSS/JS file (`dashboard/static/index.html`) served by stdlib Python (`dashboard/server.py`) with strict Content-Security-Policy nonces (`__CSP_NONCE__`) and CSRF/auth token (`__DASH_TOKEN__`).
- Zero external network requests, zero CDNs, zero external fonts or npm packages.
- Must support both light and dark modes (`prefers-color-scheme`).
- Must preserve all existing functionality and interactive graph behavior: live SSE updates, session/run picker, status banners, summary metrics (tokens, estimated cost, agent counts, run timer/status), agents table with row selection, interactive SVG agent-and-file relationship graph with keyboard navigation and legend, agent detail side panel (metadata, files touched, errors), and saved runs list (replay, back to live, delete).
- Must keep existing dashboard tests passing (`dashboard/tests/`).

## Evidence on Hand

- Existing implementation: `dashboard/static/index.html`, `dashboard/server.py`, `dashboard/collector.py`, `dashboard/store.py`, `dashboard/pricing.json`.
- Real fixture transcripts for both Claude Code (`dashboard/tests/fixtures/basic/`) and `agy` (`dashboard/tests/fixtures/agy/`).
- Documentation: `dashboard/README.md`, `README.md`.

## Product Principles

1. **Activity first.** Agent states (running, stalled, error, done, queued) and the agent-to-file relationship graph are the primary signal during a live run.
2. **Self-contained and local.** No external assets, CDNs, or network calls beyond `127.0.0.1`; everything ships in one fast, inspectable file.
3. **Calm precision, never noise.** High scanability for live monitoring; errors and stalls stand out unmistakably without visual clutter.
4. **Full fidelity in both themes.** Light and dark modes are equally first-class citizens.

## Accessibility & Inclusion

- Preserve semantic landmarks, skip link, ARIA live regions (`role="status"`, `aria-live="polite"`), keyboard-navigable SVG agent nodes (`Enter`/`Space`), visible focus rings (`:focus-visible`), `prefers-reduced-motion` support, and readable contrast in both light and dark modes.
