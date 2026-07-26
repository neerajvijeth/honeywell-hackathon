# AEGIS — Autonomous EnergyPlus Governance & Intelligence System

> 📁 **Project demo video, presentation (PPT), and architecture document:** [Google Drive folder](https://drive.google.com/drive/folders/11-A_V8vxAOLrvm7HLJuNZ84L2lL0M6UF?usp=sharing)

**A live, closed-loop building-energy PoC: real EnergyPlus co-simulation, driven by an open-source LLM agent layer over the Model Context Protocol, closing the loop from live sensor feedback to a real setpoint written back into the running simulation.**

Built for the Honeywell Hackathon. Full submission package — architecture document, quantitative savings dashboard, video shot script, and presentation deck — lives in [`submission/`](submission/).

---

## What this is

- A **React / TanStack Start** dashboard (repo root, `src/`) showing one managed building zone live — temperature, humidity, CO₂, occupancy, PMV comfort, HVAC status, and every decision the system makes.
- A **FastAPI backend** (`backend/`) that:
  - drives **real EnergyPlus** through a vendored **MCP** (Model Context Protocol) co-simulation server, with an automatic, transparently-surfaced fallback to a fast RC-thermal model if the co-sim container isn't running,
  - runs a **single combined LLM tool call** each decision tick that reasons about the zone from three independent perspectives (Energy / Comfort / Carbon) in one response — Groq's cloud API by default (rotating across a pool of keys), or a fully local Ollama model with zero external calls (see [Running fully local](#running-fully-local-groq-vs-a-local-ollama-model) below),
  - scores those proposals with a **deterministic Supervisor** against tunable facility policy weights, gates the result through a **hard-isolated Safety Validator**, and only then writes the setpoint back into EnergyPlus.

The two halves are separate toolchains sharing one repo — there is no shared build step. Full technical writeup right below; the same content also lives standalone as the hackathon deliverable at [`submission/ARCHITECTURE.md`](submission/ARCHITECTURE.md).

---

## Architecture

_Tool-calling design (EnergyPlus's own MCP protocol *and* the agent's LLM tool-calling), prompt engineering strategy, latency management, self-correction loops, and config isolation — describing the system as implemented in this repository: every module and file path referenced below exists in the codebase as written._

AEGIS actively manages **one real room** in the DOE Reference Medium Office building (scoped down 2026-07-25 from 8 rooms specifically to cut per-decision LLM call volume and Groq rate-limit exposure — see §6 below); the other 14 real zones in that building are still fully, physically simulated by EnergyPlus, AEGIS simply no longer reads or writes them.

### 1. System overview

```mermaid
flowchart LR
    subgraph FE["Frontend — React / TanStack Start"]
        UI[Dashboard UI]
    end

    subgraph BE["Backend — FastAPI (backend/app)"]
        WS[["/ws/live<br/>WebSocket broadcaster"]]
        REST[["REST routers<br/>zones · decisions · config · fault · benchmark"]]
        LOOP["LiveRunner / ControlLoop<br/>(orchestration/live_runner.py, loop.py)"]
        TIERS["Tier dispatch<br/>(orchestration/tiers.py)"]
        SAFETY["SafetyValidator<br/>(safety/validator.py)"]
        SUP["SupervisorAgent<br/>(agents/supervisor.py)"]
        COMBINED["combined_call.propose_combined<br/>(agents/combined_call.py)"]
        POOL[("Groq key-pool<br/>LRU + cooldown")]
        MEM[("Memory store<br/>SQLite, no embeddings")]
        DLOG[("Decision log<br/>SQLite")]
    end

    subgraph SIM["Physics layer — real EnergyPlus"]
        SENS["SensingEngine proxy<br/>(fault/service.py)"]
        EPLUS["EnergyPlusEngine<br/>(building/energyplus_engine.py)"]
        RC["RCThermalEngine<br/>(fallback + counterfactual + benchmark)"]
        MCP["EnergyPlus co-sim MCP server<br/>(Docker, energyplus_cosim/)<br/>start_session · get_state · set_setpoint · advance"]
    end

    UI <--> |REST fetch on load| REST
    UI <--> |live push| WS
    WS --> LOOP
    REST --> DLOG
    REST --> MEM
    LOOP --> TIERS
    TIERS --> SAFETY
    TIERS --> COMBINED
    COMBINED --> POOL
    COMBINED -.one tool call.-> GROQ["Groq — forced tool-calling<br/>(propose_all_three)"]
    COMBINED --> SUP
    TIERS --> SENS
    SENS --> EPLUS
    SENS --> RC
    EPLUS <-->|Model Context Protocol| MCP
    LOOP --> MEM
    LOOP --> DLOG
```

Frontend and backend are separate toolchains in one repo. `src/services/mockData.ts` is the single integration point on the frontend: one REST fetch on load, one WebSocket subscription (`/ws/live`) thereafter. No frontend component talks to the network directly — and none of it needed to change when AEGIS was scoped down to one zone, because it was already zone-count-agnostic (driven entirely by whatever `GET /api/zones` and the live feed report).

On the backend, `app/main.py`'s `lifespan` builds exactly one `ControlLoop` wrapped in a `LiveRunner` background task; every per-feature hook (memory recorder, decision logger, near-miss logger, live reasoning-feed broadcaster) is composed onto its single `on_decision` callback (`orchestration/compose.py`) — each hook module stays single-purpose and unaware of the others.

---

### 2. The decision loop: three tiers, one safety gate

Every zone, every control-loop tick, goes through the same dispatch (`orchestration/tiers.py: run_zone_decision`):

```mermaid
flowchart TD
    START(["Zone tick"]) --> CLASSIFY{classify_tier}
    CLASSIFY -->|"outside safety_limits<br/>or sensor-faulted"| T1["Tier 1 — RuleBasedController<br/>proposes 'hold' / correct.<br/>LLM never invoked. Sub-10ms."]
    CLASSIFY -->|"nominal state"| T2["Tier 2 — combined single-call decision"]
    T2 --> FEAT["compute_zone_features<br/>(compact bundle, never raw sensor history)"]
    FEAT --> COMB["propose_combined() —<br/>ONE Groq tool call, three personas<br/>(Energy/Comfort/Carbon) in one response"]
    COMB --> VERIFY{"maybe_verify() —<br/>mode-collapse or low-confidence?"}
    VERIFY -->|no, proposals look independent| SUPER
    VERIFY -->|yes — rare| RECHECK["one more Groq call:<br/>reviews its own 3 proposals,<br/>revises if collapsed"]
    RECHECK --> SUPER["SupervisorAgent.decide()<br/>deterministic weighted scoring —<br/>picks ONE proposal, never blends"]
    SUPER --> VALIDATE
    T1 --> VALIDATE{"SafetyValidator<br/>(reads safety_limits ONLY)"}
    VALIDATE -->|approved| APPLY["engine.write_setpoint()<br/>— the only place a decision<br/>reaches EnergyPlus"]
    VALIDATE -->|blocked| LOG["Logged as Blocked —<br/>engine untouched"]
    APPLY --> HOOKS["on_decision hooks:<br/>memory · decision log · near-miss · live feed"]

    FORECAST["Tier 3 — background forecast poll<br/>(orchestration/forecast.py)<br/>independent of live-loop timing"] -.->|"proactively escalates<br/>a zone to Tier 2 ahead<br/>of a predicted event"| T2
```

- **Tier 1 (hard-limit response, milliseconds).** If the zone is already outside `safety_limits` or sensor-faulted, the LLM is skipped entirely — `app/safety/*` contains no `groq`/`langchain` import at all, confirmed structurally, not just by convention.
- **Tier 2 (LLM path, typically 1 call).** `propose_combined()` (§3a) replaces what used to be 3 separate parallel Groq calls with one, still returning 3 independently-reasoned named proposals. `SupervisorAgent.decide()` is **not itself an LLM call** — it is a deterministic weighted-scoring function that reads only `policy_weights`, gates every candidate through `SafetyValidator` (which reads only `safety_limits`), and picks the single highest-scoring **safe** proposal. This two-tier config isolation is load-bearing and directly tested (`test_100pct_energy_weights_cannot_bypass_safety_violation`): no policy configuration can talk safety into approving an unsafe action.
- **Tier 3 (forecast escalation).** A background poll (`orchestration/forecast.py`), decoupled from the live loop's own timing, watches weather/carbon forecasts and proactively pulls the zone into Tier 2 ahead of a predicted event.

If every Tier-2 proposal ends up rejected by `SafetyValidator`, the Supervisor's own fallback resolves to `RuleBasedController` — so the *executed* action in that case is, correctly, also LLM-free, even though the agents were consulted. (Step 13's rate-limit router, `orchestration/router.py`, still exists in the codebase but is presently inactive by config — see §6; the combined-call redesign is now the primary lever for call-volume reduction instead.)

