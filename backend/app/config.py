"""Central config. All values overridable via backend/.env (python-dotenv)."""
import os
from pathlib import Path

from dotenv import load_dotenv

from app.building.zone_defs import ZONES

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# ---- Groq models (swap here, nowhere else) ----
# Original default was "openai/gpt-oss-120b"; this account's daily token quota for that
# model was exhausted during testing (2026-07-25). Swapped to llama-3.1-8b-instant, which
# draws from a separate, model-specific Groq quota bucket and was verified (8 real
# EnergyAgent/ComfortAgent/CarbonAgent scenarios) to return schema-valid, mostly-correct
# proposals at <1s latency (vs. the 6s budget). To revert:
# GROQ_MODEL_PRIMARY = "openai/gpt-oss-120b"
GROQ_MODEL_PRIMARY = "llama-3.1-8b-instant"  # reasoning agents + supervisor phrasing
GROQ_MODEL_FAST = "openai/gpt-oss-20b"       # NL command parsing, cheap calls

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
CARBON_API_KEY = os.getenv("CARBON_API_KEY", "").strip()

# ---- Per-zone Groq API keys (optional, Step 13 follow-up) ----
# Groq's TPM rate limit is scoped to the ORGANIZATION behind an API key, not
# the key itself — two zones sharing GROQ_API_KEY draw from the same 6000
# TPM bucket and can 429 each other even with the router/stagger in place
# (observed live: Tier 3 forecast escalations bypass the stagger entirely by
# design, so they can still collide with another zone's recent usage on a
# shared key). If a zone has its own dedicated key here (from a SEPARATE
# Groq account/org — multiple keys under the SAME account still share one
# bucket), its Groq calls use that key instead, giving it a fully
# independent rate-limit budget. A zone with no dedicated key configured
# here is treated as AI-disabled (rule-based only) rather than silently
# falling back to share GROQ_API_KEY, which would reintroduce the exact
# contention this exists to avoid — see app/orchestration/ai_mode.py's
# key-gating in make_ai_mode_provider.
GROQ_API_KEY_BY_ZONE: dict[int, str] = {
    zone_id: os.getenv(f"GROQ_API_KEY_ZONE_{zone_id}", "").strip()
    for zone_id in [z.id for z in ZONES]
}

# ---- Groq key-POOL rotation (2026-07-25) ----
# AEGIS was scoped down to a single managed zone (see zone_defs.py) to cut
# per-decision LLM call volume; this pool repurposes whichever of the 8
# GROQ_API_KEY_ZONE_N env var slots above are actually filled in as ONE
# shared rotation pool for that single zone, rather than inventing a new env
# var — the user already had 6 keys sitting in those slots from the old
# one-key-per-zone scheme. See app/agents/key_pool.py for the LRU-with-
# cooldown selection logic that consumes this list.
GROQ_KEY_POOL: list[str] = [
    v for i in range(1, 9)
    if (v := os.getenv(f"GROQ_API_KEY_ZONE_{i}", "").strip())
]
# How long a key that just failed (e.g. 429) is skipped before being offered
# again by the pool. Default matches the shortest supported decision cadence
# (60s, see DECISION_TICK_SECONDS) — one bad key costs at most one tick.
GROQ_KEY_POOL_COOLDOWN_SECONDS = float(os.getenv("GROQ_KEY_POOL_COOLDOWN_SECONDS", "60.0"))

# ---- Local Ollama model (connection settings for whichever provider
# LLM_PROVIDER below selects) ----
# Zero API cost, zero external rate limit, runs entirely on-machine. Uses
# Ollama's native /api/chat with a JSON-schema `format` constraint
# (grammar-constrained decoding), NOT OpenAI-style tool-calling — the latter
# was tested and does not work reliably with small local models (see
# app/agents/llm_client.py's module docstring for why).
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip()
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip()

