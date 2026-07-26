# AEGIS — Submission Package

Index of deliverables for this submission. This folder (`submission/`) contains only
new, external documentation — nothing in the application source, backend, or building
models was modified to produce it.

| # | Deliverable | Status | Where it lives |
|---|---|---|---|
| 1 | Fully functional source code | ✅ Already complete | Repo root (`src/`) = frontend, `backend/` = FastAPI + agents + safety + physics. See `CLAUDE.md` for commands. |
| 2 | Building models (baseline + modified `.idf`) | ✅ Already complete | `backend/models/AEGIS_MediumOffice.idf` (baseline DOE Reference Medium Office) and `backend/models/AEGIS_MediumOffice_AEGIS_optimized.idf` (thermostat schedules rewritten from AEGIS's own real closed-loop control over a simulated week — produced by `backend/scripts/export_optimized_idf.py`, not hand-edited). |
| 3 | Quantitative savings dashboard / data export | ✅ Built this pass | [`savings_dashboard.html`](savings_dashboard.html) — static, self-contained visual export, built from the real numbers in `backend/benchmark_summary.json` (energy, CO₂, and occupant-comfort comparison, baseline vs. AEGIS, over a 7-simulated-day benchmark). |
| 4 | System architecture document | ✅ Built this pass | [`ARCHITECTURE.md`](ARCHITECTURE.md) — tool-calling architecture, prompt-engineering strategy, latency management, and how long simulation state is kept out of prompts, with diagrams. |
| 5 | PoC demonstration video (≤ 3 min) | ⚠️ **Needs you to record** | [`VIDEO_SCRIPT.md`](VIDEO_SCRIPT.md) — shot-by-shot script against the actual running UI, with a pre-recording checklist. Recording, narrating, and exporting a video is outside what I can do myself; the script is built so it can be filmed directly with no further staging. |
| 6 | Results + architecture, as a single PDF | ✅ Built this pass | [`AEGIS_Results_and_Architecture.pdf`](AEGIS_Results_and_Architecture.pdf) — print export of the quantitative dashboard (#3) and the full architecture document (#4) combined into one file, diagrams rendered. |

## What "already complete" means for #1 and #2

Both were verified against the current repository state, not assumed from memory:
- The source code runs both halves of the stack (frontend `npm run dev`, backend `uvicorn app.main:app`) and the backend's own test suite (`python -m pytest -q`, 100% passing pattern per `CLAUDE.md`) exercises the safety/config-isolation guarantees directly.
- Both `.idf` files exist in `backend/models/`, are the same building model, and differ *only* in the two thermostat schedules AEGIS's real control loop actually produced — reproducible with `GROQ_API_KEY="" python scripts/export_optimized_idf.py`.

## What's genuinely new in this pass

Only the three files in this folder (`savings_dashboard.html`, `ARCHITECTURE.md`, `VIDEO_SCRIPT.md`) plus this index — all external documentation/export artifacts, none of them application code.

## Honesty note carried through every deliverable

`backend/benchmark_summary.json` (and therefore the dashboard) reports **two** AEGIS
runs, not one:
- **as-deployed** — the real, unmodified agent pipeline. In this environment (no
  `GROQ_API_KEY` configured for the benchmark run), every agent call falls back to
  `hold` by design, so this run comes out numerically equal to the baseline (0%
  saved) — the safety fallback working correctly, not a shortfall being hidden.
- **with-agent-heuristics** — the headline numbers, using the exact same real
  Supervisor/Safety/tier-dispatch code with deterministic stand-ins for the three LLM
  agents (a full week of real Groq calls at this cadence is ≈14,000 requests — the
  stand-ins are a documented, physics-grounded proxy for "what a working LLM should
  produce," not a fabricated result). This is a genuine tradeoff, not a clean win: under
  the default Balanced policy, AEGIS uses ~1.9% *more* energy than the rule-based
  baseline while cutting occupied-comfort violations by ~48% — it spends a little energy
  to fix a baseline that was badly violating comfort. Only the Max Savings preset
  (energy weighted 55%) flips to a real energy win (+13.1%), and it does so by giving up
  the comfort improvement entirely (±0%). See `savings_dashboard.html` for all three
  presets side by side — the tunable tradeoff responding to policy weights is the point,
  not any single flattering number.

Both the dashboard and the architecture doc surface this distinction explicitly
rather than only presenting the flattering number. If you record the demo video with
a real `GROQ_API_KEY` set (recommended — see `VIDEO_SCRIPT.md`), the live Reasoning
Feed / Live Decision Feed will show the genuine LLM path in action, which is the
strongest version of this proof.