---

### 3. Tool-calling architecture

AEGIS uses tool-calling / MCP in two structurally different places:

#### 3a. Agent decisions → one combined structured tool call (`app/agents/combined_call.py`)

Where earlier iterations ran `EnergyAgent`/`ComfortAgent`/`CarbonAgent` as 3 separate parallel Groq calls, `propose_combined()` now asks all three in **one** call:

- **Schema** (`schemas.COMBINED_PROPOSAL_TOOL_SCHEMA`): a single tool, `propose_all_three`, whose JSON-schema parameters are an object with exactly three keys — `"energy"`, `"comfort"`, `"carbon"` — each shaped like the original per-agent proposal (`proposed_action`, `magnitude`, `reasoning`, three estimated deltas, `confidence`). The schema deliberately has **no `agent` field anywhere** — persona identity comes from which fixed key the app reads, never from anything the model writes, a stronger version of the pre-existing "never trust the model to self-report identity" rule (`agent`/`zone_id` on `AgentProposal` were always app-assigned, never model output).
- **Prompt**: the system prompt concatenates the three real, already-distinct persona prompts (`energy_agent.SYSTEM_PROMPT` etc.) under one instruction that the model must answer as all three *independently*, not pre-average or pre-compromise between them — that remains the deterministic Supervisor's job downstream, unchanged.
- **Self-correction backstop (`maybe_verify()`)**: a single sampling pass answering as three personas carries a real mode-collapse risk — nothing stops the model from returning three near-identical proposals. Rather than spending a second Groq call on *every* tick to guard against this, `maybe_verify()` only fires when a concrete signal is present — the three proposals landing on the same action with near-identical magnitude, or any one's confidence below a threshold — and shows the model its own three proposals to confirm or revise them. Typical-case call volume stays at **1**; the rare suspect tick costs 2. A failure in this backstop just keeps the original proposals — it can never become a new point of failure.
- **Key rotation**: each call acquires a Groq API key from a small LRU-with-cooldown pool (`agents/key_pool.py`) built from whichever `GROQ_API_KEY_ZONE_N` environment slots are filled in — a key that just failed is skipped for a cooldown window rather than retried immediately, and the pool fails open (never raises) if every key happens to be cooling down at once.