# ---- LLM provider switch ----
# "ollama" (default) or "groq". This is a hard switch, not a fallback chain:
# app/agents/base.py, app/agents/supervisor.py::phrase_explanation, and
# app/commands/parser.py::parse_command each read this once and use ONLY
# that provider's call_* function. Ollama does not sit "underneath" Groq as
# an automatic fallback — an automatic Groq-then-local chain was tried and
# removed 2026-07-25 (see app/agents/base.py's inline history) because
# routing multiple zones' concurrent fallback traffic at one local Ollama
# instance with no app-side concurrency limit caused ~79% client-side
# timeouts. Defaults to "ollama": reliably avoiding Groq's rate limits for
# the one AI-enabled zone (see AI_ENABLED_ZONE_IDS below) is the whole point
# of this switch existing. Set to "groq" to use the cloud path instead.
_LLM_PROVIDER_RAW = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
if _LLM_PROVIDER_RAW not in ("groq", "ollama"):
    raise ValueError(f"LLM_PROVIDER must be 'groq' or 'ollama', got {_LLM_PROVIDER_RAW!r}")
LLM_PROVIDER = _LLM_PROVIDER_RAW

# Max concurrent in-flight requests this backend sends to the local Ollama
# instance at once (only meaningful when LLM_PROVIDER=ollama). Requests
# beyond this queue app-side on an asyncio.Semaphore in
# app/agents/llm_client.py BEFORE the network call starts, so queueing delay
# never counts against LOCAL_LLM_TIMEOUT_SECONDS the way it did in the
# removed fallback chain (a request that started queued could blow a client
# timeout even though its own generation only took 1-4s). Default of 3
# matches one zone's own EnergyAgent/ComfortAgent/CarbonAgent fan-out
# (always fired together via asyncio.gather, app/agents/orchestrator.py) —
# sizing below 3 would serialize even a single zone's own burst for no
# reason, since in-zone concurrency was never what caused the prior failure.
OLLAMA_MAX_CONCURRENT_CALLS = int(os.getenv("OLLAMA_MAX_CONCURRENT_CALLS", "3"))

# ---- Ollama-mode zone allowlist ----
# Comma-separated zone IDs (e.g. "4") allowed to use AI at all when
# LLM_PROVIDER=ollama. Ollama has no per-account quota to protect the way
# GROQ_API_KEY_BY_ZONE's per-zone keys do — this exists purely to bound how
# many zones' worth of concurrent local-compute load one Ollama instance has
# to serve. Fail-closed like an unset GROQ_API_KEY_BY_ZONE entry: leaving
# this blank disables AI for every zone under ollama mode rather than
# silently defaulting to "all 8," which would recreate the exact overload
# this exists to prevent. Unused when LLM_PROVIDER=groq.
AI_ENABLED_ZONE_IDS: set[int] = {
    int(z) for z in os.getenv("AI_ENABLED_ZONE_IDS", "").split(",") if z.strip()
}

# ---- LLM call discipline (Step 5 hard rule) ----
LLM_TIMEOUT_SECONDS = 6.0
LLM_MAX_RETRIES = 1  # one self-repair retry, then fall back to RuleBasedController
# Local-model calls have a different latency profile than Groq: no network
# round-trip or external rate limit, but real generation time on modest
# consumer hardware — measured directly against qwen2.5:3b on an 8GB Apple
# M2 (2026-07-25): a single LLM_PROPOSAL_TOOL_SCHEMA-constrained call took
# 15-24s end to end (eval_duration alone ~15-20s, ~10-20 tok/s), well over
# an earlier 10.0s default that assumed "actual generation only takes
# 1-4s" — that assumption was never actually true for a 3B model on
# constrained hardware, and since LLM_MAX_RETRIES=1 means BOTH attempts
# share this same per-attempt ceiling, a timeout too tight here means every
# attempt fails regardless of retries, not just the first. Default raised
# to comfortably exceed observed real-world local generation time; still
# trivial against the 900s real-time decision-tick cadence
# (DECISION_TICK_SECONDS below). Env-overridable so a faster/slower machine
# can tune it without a code change.
LOCAL_LLM_TIMEOUT_SECONDS = float(os.getenv("LOCAL_LLM_TIMEOUT_SECONDS", "45.0"))

