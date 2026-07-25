# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

AEGIS — an autonomous building energy management demo. A React/TanStack Start frontend (dashboard UI) talks to a FastAPI backend (physics simulation + safety layer + multi-agent LLM decision-making) over REST and WebSocket. The two halves live in the same repo (`/` = frontend, `backend/` = backend) but are separate toolchains — there is no shared build step.

This project is connected to [Lovable](https://lovable.dev): commits pushed to the connected branch sync back into the Lovable editor. **Never force-push, rebase, amend, or squash already-pushed commits** — it rewrites history on Lovable's side and the user loses project history. Always create new commits.

## Commands

### Frontend (repo root)
```
npm i                  # install deps
npm run dev            # vite dev server — actual port is whatever Vite picks (confirmed 8080 in this env, not the 5173 default)
npm run build           # production build
npm run lint            # eslint .
npm run format           # prettier --write .
```
There is no frontend test runner configured (no `test` script, no test files).

### Backend (`backend/`)
The virtualenv **must not** live inside `backend/.venv`. If this repo is under a folder synced by iCloud Drive ("Desktop & Documents"), a venv's tens of thousands of small files there causes severe, intermittent stalls (multi-minute hangs, even `ECANCELED` I/O errors) — this was hit and fixed once already this session. Keep the venv outside the repo, e.g. `~/.venvs/aegis-backend`. If a venv ever misbehaves, don't debug it — delete and recreate:
```
python3 -m venv ~/.venvs/aegis-backend
source ~/.venvs/aegis-backend/bin/activate
pip install -r backend/requirements.txt
```

Run from `backend/` with that venv active:
```
python -m pytest -q                              # full suite
python -m pytest tests/test_safety_and_rules.py -v            # one file
python -m pytest tests/test_commands.py::test_fallback_parse_unknown -v   # one test
uvicorn app.main:app --reload --port 8000         # dev server (this exact port — CORS and the frontend's API_BASE both assume it)
python scripts/run_benchmark.py                    # full simulated-week benchmark -> backend/benchmark_summary.json
```
Tests always run with `GROQ_API_KEY` forced empty (set in `backend/conftest.py`) regardless of what's in `backend/.env` — several tests assert the no-key fallback behavior specifically, and none should make real network calls. To run the benchmark script without burning real API quota even when a real key is configured: `GROQ_API_KEY="" python scripts/run_benchmark.py`.

`backend/.env` (gitignored) holds `GROQ_API_KEY` / `CARBON_API_KEY` / `DATABASE_URL` / `PHYSICS_MODE`; `backend/.env.example` is the tracked template — never put a real secret in the `.example` file.

One test is known to be occasionally flaky under system load: `test_find_similar_cases_meets_10ms_budget_with_many_rows` in `test_memory.py` checks a median + bounded-tail-count, not a strict max, specifically because a single GC pause can blow a strict max() assertion without the code being any slower — if it fails, look at whether it's a real regression or just noise before "fixing" it further.

## Architecture

### Frontend
`src/services/mockData.ts` is the **single integration point** between the UI and the backend — every component under `src/components/aegis/` imports from it and nothing else touches the network. It exports the same store/hooks/types/actions it always has (`useStore`, `useStartSimulation`, `injectFault`, `setWeights`, `setMode`, `dismissAlert`, `sendChat`, `zoneState`, `useFlash`) so components never needed to change; internally it now does an initial REST fetch (zones/metrics/decisions/near-misses/comparison/policy-weights/safety-limits/alerts) plus a live WebSocket subscription (`ws://localhost:8000/ws/live`) for `zones`/`feed`/`metrics`/`near_miss`/`alert` push messages. Backend base URL is hardcoded as `http://localhost:8000` at the top of that file.

One frontend component was deliberately touched beyond `mockData.ts`: `ConfigPanel.tsx`'s hardcoded Tier-2 safety-limits array was replaced with a `useStore((s) => s.safetyLimits)` read (same field names, zero JSX/prop changes) — otherwise those limits could never be live data at all.

The Decision Log's list endpoint is intentionally lightweight (no trajectory arrays); `mockData.ts` fetches full detail-per-row up front (`loadFullDecisions`) rather than on click, so `DecisionLog.tsx`'s existing click-to-open-dialog behavior (which reads straight off the row object already in the store) needed no changes.

### Backend (`backend/app/`)
Everything downstream of a proposed HVAC action passes through **two independent, deliberately-isolated config tiers** (`app/models.py`, enforced by `app/routers/config.py`):
- `policy_weights` (energy/comfort/carbon/cost %, no auth) — read **only** by `SupervisorAgent`'s scoring, never by safety.
- `safety_limits` (per-zone-type temp/humidity/CO2/cycling bounds, PUT requires `role: "facility_engineer"`) — read **only** by `SafetyValidator`, never by scoring beyond pass/fail.

This isolation is load-bearing and tested directly (e.g. `test_100pct_energy_weights_cannot_bypass_safety_violation`): a 100%-energy policy must never be able to talk `SafetyValidator` into approving an unsafe action.

Decision flow for a single zone, each control-loop tick (`app/orchestration/tiers.py: run_zone_decision`):
1. **Tier 1** (`classify_tier`) — if the zone is already outside `safety_limits` or faulted, skip the LLM entirely: `RuleBasedController` proposes "hold," `SafetyValidator` checks it, done. Sub-10ms, zero LLM calls (verified: `app/safety/*` contain no `groq`/`langchain` imports at all).
2. **Tier 2** — otherwise, `app/agents/graph.py`'s LangGraph pipeline runs: `compute_zone_features` (compact features, never raw sensor state) → `EnergyAgent`/`ComfortAgent`/`CarbonAgent` in parallel via `asyncio.gather` (each is an LLM call through `app/agents/llm_client.py` with a hard timeout + one retry, falling back to a "hold" proposal on any failure — this fallback is what makes the whole system safe to run with no `GROQ_API_KEY` at all, which is this repo's default state) → `SupervisorAgent.decide()` picks the highest-**scoring safe** proposal, never blends multiple proposals into one action.
3. **Tier 3** (`app/orchestration/forecast.py`) — a background poll independent of the live loop's timing, watching weather/carbon forecasts and proactively pulling a zone into Tier 2 ahead of a predicted event.