`orchestrator.run_agents_for_zone` is now a one-line wrapper around `propose_combined()` — `graph.py`/`tiers.py`/`supervisor.py`/`SafetyValidator`/the decision log/the frontend are all completely unaffected by this change, because every one of them was already generic over `list[AgentProposal]`, never hard-coded to "exactly 3 separate calls."

#### 3b. Building control → EnergyPlus via the Model Context Protocol (`backend/energyplus_cosim/`)

The physics side is genuinely **MCP** — `backend/vendor/EnergyPlus-MCP` is an MCP server, and `app/building/mcp_cosim_client.py` is the MCP client. EnergyPlus itself is exposed as MCP tools (`start_session`, `get_state`, `set_setpoint`, `advance`, `stop_session`), served by a co-simulation server running in Docker and reached at `COSIM_MCP_URL`. `EnergyPlusEngine` wraps these MCP tool calls behind the exact same interface (`list_zones`/`read_zone_state`/`read_energy_meters`/`write_setpoint`/`step`/`simulate_forward`) as the pure-Python `RCThermalEngine`, so nothing upstream — agents, safety, tiers, memory, decision log — is aware which physics backend is actually live, or that MCP is involved at all. Internally, EnergyPlus runs in a background thread that pauses in an end-of-timestep callback and hands control to AEGIS each tick; every callback is wrapped so a Python-side error can never abort the native EnergyPlus run. If the co-sim server is unreachable, `building/engine.py` catches the failure and transparently falls back to the RC-thermal model, surfaced (never hidden) at `GET /api/system/status` — this is what makes local development and the automated test suite possible without a running EnergyPlus container, while the live/demo system runs on real EnergyPlus.

`EnergyPlusEngine` also keeps an internal `RCThermalEngine`, seeded from the live EnergyPlus reading, purely to run the **counterfactual lookahead** ("what if we'd held instead") — the actually-executed trajectory recorded everywhere else is always real EnergyPlus.

**Two independent tool-calling/MCP surfaces, one closed loop:** the agent's own Groq tool-calling decides *what* to do; the EnergyPlus MCP protocol is *how* that decision physically reaches the simulated building and *how* the next tick's sensor feedback comes back. Neither is aware of the other's existence — `EnergyPlusEngine` and `propose_combined()` never call each other directly, they're composed by `orchestration/tiers.py`.