# ---- Combined single-call agent design (2026-07-25) ----
# The 3 specialist agents (Energy/Comfort/Carbon) are now asked in ONE Groq
# call instead of 3 parallel ones (app/agents/combined_call.py) to cut
# per-decision call volume ~3x. That call's own system prompt is the primary
# defense against 3 near-identical ("mode-collapsed") proposals coming back
# from a single sampling pass; this flag adds a cheap, CONDITIONAL second
# call as a backstop, firing only when a real signal suggests the first
# call is suspect (near-identical sub-proposals, or low confidence) rather
# than unconditionally on every tick — so typical-case call volume stays at
# 1, not 2. See combined_call.py: maybe_verify().
ENABLE_CONDITIONAL_VERIFIER = os.getenv("ENABLE_CONDITIONAL_VERIFIER", "true").strip().lower() != "false"
VERIFIER_CONFIDENCE_THRESHOLD = float(os.getenv("VERIFIER_CONFIDENCE_THRESHOLD", "0.4"))

# ---- Persistence ----
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./aegis.db")

# ---- Physics engine ----
# PHYSICS_MODE: "energyplus" (real EnergyPlus co-sim via MCP — the DEFAULT)
# or "rc" (RC-thermal approximation fallback). If energyplus is selected but
# the co-sim MCP server is unreachable, engine.py falls back to rc with a
# clear reason rather than crashing. Tests force "rc" via conftest.py so they
# stay hermetic (no container required).
PHYSICS_MODE = (os.getenv("PHYSICS_MODE", "").strip() or "energyplus").lower()
# Co-sim MCP server URL (the EnergyPlus container publishes this port).
COSIM_MCP_URL = os.getenv("COSIM_MCP_URL", "http://localhost:8765/mcp").strip()

# ---- SafetyValidator performance budget (Step 4 hard rule) ----
SAFETY_CHECK_BUDGET_MS = 10.0

# ---- Simulation loop cadence ----
# EnergyPlus's own model was built at 4 timesteps/hour (15 sim-min each,
# energyplus_cosim/model_prep.py) -- that is the finest granularity a
# physics step can ever return, no matter how often step() is called
# (energyplus_engine.py rounds any dt below one timestep up to exactly one).
# 900.0 (15 real min) makes one physics tick == one real-world 15 minutes ==
# one EnergyPlus timestep: true 1x real-time, not a fast-forward. This was
# previously 3.0 purely to make the demo dashboard visibly livelier, but
# that meant every tick silently fast-forwarded the sim clock ~300x ahead of
# real time (15 sim-min every ~3 real sec) -- chunky, unrealistic zone
# updates and (worse) decisions racing sim-hours ahead of the real-time
# world they were supposedly reacting to. For a fast-forwarded demo
# recording, prefer running the system live at (or near) this real value and
# speeding up the *video* in post -- not lying to the simulation's own clock.
# Env-overridable (like ZONE_DISPATCH_STAGGER_SECONDS below) so a live/demo
# session can watch the loop tick faster without changing the committed
# real-time default.
ZONE_TICK_SECONDS = float(os.getenv("ZONE_TICK_SECONDS", "900.0"))

