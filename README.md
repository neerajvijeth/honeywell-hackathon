# AEGIS — Autonomous EnergyPlus Governance & Intelligence System

**A live, closed-loop building-energy PoC: real EnergyPlus co-simulation, driven by an open-source LLM agent layer over the Model Context Protocol, closing the loop from live sensor feedback to a real setpoint written back into the running simulation.**

Built for the Honeywell Hackathon. Full submission package — architecture document, quantitative savings dashboard, video shot script, and presentation deck — lives in [`submission/`](submission/).

---

## What this is

- A **React / TanStack Start** dashboard (repo root, `src/`) showing one managed building zone live — temperature, humidity, CO₂, occupancy, PMV comfort, HVAC status, and every decision the system makes.
- A **FastAPI backend** (`backend/`) that:
  - drives **real EnergyPlus** through a vendored **MCP** (Model Context Protocol) co-simulation server, with an automatic, transparently-surfaced fallback to a fast RC-thermal model if the co-sim container isn't running,
  - runs a **single combined Groq tool call** each decision tick that reasons about the zone from three independent perspectives (Energy / Comfort / Carbon) in one response, rotating across a pool of API keys,
  - scores those proposals with a **deterministic Supervisor** against tunable facility policy weights, gates the result through a **hard-isolated Safety Validator**, and only then writes the setpoint back into EnergyPlus.

The two halves are separate toolchains sharing one repo — there is no shared build step. See [`submission/ARCHITECTURE.md`](submission/ARCHITECTURE.md) for the full technical writeup (tool-calling design, prompt engineering, latency management, self-correction loops).

---

## Repository layout

```
/                       frontend (React / TanStack Start / Vite)
backend/                FastAPI backend
  app/                    application code (agents, safety, physics, orchestration, routers)
  energyplus_cosim/       the EnergyPlus <-> MCP co-simulation server + zone mapping
  vendor/EnergyPlus-MCP/  vendored MCP server + Docker build (gitignored — see setup below)
  models/                 baseline + AEGIS-optimized .idf building models
  scripts/                run_benchmark.py, export_optimized_idf.py, start_cosim.sh
  tests/                  156 automated tests
submission/             hackathon deliverables (architecture doc, dashboard, video script, presentation)
```

---

## Quick start

### Prerequisites