`SupervisorAgent.score_proposal` normalizes each objective (energy/comfort/carbon/cost) by an empirically-calibrated constant before applying weights (`ENERGY_NORM_KWH` etc. in `app/agents/supervisor.py`) — without this, raw energy deltas (~0.05 kWh per decision) numerically dominate raw comfort deltas (~0.015 PMV) regardless of weight, silently making the Tier-1 policy sliders inert. This was a real bug found via the Step-12 benchmark, not a hypothetical; if you touch this scoring function, re-run a multi-mode comparison (Balanced vs Comfort-First vs Max Savings) and confirm the outcomes actually differ before considering it fixed.

`app/fault/service.py`'s `SensingEngine` is a transparent proxy around the physics engine: it intercepts only `read_zone_state` to serve a sensor-fault-corrected reading (stuck/missing pattern injected via `POST /api/fault/inject`, independently re-confirmed each read by `AnomalyDetector`, corrected via a healthy same-type sibling zone or last-known-good) while every other call (`step`, `simulate_forward`, `write_setpoint`, ...) passes straight through untouched — true physics is never affected by a sensor-layer fault, only what the control loop perceives is. Every consumer (features, tiers, memory, decision log) is handed this proxy rather than the raw engine, so none of that code has any fault-awareness of its own.

`app/building/engine.py` selects the physics engine from `PHYSICS_MODE` (`app/config.py`): **`"energyplus"` is now the default** for the real running server — real EnergyPlus co-simulation via MCP (`app/building/energyplus_engine.py: EnergyPlusEngine`), talking to a co-sim MCP server (`backend/energyplus_cosim/`, vendored client `backend/vendor/EnergyPlus-MCP/`) started separately in Docker via `scripts/start_cosim.sh` and reached at `COSIM_MCP_URL` (default `http://localhost:8765/mcp`). If that server is unreachable, `engine.py` catches the failure and falls back to `"rc"` (`app/building/rc_thermal.py`, a 1R1C lumped-thermal-mass model) with a clear reason surfaced at `GET /api/system/status` — it never crashes the app. **The test suite forces `PHYSICS_MODE=rc`** (`backend/conftest.py`), so tests never require the container. `EnergyPlusEngine` exposes the exact same surface as `RCThermalEngine` (`list_zones`/`read_zone_state`/`read_energy_meters`/`write_setpoint`/`step`/`simulate_forward`) so nothing downstream (agents, safety, tiers, memory, decision log) is aware which engine is live; it also reuses an internal `RCThermalEngine` purely for the counterfactual lookahead (`simulate_forward`, the "what-if-we-held" comparison), seeded from the live EnergyPlus reading — the actually-executed trajectory is always real EnergyPlus. Both engines drive the same 8 zones the frontend expects (`app/building/zone_defs.py`); grid carbon intensity isn't an EnergyPlus quantity so it always comes from `app/building/weather.py` (hash-seeded jitter — deterministic synthetic weather so the same simulated minute always returns the same value, which matters for the counterfactual replay being a fair comparison) regardless of engine.