# ---- Scheduler poll interval (2026-07-25) ----
# LiveRunner.run() / ControlLoop.run_forever() used to sleep ZONE_TICK_SECONDS
# (900s) as one unit between iterations, so tick_physics/tick_decisions/
# tick_forecast could never fire more often than 900s regardless of their own
# thresholds below. This decouples the two: the loop now wakes this often to
# check what's actually due, and each concern is gated independently against
# its OWN last-run timestamp — tick_physics still only fires every
# ZONE_TICK_SECONDS (untouched sim/real-time ratio), while tick_decisions can
# now honor a shorter DECISION_TICK_SECONDS. Must be shorter than
# DECISION_TICK_SECONDS to actually deliver on a faster cadence.
SCHEDULER_POLL_SECONDS = float(os.getenv("SCHEDULER_POLL_SECONDS", "15.0"))
# Was 12.0, then 45.0 (2026-07-25). Measured llama-3.1-8b-instant's real Groq quota
# at 6000 tokens/minute; one zone's 3-agent fan-out is ~2700-2900 tokens. Goal is
# >=3 zones AI-enabled simultaneously (demo requirement) with real headroom for
# retries/variance, not just the bare-minimum math:
#   3 zones x ~2800 tokens = 8400 tokens needed per full decision tick.
#   Target ~65% utilization of the 6000 TPM budget for headroom => 3900 tokens/min.
#   8400 tokens / (3900 tokens/min) = 2.15 min/tick => 129s. Rounded to 120s (2 min).
# At 45s, 3 zones was empirically observed hitting 101 rate-limited responses vs.
# only 23 successful Groq calls in a ~3 min window — nowhere near comfortable.
# 120s is a normal supervisory-loop cadence for a real BMS (real HVAC systems
# commonly re-optimize on 5-15 minute cycles); this is not a demo compromise.
#
# Updated (2026-07-25): with every zone now on its OWN dedicated Groq key
# (GROQ_API_KEY_BY_ZONE), the cross-zone shared-bucket math above no longer
# applies at all -- each zone's ~2800-token/decision burst only competes
# against that zone's own 6000 TPM/500k-TPD budget, never another zone's.
# Raised to 900s (15 min) to match ZONE_TICK_SECONDS below exactly: one
# decision per zone per new EnergyPlus timestep, i.e. genuine real-time
# operation, not an artificially fast or artificially throttled cadence.
# Per-zone headroom at this cadence even if EVERY tick uses a real LLM call,
# forever: ~269k of the 500k daily token cap (54%), ~2800 of 6000 TPM at the
# instant of the burst (47%) -- comfortable margin with room for retries.
# Env-overridable for the same reason as ZONE_TICK_SECONDS above -- keep it
# equal to ZONE_TICK_SECONDS when overriding, so decisions still fire every
# physics tick rather than drifting out of lockstep with it.
DECISION_TICK_SECONDS = float(os.getenv("DECISION_TICK_SECONDS", "900.0"))
# Groq's 6000 TPM limit is a ROLLING window — it caps tokens in any trailing
# 60s span, it does not care how long the gap is BETWEEN decision ticks.
# tick_decisions used to dispatch all AI-enabled zones back-to-back with no
# delay, so 3 zones' 9 base agent calls (~2700-2900 tokens each) arrived as
# one ~8400-8700 token BURST within a few seconds — over the 6000/60s budget
# on its own, no matter how long DECISION_TICK_SECONDS was. Raising the gap
# between ticks (12s -> 45s -> 120s) never fixed this, because the burst
# itself, not the time between bursts, was what exceeded the limit.
# Empirically confirmed via Groq's own "Used X/6000" figures staying
# saturated (4700-5800) throughout a clean 6-minute/3-tick window even after
# fixing the separate max_retries SDK-amplification bug. Spacing zone
# dispatch out within a tick (see ControlLoop.tick_decisions) so each zone's
# burst lands in its own slice keeps sustained load comfortably under the
# rolling-window budget instead — this was originally 30s, but the Step 13
# router (app/orchestration/router.py) now only staggers zones that are
# ACTUALLY dispatching a real LLM call (cheap deterministic-path zones incur
# no delay at all), so a 30s gap between two genuinely LLM-bound zones was
# empirically observed (2-zone live rollout test) still landing both bursts
# inside the same 60s rolling window and hitting 429s. Bumped to comfortably
# exceed Groq's 60s window so two real-LLM zone bursts can never overlap.
# Env-overridable (like PHYSICS_MODE/OLLAMA_BASE_URL above) so the test
# suite can zero this out — real 65s sleeps per zone would make any test
# that exercises tick_decisions' unrouted fallback path take many minutes.
#
# Updated (2026-07-25): the entire reason this existed was to keep multiple
# zones' Groq calls from landing in the same 60s rolling window on a SHARED
# key/bucket. With every zone now on its own dedicated Groq key
# (GROQ_API_KEY_BY_ZONE), zone A's tokens never count against zone B's
# budget at all — there is nothing left to serialize against. Defaulted to
# 0 so all LLM-bound zones in a tick dispatch concurrently; this also
# removes the multi-minute stall this previously caused in the live control
# loop (tick_decisions blocks the same async loop that also drives physics
# ticks and zone broadcasts — see ControlLoop/LiveRunner).
ZONE_DISPATCH_STAGGER_SECONDS = float(os.getenv("ZONE_DISPATCH_STAGGER_SECONDS", "0.0"))
TIER3_FORECAST_POLL_SECONDS = 60.0
MEMORY_REFLECTION_INTERVAL_SIMDAYS = 1