- Node.js + npm ([nvm](https://github.com/nvm-sh/nvm) recommended)
- Python 3.11+
- Docker Desktop — **only** needed for real EnergyPlus co-simulation; everything else runs without it (see [Physics engine](#physics-engine-real-energyplus-vs-rc-thermal-fallback) below)
- A [Groq API key](https://console.groq.com/keys) — optional; without one, every agent call gracefully falls back to a safe `hold` (see [Configuration](#configuration))

### 1. Frontend

```sh
npm i
npm run dev
```

Opens on the port Vite picks (confirmed `8080` in dev, not the `5173` default — check the terminal output).

### 2. Backend

The Python virtualenv **must not** live inside `backend/.venv` if this repo sits under an iCloud-synced folder ("Desktop & Documents") — a venv's tens of thousands of small files there can cause severe, intermittent I/O stalls. Keep it outside the repo:

```sh
python3 -m venv ~/.venvs/aegis-backend
source ~/.venvs/aegis-backend/bin/activate
pip install -r backend/requirements.txt
```

Copy the env template and fill in what you need (see [Configuration](#configuration) — the system runs with everything left blank, it just won't make real LLM calls):

```sh
cp backend/.env.example backend/.env
```

Run the backend:

```sh
cd backend
uvicorn app.main:app --reload --port 8000     # this exact port — CORS and the frontend both assume it
```

### 3. Run the tests

```sh
cd backend
python -m pytest -q                                             # full suite (156 tests)
python -m pytest tests/test_safety_and_rules.py -v               # one file
python -m pytest tests/test_commands.py::test_fallback_parse_unknown -v   # one test
```

Tests always force `PHYSICS_MODE=rc` and a blank `GROQ_API_KEY`/key-pool (see `backend/conftest.py`) — hermetic, no Docker container or real network calls required.

---

## Physics engine: real EnergyPlus vs. RC-thermal fallback

`PHYSICS_MODE=energyplus` is the default for the live server. If the co-sim container isn't reachable, the backend catches the failure and transparently falls back to a fast, pure-Python RC-thermal model — the app never crashes; check `GET /api/system/status` to see which is actually active.

**To run against real EnergyPlus:**

```sh
# One-time: build the vendored co-sim image (large — includes a real EnergyPlus install)
cd backend/vendor/EnergyPlus-MCP
docker build -t energyplus-mcp-dev -f .devcontainer/Dockerfile .devcontainer

# Every session: start the co-sim MCP server (polls until healthy)
cd backend
bash scripts/start_cosim.sh

# Then just run the backend normally — PHYSICS_MODE=energyplus is already the default
uvicorn app.main:app --reload --port 8000
```

Confirm it's live: `curl http://localhost:8000/api/system/status` should report `"mode": "energyplus"`.

The building model is a prepped DOE Reference Medium Office (`backend/models/AEGIS_MediumOffice.idf`). AEGIS actively manages **one** real room in that building (`backend/app/building/zone_defs.py` / `backend/energyplus_cosim/zone_map.py`) — the other real zones in the model are still fully, physically simulated by EnergyPlus, just not read or written by AEGIS.

---

## Configuration

Everything is set via `backend/.env` (see `backend/.env.example` for the full annotated template). The system is designed to degrade gracefully at every layer — every one of these can be left blank.

| Variable | What it controls |
|---|---|
| `LLM_PROVIDER` | `groq` (cloud, best quality, real rate limits) or `ollama` (fully local, zero cost/rate-limit, weaker judgment) — a hard switch, not a fallback chain |
| `GROQ_API_KEY` | Global Groq key, used if no per-zone key is configured |
| `GROQ_API_KEY_ZONE_1`…`_8` | Per-zone dedicated Groq keys — **must be from separate Groq accounts/orgs** to get independent rate-limit buckets. Whichever of these are filled in are pooled and rotated (LRU + cooldown) across every real decision call |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | Local Ollama connection, only read when `LLM_PROVIDER=ollama` |
| `PHYSICS_MODE` | `energyplus` (default) or `rc` — force one physics engine |
| `DECISION_TICK_SECONDS` | How often a real decision fires (default 900s / 15 real minutes = genuine 1x real-time, matching EnergyPlus's own 15-minute timestep) |
| `ZONE_TICK_SECONDS` | Physics tick cadence. **In EnergyPlus mode, don't lower this** — every call advances a full 15-simulated-minute timestep regardless of the interval, so a shorter interval just fast-forwards the simulation rather than adding granularity |
| `SCHEDULER_POLL_SECONDS` | How often the live loop wakes to check what's due (decoupled from the above — see architecture doc §7) |
| `GROQ_KEY_POOL_COOLDOWN_SECONDS` | How long a Groq key that just failed is skipped before being offered again |
| `ENABLE_CONDITIONAL_VERIFIER` | Whether a second, conditional Groq call double-checks the first when its output looks suspect (mode-collapse / low confidence) — default on |
| `CARBON_API_KEY` | Optional real grid-carbon-intensity API; blank uses a deterministic mock |

No key configured anywhere → every agent call fails fast and falls back to a safe `hold`; the control loop, safety validation, and physics simulation all keep running exactly as designed. This is a real, intentionally-supported operating mode, not a degraded demo.

---

## Regenerating the quantitative results

```sh
cd backend
GROQ_API_KEY="" python scripts/run_benchmark.py         # full simulated-week benchmark -> backend/benchmark_summary.json
GROQ_API_KEY="" python scripts/export_optimized_idf.py  # regenerates the AEGIS-optimized .idf model
```

`run_benchmark.py` runs three scenarios (rule-based baseline, the real deployed pipeline, and a free deterministic-heuristics stand-in for the LLM) over a full simulated week on the fast RC-thermal engine — independent of whichever physics engine the *live* server is using, so a full week finishes in seconds. See [`submission/savings_dashboard.html`](submission/savings_dashboard.html) for the results, including a three-policy-mode comparison (Comfort-First / Balanced / Max Savings) showing the tunable energy-vs-comfort tradeoff is real, not asserted.

---

## Submission deliverables

| Deliverable | Location |
|---|---|
| Source code | this repository |
| Baseline + AEGIS-optimized building models | `backend/models/*.idf` |
| Quantitative savings dashboard | [`submission/savings_dashboard.html`](submission/savings_dashboard.html) |
| System architecture document | [`submission/ARCHITECTURE.md`](submission/ARCHITECTURE.md) |
| PoC demo video shot script | [`submission/VIDEO_SCRIPT.md`](submission/VIDEO_SCRIPT.md) |
| Presentation (6 slides) | [`submission/presentation.html`](submission/presentation.html) — open in a browser and print to PDF |
| Deliverable-to-rubric index | [`submission/README.md`](submission/README.md) |

---

## Troubleshooting

- **Docker daemon not running** — `start_cosim.sh` will fail fast with a clear message; start Docker Desktop and retry. The backend falls back to RC-thermal automatically in the meantime.
- **Groq 429 rate limits** — expected occasionally if you're running the live server *and* the benchmark script at the same time against the same key pool; they don't share a budget-aware coordinator by design (separate processes). Space them out, or use a dedicated key for the benchmark.
- **Decision Log looks "stuck" after switching `PHYSICS_MODE`** — decision timestamps are the *simulated* clock, not wall-clock. EnergyPlus's simulated calendar and RC-thermal's (which tracks real time) are on very different scales, so old rows from one engine can outrank new rows from the other in a `ORDER BY t DESC` query on the same `aegis.db`. Safe to clear `backend/aegis.db` (a local SQLite dev database, not source) if this happens.
- **venv acting up** — don't debug it, delete and recreate per the setup steps above (and confirm it isn't sitting inside `backend/.venv` under an iCloud-synced path).