To run against real EnergyPlus: build the vendored container once (`docker build -t energyplus-mcp-dev -f backend/vendor/EnergyPlus-MCP/.devcontainer/Dockerfile backend/vendor/EnergyPlus-MCP/.devcontainer`), then `backend/scripts/start_cosim.sh` (polls `/health` until the co-sim MCP server is up), then run the backend normally with `PHYSICS_MODE=energyplus` (or unset, since it's the default). The building model is a prepped DOE Reference Medium Office IDF (`backend/models/AEGIS_MediumOffice.idf`, produced by `energyplus_cosim/model_prep.py` — autosized, full weather-year run period, 15-min timestep to match AEGIS's control cadence, CO2 balance enabled). Inside the container, `energyplus_cosim/cosim_server.py` exposes the closed loop as MCP tools (`start_session`/`get_state`/`set_setpoint`/`advance`/`stop_session`); `cosim_session.py` runs EnergyPlus in a background thread that pauses in an end-of-timestep callback and hands control to AEGIS each tick — every callback is wrapped so a Python-side error can never abort the native EnergyPlus run.

`app/orchestration/counterfactual.py` (`simulate_action_vs_baseline`) — "chosen action" vs. "held instead," same short window, decision-time data only, no lookahead bias — is shared by three otherwise-separate features that all need it: Step 8's decision log (baseline/actual trajectories), Step 7's memory (predicted-vs-actual for the daily reflection job), and Step 12's benchmark scoring.

`app/main.py`'s lifespan builds one `ControlLoop` (`app/orchestration/loop.py`) wrapped in a `LiveRunner` (`app/orchestration/live_runner.py`) that actually runs as a background asyncio task broadcasting over `/ws/live` — this is the one place all the per-feature hooks (memory recorder, decision logger, near-miss logger, live reasoning-feed broadcaster) get composed together (`app/orchestration/compose.py`) and attached to a single `on_decision` callback; none of those individual modules know about each other.

`app/benchmark/` runs the same real `SupervisorAgent`/`SafetyValidator`/tier-dispatch code as the live system, but swaps in `deterministic_agents.py` (heuristic stand-ins matching each real agent's system prompt, with estimated deltas computed via the real physics counterfactual helper, not fabricated) instead of live LLM calls — because a full simulated week of real Groq calls at this benchmark's cadence is ~14,000 requests. If a real `GROQ_API_KEY` is configured, the "as deployed" scenario specifically spot-checks the real LLM path over a much shorter window (1 simulated day) rather than the full week, precisely to avoid that cost.

`app/db.py` has two different session accessors — `get_session()` (a generator, only valid via FastAPI `Depends()`) and `session_factory()` (a plain callable returning a context-manager `Session`, for the many non-request-scoped consumers — `SafetyValidator`, memory, decision log, commands — that need `with session_factory() as session:`). Passing the wrong one to a non-FastAPI consumer is a real mistake that's been made and fixed once already.

Zone-type strings (`"Open Floor / Core"`, etc.) contain `/`, which breaks path-param routing even URL-encoded (ASGI servers decode `%2F` back to `/` before the router matches segments) — REST paths use slugs instead (`app.models.ZONE_TYPE_TO_SLUG`/`SLUG_TO_ZONE_TYPE`), with both `zoneType` and `zoneTypeSlug` returned in responses.
