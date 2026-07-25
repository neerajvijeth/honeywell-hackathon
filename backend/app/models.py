"""SQLModel tables. Five stores per spec Step 1:
decision log, near-miss ledger, memory store, policy_weights, safety_limits.

Canonical zone_type strings match the frontend's `ZoneType` union in
src/services/mockData.ts exactly:
  "Perimeter Office" | "Conference Room" | "Open Floor / Core" |
  "Reception / Lobby" | "Server / Equipment Room" | "Storage / Back Office"
"""
from typing import Optional

from sqlmodel import Field, SQLModel

ZONE_TYPES = [
    "Perimeter Office",
    "Conference Room",
    "Open Floor / Core",
    "Reception / Lobby",
    "Server / Equipment Room",
    "Storage / Back Office",
]

# Zone-type strings contain "/" (e.g. "Open Floor / Core"), which breaks
# path-param routing even when URL-encoded (ASGI servers decode "%2F" to "/"
# before the router matches path segments). Use URL-safe slugs in REST paths
# instead and translate at the boundary.
ZONE_TYPE_TO_SLUG = {
    "Perimeter Office": "perimeter-office",
    "Conference Room": "conference-room",
    "Open Floor / Core": "open-floor-core",
    "Reception / Lobby": "reception-lobby",
    "Server / Equipment Room": "server-equipment-room",
    "Storage / Back Office": "storage-back-office",
}
SLUG_TO_ZONE_TYPE = {v: k for k, v in ZONE_TYPE_TO_SLUG.items()}


# ---------------- Tier-1 policy (Supervisor scoring only) ----------------


class PolicyWeights(SQLModel, table=True):
    """Singleton row (id=1). Read ONLY by SupervisorAgent's scoring function."""

    id: int = Field(default=1, primary_key=True)
    energy: int = 30
    comfort: int = 30
    carbon: int = 25
    cost: int = 15
    mode: str = "Balanced"


# ---------------- Tier-2 hard bounds (SafetyValidator only) ----------------


class SafetyLimits(SQLModel, table=True):
    """One row per zone type. Read ONLY by SafetyValidator."""

    zone_type: str = Field(primary_key=True)
    temp_min_c: float
    temp_max_c: float
    humidity_min_pct: float
    humidity_max_pct: float
    co2_max_ppm: float
    cycling_max_per_hour: int
    active: bool = True
    updated_by_role: Optional[str] = None
    updated_at: float = 0.0


# ---------------- Decision log (Step 8) ----------------


class DecisionLogEntry(SQLModel, table=True):
    id: str = Field(primary_key=True)
    t: float  # epoch ms, decision time
    zone_id: int
    zone_name: str
    decision: str
    status: str  # "Executed" | "Blocked"
    net_impact_kwh: float
    reasoning: str
    agents_json: str  # JSON list[str] of AgentSource
    safety_check: str
    blocked_rule: Optional[str] = None
    fallback: Optional[str] = None
    missed_savings_kwh: Optional[float] = None
    baseline_json: str  # JSON list of {setpoint, energy, pmv, carbon}
    actual_json: str  # JSON list of {setpoint, energy, pmv, carbon}

    # Counterfactual / audit trail extras (not shown raw in table row,
    # returned in the per-decision detail endpoint)
    feature_snapshot_json: str = "{}"
    proposals_json: str = "[]"  # raw output of all 3 agents (LLM or deterministic)

    # Router metadata (Step 13 intelligent routing layer)
    route: str = ""  # "llm" | "deterministic" | "repeat_hold" | "" (tier1/AI-disabled, no agents consulted)
    route_reason: str = ""  # reason for routing decision
    significance: Optional[float] = None  # significance score for routing
    deterministic_proposals_json: str = "[]"  # deterministic proposals for comparison
    candidates_json: str = "[]"  # [{agent, score}] — supervisor's per-proposal scores, LLM route only


# ---------------- Running totals (Step 8, Live Savings Ticker) ----------------


class RunningTotals(SQLModel, table=True):
    """Singleton row (id=1), updated incrementally as each decision is
    logged — O(1) reads for the frontend's ticker instead of aggregating
    the whole decision_log table per request."""

    id: int = Field(default=1, primary_key=True)
    kwh_saved_total: float = 0.0
    cost_saved_total_inr: float = 0.0
    co2_avoided_kg_total: float = 0.0
    autonomous_decisions_count: int = 0
    human_overrides_count: int = 0
    decisions_total: int = 0
    sum_response_ms: float = 0.0


# ---------------- Near-miss ledger (Step 9) ----------------


class NearMissEntry(SQLModel, table=True):
    id: str = Field(primary_key=True)
    t: float
    zone_id: int
    proposal: str
    reason: str
    rule_triggered: Optional[str] = None


# ---------------- Memory store (Step 7, fast path only) ----------------


class MemoryRecord(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    t: float
    zone_id: int
    zone_type: str
    outdoor_temp_c: float
    occupancy_pct: float
    hour_of_day: int
    day_type: str  # "weekday" | "weekend"
    action: str
    # Agent's own estimate at decision time (0.0 for RuleBasedController
    # fallback decisions, which don't estimate deltas).
    predicted_energy_delta_kwh: float
    predicted_comfort_delta_pmv: float
    predicted_carbon_delta_kg: float
    # Physics-simulated "actual" — chosen action vs. holding, over the same
    # short fixed window (app.orchestration.counterfactual). Ground truth
    # within the simulated world, used by the daily reflection job to
    # correct for agent over/under-estimation.
    actual_energy_delta_kwh: float
    actual_comfort_delta_pmv: float
    actual_carbon_delta_kg: float


# ---------------- Per-zone AI enable/disable ----------------


class ZoneAIMode(SQLModel, table=True):
    """One row per zone. When ai_enabled is False, the control loop forces
    that zone to Tier-1 RuleBasedController every tick regardless of
    classify_tier's own verdict — the LangGraph agents (and therefore any
    LLM calls) are never invoked for that zone at all. Defaults to True so
    existing behavior is unchanged until an operator turns a zone off."""

    zone_id: int = Field(primary_key=True)
    ai_enabled: bool = True


class ZoneLearnedOffset(SQLModel, table=True):
    """Per-zone weight adjustments written by the daily reflection job,
    read by ComfortAgent (and others) on next call."""

    zone_id: int = Field(primary_key=True)
    comfort_pmv_offset: float = 0.0
    energy_aggressiveness_offset: float = 0.0
    last_reflection: str = ""
    updated_at: float = 0.0