#### 3c. Provider choice: Groq (default) vs. local Ollama

Every LLM call in AEGIS — the combined agent proposal (§3a), the Supervisor's phrasing, and NL command parsing — is routed through `app.config.LLM_PROVIDER`, a **hard switch** between two backends (`app/agents/llm_client.py`), not an automatic fallback chain (a Groq-then-local cascade was tried and removed: routing multiple zones' fallback traffic at one local Ollama instance with no app-side concurrency limit caused ~79% client-side timeouts):

- **`groq`** (this submission's default) — OpenAI-style forced tool-calling against Groq's cloud API. Best decision quality, sub-second latency, subject to Groq's per-key rate limits (mitigated by the key-pool rotation above).
- **`ollama`** — a fully local model served by [Ollama](https://ollama.com), using JSON-schema-constrained generation (`format`) via Ollama's native `/api/chat` rather than tool-calling — tool-calling was tested against small local models (qwen2.5 3B/7B) and found unreliable, with the model inventing argument keys outside the defined schema. Zero API cost, zero external rate limit, no data leaves the machine; concurrency is bounded app-side (`OLLAMA_MAX_CONCURRENT_CALLS`, an `asyncio.Semaphore` in `llm_client.py`) and AI is scoped to an explicit zone allowlist (`AI_ENABLED_ZONE_IDS`) to bound local-compute load.

**Why this submission runs on Groq:** not an architectural requirement — a real hardware constraint of the machine this was built and demoed on. The local path is fully implemented and tested, but a small model on modest consumer hardware is genuinely slower: `qwen2.5:3b` (the default local model, chosen specifically for its small footprint) measured at 15–24s per structured call on an 8GB Apple M2, versus Groq's sub-second response. `LOCAL_LLM_TIMEOUT_SECONDS` (default 45s) reflects that measurement directly rather than an optimistic guess — still trivial against the control loop's 900s real-time decision cadence, but not something to demo live against a rate-limited stopwatch.

**The production model itself is portable, not Groq-locked.** The reasoning agents and Supervisor phrasing use `llama-3.1-8b-instant` (Meta's open-weight Llama 3.1 8B Instruct, served by Groq's inference infrastructure); NL command parsing uses `openai/gpt-oss-20b` (OpenAI's open-weight gpt-oss-20b). Both are downloadable and runnable entirely locally via Ollama on a machine with sufficient RAM/GPU headroom — `ollama pull llama3.1:8b` or `ollama pull gpt-oss:20b`, then `OLLAMA_MODEL=llama3.1:8b` (etc.) in place of the default `qwen2.5:3b`. A locally-pulled model is typically a quantized build of the same base weights, not a byte-identical reproduction of Groq's own hosted inference, so expect similar rather than guaranteed-identical judgment quality. Full switch-over instructions are in [Running fully local](#running-fully-local-groq-vs-a-local-ollama-model) below.

---

### 4. Self-correction loops

Named explicitly, since this is a core piece of the system's agentic-autonomy story, not incidental error handling:

| Loop | Where | What it catches |
|---|---|---|
| Retry-with-corrective-feedback | `llm_client.call_structured` | A timeout or schema-invalid response gets the *specific* failure reason fed back to the model ("Your previous response was invalid: {error}...") for one corrective retry — not a blind "try again." |
| Key-pool rotation + cooldown | `agents/key_pool.py` | A key that just failed (e.g. rate-limited) is skipped for a cooldown window rather than hit again immediately; the pool fails open rather than blocking if every key is cooling down. |
| Conditional verifier pass | `combined_call.maybe_verify()` | The model reviewing and correcting its *own* prior output when it shows a concrete sign of degradation (mode collapse / low confidence) — a genuine second look, not a decorative second call. |
| All-or-nothing hold fallback | `combined_call.propose_combined` (except branch) | Any unrecoverable failure (call failure, malformed response) degrades to three well-typed, zero-impact `hold` proposals — never an exception reaching the control loop. |
| Deterministic Supervisor/Safety net | `agents/supervisor.py`, `safety/validator.py` | Even a degraded/failed LLM path still passes through real deterministic scoring and safety gating; if every candidate is rejected, `RuleBasedController` is the final, always-safe fallback. |

Each layer is independently testable and independently tested (`tests/test_combined_agent.py`, `tests/test_key_pool.py`) — the system's resilience isn't a single try/except, it's several narrow, composable ones.

---

### 5. Prompt engineering strategy

- **Three narrow personas, concatenated, not blended, into one call.** Each persona's system prompt (`agents/energy_agent.py`, `comfort_agent.py`, `carbon_agent.py` — kept as standalone modules, reused by `combined_call.py` rather than duplicated) still states its own single objective; the combined prompt's *only* addition is an instruction to answer as all three independently in one response, and an explicit "don't pre-compromise" reminder, since compromise is the deterministic Supervisor's job.
- **Structured output over free text wherever a decision depends on it.** `call_structured` is used for anything that affects control (proposals, NL command parsing); `call_free_text` is reserved for **non-decision-affecting phrasing only** — the Supervisor's one-sentence plain-English explanation of a decision that has *already* been finalized (`phrase_explanation`, called strictly *after* `decide()` returns, so it structurally cannot influence the decision it's describing). Example, captured from a real live run of this system: *"Pre-cooling the Perimeter Office by 1.5 °C now lowers the zone's peak load during the anticipated carbon spike in the next 3 hours, thereby reducing grid CO₂ emissions."*
- **Memory and forecast context are injected as prompt text, not fine-tuning.** A zone's `memory_hint` (§6) and `learned_comfort_offset` (from a nightly reflection job) ride into `ZoneFeatures` and appear as an extra line in the same compact prompt the combined call already sends — a working, in-context form of experience without any model retraining.

---

### 6. Handling long simulation state without long prompts

EnergyPlus / RC-thermal state per zone includes continuous history (temperature, setpoint, occupancy, energy traces). None of it reaches an LLM directly.

- **Feature engineering compresses, never forwards raw history** (`agents/features.py: compute_zone_features` / `format_features_prompt`). The combined call receives a fixed ~8-line text block for the zone — current temp/setpoint/outdoor temp, PMV, cooling-demand fraction, occupancy now + 30-minute forecast, CO₂, energy intensity, a 3-hour grid-carbon low/high, minutes to next booking, and one line of memory precedent. Raw `ZoneDynamicState`/history arrays are never constructed into a prompt anywhere in `app/agents/` — a hard architectural boundary, not a convention.
- **Memory is a numeric-distance lookup, not an embedding index** (`app/memory/store.py`). `find_similar_cases` bounds its candidate pool to the most recent 500 rows regardless of how much history accumulates, scores them by a cheap weighted distance, and returns only the top-2 as a one-line `memory_hint` string. No LLM call and no embedding computation is on this path — it must run in well under 10ms even as the history table grows, asserted directly in `test_memory.py`.
- **The decision log is lightweight by default, detailed on demand.** The list endpoint carries no trajectory arrays; the frontend fetches full per-row detail once up front rather than re-querying on every click.
- **The counterfactual helper (`orchestration/counterfactual.py: simulate_action_vs_baseline`) bounds every comparison to a short, decision-time-data-only window** — shared by the decision log, the daily memory-reflection job, and the benchmark's scoring, rather than three divergent one-off simulations.
- **The full-week benchmark itself is summarized, not streamed.** `scripts/run_benchmark.py` writes one compact JSON summary (`backend/benchmark_summary.json`) — aggregate totals and headline deltas — rather than persisting or replaying the full step-by-step log; this is the file the [Quantitative Savings Dashboard](submission/savings_dashboard.html) is built from.

---

### 7. Latency management

| Mechanism | Where | Effect |
|---|---|---|
| 3 calls → 1 combined call | `agents/combined_call.py` | The primary lever for cutting per-decision Groq call volume and rate-limit exposure — see §3a |
| Conditional (not unconditional) second call | `combined_call.maybe_verify()` | Keeps typical-case volume at 1 call while still catching the rare degraded tick |
| Key-pool rotation | `agents/key_pool.py` | Spreads real request volume across several Groq keys instead of one, with cooldown protecting a just-failed key |
| Hard wall-clock timeout + one self-repair retry, then mandatory fallback | `llm_client.py` | A call either returns a validated response or raises quickly — it can never block the control loop indefinitely |
| `max_retries=0` on the Groq SDK client | `llm_client._get_client` | The SDK's own default retry-with-backoff was silently multiplying real request volume underneath this module's own deliberate retry |
| Decoupled scheduler poll | `orchestration/live_runner.py` | Found and fixed: the live loop used to sleep `ZONE_TICK_SECONDS` (900s) as a single unit, so no decision cadence faster than 15 minutes was structurally possible regardless of config. Now the loop polls frequently (`SCHEDULER_POLL_SECONDS`) and gates physics/decisions/forecast independently against their own last-run timestamps — physics keeps its exact real-time cadence, decisions can run as fast as `DECISION_TICK_SECONDS` is set. |
| Tier 1 skips the LLM entirely when it isn't needed | `orchestration/tiers.py` | Hard-limit ticks never touch an LLM at all |

---

### 8. Config isolation (why policy can never override safety)

```mermaid
flowchart LR
    PW[("policy_weights<br/>energy/comfort/carbon/cost %<br/>no auth required")] -->|read ONLY by| SUP[SupervisorAgent scoring]
    SL[("safety_limits<br/>per-zone temp/humidity/CO2/cycling<br/>PUT requires role=facility_engineer")] -->|read ONLY by| SAFE[SafetyValidator pass/fail]
    SUP -->|"score, then gate"| SAFE
    SAFE -->|approved / blocked| ENGINE[EnergyPlus]
```

`SupervisorAgent.score_proposal` never sees `safety_limits`; `SafetyValidator` never sees `policy_weights`. A proposal's score can only decide *which safe action wins* — it can never talk the validator into approving an unsafe one. This is exercised directly by `test_100pct_energy_weights_cannot_bypass_safety_violation`.

One numerical subtlety worth noting: raw energy deltas and raw comfort deltas differ by roughly an order of magnitude, so `score_proposal` normalizes each objective by an empirically-calibrated constant before applying weights — without it, the policy sliders were confirmed inert regardless of what the operator configured.

For reproducing the live system and the benchmark results referenced above, see [Quick start](#quick-start) and [Regenerating the quantitative results](#regenerating-the-quantitative-results) below.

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

## Running fully local: Groq vs. a local Ollama model

This build defaults to **Groq's cloud API** for the live agent decisions — not because the architecture requires a cloud LLM, but because of a real constraint of the machine this was built and demoed on: running even a small model locally at the latency the control loop wants needs more RAM/GPU than was available here. A fully local inference path already exists in the code and is a tested, first-class option, not a stub — `LLM_PROVIDER` is a **hard switch** (not an automatic fallback chain, see [Configuration](#configuration)): set it to `ollama` and every agent decision, the Supervisor's plain-English explanation, and NL command parsing all route through a local [Ollama](https://ollama.com) instance instead — zero API cost, zero external rate limit, nothing leaves the machine.

**To switch to local inference:**

```sh
# 1. Install Ollama and pull a model
brew install ollama          # or see https://ollama.com/download
ollama serve                 # in its own terminal
ollama pull qwen2.5:3b       # the project default — small enough to run on modest hardware

# 2. Point the backend at it (backend/.env)
LLM_PROVIDER=ollama
OLLAMA_MODEL=qwen2.5:3b
AI_ENABLED_ZONE_IDS=4        # which zone(s) get AI at all under local mode

# 3. Restart the backend
uvicorn app.main:app --reload --port 8000
```

**On a stronger machine, swap in a bigger, closer-to-production model.** The Groq-hosted models this project actually uses in production — `llama-3.1-8b-instant` (Meta's open-weight Llama 3.1 8B Instruct, used for the reasoning agents and Supervisor phrasing) and `openai/gpt-oss-20b` (OpenAI's open-weight gpt-oss-20b, used for NL command parsing) — are both open-weight and downloadable; neither has to run on Groq's cloud:

```sh
ollama pull llama3.1:8b      # then set OLLAMA_MODEL=llama3.1:8b
# or
ollama pull gpt-oss:20b      # then set OLLAMA_MODEL=gpt-oss:20b
```

The default `qwen2.5:3b` was chosen specifically because it's what this build's hardware could actually run — measured directly (8GB Apple M2, 2026-07-25) at 15–24s per structured call, well over Groq's sub-second response but still comfortably inside the 900s real-time decision cadence. A machine that can serve `llama3.1:8b` locally would close most of that latency gap while keeping every request fully offline. One caveat: a local Ollama pull is typically a quantized build of the same base weights, not a byte-identical reproduction of how Groq serves it on their own inference hardware — expect similar, not guaranteed-identical, judgment quality.

Local mode also uses a different structured-output mechanism than Groq: JSON-schema-constrained generation via Ollama's native `/api/chat`, not OpenAI-style tool-calling — tool-calling was tested against small local models and found unreliable (the model invented argument keys outside the schema). See `backend/app/agents/llm_client.py`'s module docstring for the full detail.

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
