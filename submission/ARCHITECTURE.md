# AEGIS — System Architecture Document

**Autonomous, safety-bounded building energy management: real EnergyPlus co-simulation, driven over the Model Context Protocol, closing a live feedback loop through a single combined-call LLM decision layer and a hard-gated deterministic safety validator.**

This document explains the tool-calling architecture (EnergyPlus's own MCP protocol *and* the agent's LLM tool-calling), prompt-engineering strategy, latency management, self-correction loops, and technical approach to handling lengthy simulation logs. It describes the system as implemented in this repository — every module and file path referenced below exists in the codebase as written. AEGIS actively manages **one real room** in the DOE Reference Medium Office building (scoped down 2026-07-25 from 8 rooms specifically to cut per-decision LLM call volume and Groq rate-limit exposure — see §6); the other 14 real zones in that building are still fully, physically simulated by EnergyPlus, AEGIS simply no longer reads or writes them.

---

## 1. System overview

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

## 2. The decision loop: three tiers, one safety gate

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

## 3. Tool-calling architecture

AEGIS uses tool-calling / MCP in two structurally different places:

### 3a. Agent decisions → one combined structured tool call (`app/agents/combined_call.py`)

Where earlier iterations ran `EnergyAgent`/`ComfortAgent`/`CarbonAgent` as 3 separate parallel Groq calls, `propose_combined()` now asks all three in **one** call:

- **Schema** (`schemas.COMBINED_PROPOSAL_TOOL_SCHEMA`): a single tool, `propose_all_three`, whose JSON-schema parameters are an object with exactly three keys — `"energy"`, `"comfort"`, `"carbon"` — each shaped like the original per-agent proposal (`proposed_action`, `magnitude`, `reasoning`, three estimated deltas, `confidence`). The schema deliberately has **no `agent` field anywhere** — persona identity comes from which fixed key the app reads, never from anything the model writes, a stronger version of the pre-existing "never trust the model to self-report identity" rule (`agent`/`zone_id` on `AgentProposal` were always app-assigned, never model output).
- **Prompt**: the system prompt concatenates the three real, already-distinct persona prompts (`energy_agent.SYSTEM_PROMPT` etc.) under one instruction that the model must answer as all three *independently*, not pre-average or pre-compromise between them — that remains the deterministic Supervisor's job downstream, unchanged.
- **Self-correction backstop (`maybe_verify()`)**: a single sampling pass answering as three personas carries a real mode-collapse risk — nothing stops the model from returning three near-identical proposals. Rather than spending a second Groq call on *every* tick to guard against this, `maybe_verify()` only fires when a concrete signal is present — the three proposals landing on the same action with near-identical magnitude, or any one's confidence below a threshold — and shows the model its own three proposals to confirm or revise them. Typical-case call volume stays at **1**; the rare suspect tick costs 2. A failure in this backstop just keeps the original proposals — it can never become a new point of failure.
- **Key rotation**: each call acquires a Groq API key from a small LRU-with-cooldown pool (`agents/key_pool.py`) built from whichever `GROQ_API_KEY_ZONE_N` environment slots are filled in — a key that just failed is skipped for a cooldown window rather than retried immediately, and the pool fails open (never raises) if every key happens to be cooling down at once.

`orchestrator.run_agents_for_zone` is now a one-line wrapper around `propose_combined()` — `graph.py`/`tiers.py`/`supervisor.py`/`SafetyValidator`/the decision log/the frontend are all completely unaffected by this change, because every one of them was already generic over `list[AgentProposal]`, never hard-coded to "exactly 3 separate calls."

### 3b. Building control → EnergyPlus via the Model Context Protocol (`backend/energyplus_cosim/`)

The physics side is genuinely **MCP** — `backend/vendor/EnergyPlus-MCP` is an MCP server, and `app/building/mcp_cosim_client.py` is the MCP client. EnergyPlus itself is exposed as MCP tools (`start_session`, `get_state`, `set_setpoint`, `advance`, `stop_session`), served by a co-simulation server running in Docker and reached at `COSIM_MCP_URL`. `EnergyPlusEngine` wraps these MCP tool calls behind the exact same interface (`list_zones`/`read_zone_state`/`read_energy_meters`/`write_setpoint`/`step`/`simulate_forward`) as the pure-Python `RCThermalEngine`, so nothing upstream — agents, safety, tiers, memory, decision log — is aware which physics backend is actually live, or that MCP is involved at all. Internally, EnergyPlus runs in a background thread that pauses in an end-of-timestep callback and hands control to AEGIS each tick; every callback is wrapped so a Python-side error can never abort the native EnergyPlus run. If the co-sim server is unreachable, `building/engine.py` catches the failure and transparently falls back to the RC-thermal model, surfaced (never hidden) at `GET /api/system/status` — this is what makes local development and the automated test suite possible without a running EnergyPlus container, while the live/demo system runs on real EnergyPlus.