# ---- Intelligent LLM routing (Step 13) ----
# Every zone that clears classify_tier's safety gate used to always get a
# real 3-agent LLM call. That's wasteful: most ticks, most zones haven't
# moved enough since their last decision for an LLM's judgment to differ
# from what the existing deterministic benchmark stand-in agents
# (app/benchmark/deterministic_agents.py) would already propose. The router
# (app/orchestration/router.py) runs those cheap stand-ins first and only
# spends a real LLM call on zones where it's actually likely to matter. This
# also means ZONE_DISPATCH_STAGGER_SECONDS above only needs to apply between
# zones that actually end up calling Groq this tick, not all 8 unconditionally.
# Updated (2026-07-25): disabled. This router existed to conserve a
# rate-limited/shared Groq budget -- with every zone now on its own
# dedicated key (GROQ_API_KEY_BY_ZONE) and Groq-only agents (no local
# Ollama fallback anymore either), there's no shared budget left to
# protect, and the deterministic stand-ins were routinely masking the real
# agents entirely (significance kept landing just under threshold, so the
# live feed almost never showed genuine LLM reasoning). Reverting to
# "always call the real agents for tier2" -- app/orchestration/router.py
# itself is untouched, just not consulted.
ROUTER_ENABLED = False

# Same derivation as DECISION_TICK_SECONDS's comment above (6000 TPM Groq
# limit, ~65% headroom target -> ~3900 tokens/min), but expressed as a
# shared budget across all 8 zones for one decision tick rather than baked
# into a single global interval: 3900 tokens/min * (120s / 60s) = 7800
# tokens/tick.
#
# Updated (2026-07-25): that derivation assumed all zones shared one Groq
# bucket. With per-zone dedicated keys, llm_budget.allocate's rationing
# across zones (app/orchestration/llm_budget.py) should never actually bind
# — each zone's own key already caps it independently. Raised well above
# "every zone gets a real LLM call in the same tick" (8 zones x 2800 tokens
# = 22,400) so this shared allocator is a no-op safety net, not an active
# constraint, while the per-zone key itself remains the real limit.
LLM_TOKENS_PER_DECISION_ESTIMATE = 2800.0  # named version of the figure DECISION_TICK_SECONDS's comment already uses
LLM_BUDGET_TOKENS_PER_TICK = 40000.0

# Minimum significance (best deterministic proposal's score minus a
# synthetic "hold" proposal's score, via SupervisorAgent.score_proposal) to
# even compete for the tick's LLM budget. score_proposal's own normalization
# constants (ENERGY_NORM_KWH etc., app/agents/supervisor.py) put a typical
# single-zone decision's score in roughly the 0-1 range, so this threshold
# is a starting point in that same scale — tune like COMFORT_BAND_PENALTY_K
# was tuned, against an actual benchmark run, not left as a guess.
ROUTER_SIGNIFICANCE_THRESHOLD = 0.05

# Max time a zone may stay on the cheap deterministic path before a real LLM
# call is forced regardless of significance — bounds how far the
# deterministic stand-ins (only benchmark-validated, not live-agent-fidelity
# guaranteed) can drift from what the real agents would actually decide, and
# keeps memory/learned-offset signals fed with real ground truth
# periodically. Was 1800s (15 ticks at the old 120s cadence).
#
# Updated (2026-07-25): lowered to match the new 900s DECISION_TICK_SECONDS
# exactly — i.e. force a real LLM call every tick, for every zone. Per-zone
# dedicated Groq keys give ~54% daily-budget headroom even at "always real
# LLM, every tick, forever" (see DECISION_TICK_SECONDS's comment), so there's
# no need to economize via staleness anymore; the router/significance
# threshold below is kept for the "self-correcting agentic" story, not
# because budget requires skipping ticks.
ROUTER_STALENESS_CEILING_S = 900.0

# How much a strong, low-error historical match (app.memory.store.find_similar_cases)
# can lower the effective significance bar — i.e. how much we trust "we've
# reliably seen this exact situation before" over a fresh heuristic score.
# Deliberately small relative to ROUTER_SIGNIFICANCE_THRESHOLD: it can tip a
# borderline zone from LLM to deterministic, never override a genuinely
# significant one.
ROUTER_MEMORY_CONFIDENCE_WEIGHT = 0.05

CORS_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:8080",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:8080",
]