`EnergyPlusEngine` also keeps an internal `RCThermalEngine`, seeded from the live EnergyPlus reading, purely to run the **counterfactual lookahead** ("what if we'd held instead") — the actually-executed trajectory recorded everywhere else is always real EnergyPlus.

**Two independent tool-calling/MCP surfaces, one closed loop:** the agent's own Groq tool-calling decides *what* to do; the EnergyPlus MCP protocol is *how* that decision physically reaches the simulated building and *how* the next tick's sensor feedback comes back. Neither is aware of the other's existence — `EnergyPlusEngine` and `propose_combined()` never call each other directly, they're composed by `orchestration/tiers.py`.

### 3c. Provider choice: Groq (default) vs. local Ollama

Every LLM call in AEGIS — the combined agent proposal (§3a), the Supervisor's phrasing, and NL command parsing — is routed through `app.config.LLM_PROVIDER`, a **hard switch** between two backends (`app/agents/llm_client.py`), not an automatic fallback chain (a Groq-then-local cascade was tried and removed: routing multiple zones' fallback traffic at one local Ollama instance with no app-side concurrency limit caused ~79% client-side timeouts):

- **`groq`** (this submission's default) — OpenAI-style forced tool-calling against Groq's cloud API. Best decision quality, sub-second latency, subject to Groq's per-key rate limits (mitigated by the key-pool rotation in §3a/§4).
- **`ollama`** — a fully local model served by [Ollama](https://ollama.com), using JSON-schema-constrained generation (`format`) via Ollama's native `/api/chat` rather than tool-calling — tool-calling was tested against small local models (qwen2.5 3B/7B) and found unreliable, with the model inventing argument keys outside the defined schema. Zero API cost, zero external rate limit, no data leaves the machine; concurrency is bounded app-side (`OLLAMA_MAX_CONCURRENT_CALLS`, an `asyncio.Semaphore` in `llm_client.py`) and AI is scoped to an explicit zone allowlist (`AI_ENABLED_ZONE_IDS`) to bound local-compute load.

**Why this submission runs on Groq:** not an architectural requirement — a real hardware constraint of the machine this was built and demoed on. The local path is fully implemented and tested, but a small model on modest consumer hardware is genuinely slower: `qwen2.5:3b` (the default local model, chosen specifically for its small footprint) measured at 15–24s per structured call on an 8GB Apple M2, versus Groq's sub-second response. `LOCAL_LLM_TIMEOUT_SECONDS` (default 45s) reflects that measurement directly rather than an optimistic guess — still trivial against the control loop's 900s real-time decision cadence, but not something to demo live against a rate-limited stopwatch.

**The production model itself is portable, not Groq-locked.** The reasoning agents and Supervisor phrasing use `llama-3.1-8b-instant` (Meta's open-weight Llama 3.1 8B Instruct, served by Groq's inference infrastructure); NL command parsing uses `openai/gpt-oss-20b` (OpenAI's open-weight gpt-oss-20b). Both are downloadable and runnable entirely locally via Ollama on a machine with sufficient RAM/GPU headroom — `ollama pull llama3.1:8b` or `ollama pull gpt-oss:20b`, then `OLLAMA_MODEL=llama3.1:8b` (etc.) in place of the default `qwen2.5:3b`. A locally-pulled model is typically a quantized build of the same base weights, not a byte-identical reproduction of Groq's own hosted inference, so expect similar rather than guaranteed-identical judgment quality. Full switch-over instructions are in the top-level [`README.md`](../README.md#running-fully-local-groq-vs-a-local-ollama-model).

---

## 4. Self-correction loops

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

## 5. Prompt engineering strategy

- **Three narrow personas, concatenated, not blended, into one call.** Each persona's system prompt (`agents/energy_agent.py`, `comfort_agent.py`, `carbon_agent.py` — kept as standalone modules, reused by `combined_call.py` rather than duplicated) still states its own single objective; the combined prompt's *only* addition is an instruction to answer as all three independently in one response, and an explicit "don't pre-compromise" reminder, since compromise is the deterministic Supervisor's job.
- **Structured output over free text wherever a decision depends on it.** `call_structured` is used for anything that affects control (proposals, NL command parsing); `call_free_text` is reserved for **non-decision-affecting phrasing only** — the Supervisor's one-sentence plain-English explanation of a decision that has *already* been finalized (`phrase_explanation`, called strictly *after* `decide()` returns, so it structurally cannot influence the decision it's describing). Example, captured from a real live run of this system: *"Pre-cooling the Perimeter Office by 1.5 °C now lowers the zone's peak load during the anticipated carbon spike in the next 3 hours, thereby reducing grid CO₂ emissions."*
- **Memory and forecast context are injected as prompt text, not fine-tuning.** A zone's `memory_hint` (§6) and `learned_comfort_offset` (from a nightly reflection job) ride into `ZoneFeatures` and appear as an extra line in the same compact prompt the combined call already sends — a working, in-context form of experience without any model retraining.

---

## 6. Handling long simulation state without long prompts

EnergyPlus / RC-thermal state per zone includes continuous history (temperature, setpoint, occupancy, energy traces). None of it reaches an LLM directly.

- **Feature engineering compresses, never forwards raw history** (`agents/features.py: compute_zone_features` / `format_features_prompt`). The combined call receives a fixed ~8-line text block for the zone — current temp/setpoint/outdoor temp, PMV, cooling-demand fraction, occupancy now + 30-minute forecast, CO₂, energy intensity, a 3-hour grid-carbon low/high, minutes to next booking, and one line of memory precedent. Raw `ZoneDynamicState`/history arrays are never constructed into a prompt anywhere in `app/agents/` — a hard architectural boundary, not a convention.
- **Memory is a numeric-distance lookup, not an embedding index** (`app/memory/store.py`). `find_similar_cases` bounds its candidate pool to the most recent 500 rows regardless of how much history accumulates, scores them by a cheap weighted distance, and returns only the top-2 as a one-line `memory_hint` string. No LLM call and no embedding computation is on this path — it must run in well under 10ms even as the history table grows, asserted directly in `test_memory.py`.
- **The decision log is lightweight by default, detailed on demand.** The list endpoint carries no trajectory arrays; the frontend fetches full per-row detail once up front rather than re-querying on every click.
- **The counterfactual helper (`orchestration/counterfactual.py: simulate_action_vs_baseline`) bounds every comparison to a short, decision-time-data-only window** — shared by the decision log, the daily memory-reflection job, and the benchmark's scoring, rather than three divergent one-off simulations.
- **The full-week benchmark itself is summarized, not streamed.** `scripts/run_benchmark.py` writes one compact JSON summary (`backend/benchmark_summary.json`) — aggregate totals and headline deltas — rather than persisting or replaying the full step-by-step log; this is the file the [Quantitative Savings Dashboard](savings_dashboard.html) is built from.

---

## 7. Latency management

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

## 8. Config isolation (why policy can never override safety)

```mermaid
flowchart LR
    PW[("policy_weights<br/>energy/comfort/carbon/cost %<br/>no auth required")] -->|read ONLY by| SUP[SupervisorAgent scoring]
    SL[("safety_limits<br/>per-zone temp/humidity/CO2/cycling<br/>PUT requires role=facility_engineer")] -->|read ONLY by| SAFE[SafetyValidator pass/fail]
    SUP -->|"score, then gate"| SAFE
    SAFE -->|approved / blocked| ENGINE[EnergyPlus]
```

`SupervisorAgent.score_proposal` never sees `safety_limits`; `SafetyValidator` never sees `policy_weights`. A proposal's score can only decide *which safe action wins* — it can never talk the validator into approving an unsafe one. This is exercised directly by `test_100pct_energy_weights_cannot_bypass_safety_violation`.

One numerical subtlety worth noting: raw energy deltas and raw comfort deltas differ by roughly an order of magnitude, so `score_proposal` normalizes each objective by an empirically-calibrated constant before applying weights — without it, the policy sliders were confirmed inert regardless of what the operator configured.

---

## 9. Reproducing the results in this submission

```bash
# Backend, from backend/ with the project venv active
python -m pytest -q                                  # full test suite (156 tests; forces PHYSICS_MODE=rc, no live Groq calls)
GROQ_API_KEY="" python scripts/run_benchmark.py       # regenerates backend/benchmark_summary.json
GROQ_API_KEY="" python scripts/export_optimized_idf.py  # regenerates the AEGIS-optimized .idf model

# Live system, real EnergyPlus
backend/scripts/start_cosim.sh                        # brings up the EnergyPlus MCP co-sim container
LLM_PROVIDER=groq uvicorn app.main:app --port 8000    # PHYSICS_MODE=energyplus is the default
# or LLM_PROVIDER=ollama for a fully local run with no Groq key at all — see §3c

# Frontend
npm run dev
```

Building models used by this submission live in `backend/models/`:
- `AEGIS_MediumOffice.idf` — the real DOE Reference Medium Office (unchanged, fixed thermostat schedules) — the same file whether AEGIS manages 1 room or all 8, since the reduction only changed which of the building's real zones AEGIS actively reads/writes (see `energyplus_cosim/zone_map.py`), not the building model itself.
- `AEGIS_MediumOffice_AEGIS_optimized.idf` — identical model, with its thermostat schedules rewritten to the setpoints AEGIS's real closed-loop control actually commanded over a simulated week (`AEGIS_optimized_schedule.json` carries the raw schedule data).

See [`savings_dashboard.html`](savings_dashboard.html) for the quantitative comparison, and the top-level [`README.md`](README.md) of this submission folder for how all deliverables map to the rubric.
