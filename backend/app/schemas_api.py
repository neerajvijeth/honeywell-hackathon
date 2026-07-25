"""Wire-format (camelCase) Pydantic schemas for the REST/WebSocket API.
Field names are chosen to match the frontend's TypeScript interfaces in
src/services/mockData.ts exactly, so the React components never need prop
or shape changes."""
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


# ---------------- Tier 1: policy_weights ----------------


class PolicyWeightsOut(CamelModel):
    energy: int
    comfort: int
    carbon: int
    cost: int
    mode: str


class PolicyWeightsPatch(CamelModel):
    """Partial update. Mirrors mockData.ts's setWeights(Partial<weights>)."""

    energy: int | None = None
    comfort: int | None = None
    carbon: int | None = None
    cost: int | None = None
    mode: str | None = None


# ---------------- Tier 2: safety_limits ----------------


class SafetyLimitOut(CamelModel):
    zone_type: str
    zone_type_slug: str
    temp_min_c: float
    temp_max_c: float
    humidity_min_pct: float
    humidity_max_pct: float
    co2_max_ppm: float
    cycling_max_per_hour: int
    active: bool


class SafetyLimitPatch(CamelModel):
    role: str
    temp_min_c: float | None = None
    temp_max_c: float | None = None
    humidity_min_pct: float | None = None
    humidity_max_pct: float | None = None
    co2_max_ppm: float | None = None
    cycling_max_per_hour: int | None = None
    active: bool | None = None


# ---------------- Decision log (Step 8) ----------------


class TrajectoryPointOut(CamelModel):
    setpoint: float
    energy: float
    pmv: float
    carbon: float


class AgentProposalOut(CamelModel):
    agent: str
    proposed_action: str
    magnitude: float
    reasoning: str
    estimated_energy_delta_kwh: float
    estimated_comfort_delta: float
    estimated_carbon_delta: float
    confidence: float


class DecisionSummaryOut(CamelModel):
    id: str
    t: float
    zone_id: int
    zone_name: str
    decision: str
    status: str
    net_impact_kwh: float
    reasoning: str
    agents: list[str]
    safety_check: str
    blocked_rule: str | None = None
    fallback: str | None = None
    missed_savings_kwh: float | None = None


class CarbonForecastPointOut(CamelModel):
    t: float
    carbon_g_per_kwh: float


class ZoneFeaturesOut(CamelModel):
    zone_id: int
    zone_type: str
    pmv: float
    cooling_demand_frac: float
    occupancy_now_pct: float
    occupancy_forecast_30min_pct: float
    energy_intensity_wh_per_m2: float
    setpoint_c: float
    temp_c: float
    co2_ppm: float
    outdoor_temp_c: float
    grid_carbon_now_g_per_kwh: float
    carbon_forecast_3h: list[CarbonForecastPointOut] = []
    minutes_to_next_booking: float | None = None
    memory_hint: str = ""
    learned_comfort_offset: float = 0.0


class CandidateScoreOut(CamelModel):
    agent: str
    score: float


class DecisionDetailOut(DecisionSummaryOut):
    baseline: list[TrajectoryPointOut]
    actual: list[TrajectoryPointOut]
    agent_proposals: list[AgentProposalOut]
    route: str | None = None  # "llm" | "deterministic" | "repeat_hold" | "" (tier1/AI-disabled)
    route_reason: str | None = None
    significance: float | None = None
    deterministic_proposals: list[AgentProposalOut] = []
    zone_features: ZoneFeaturesOut | None = None
    candidate_scores: list[CandidateScoreOut] = []


# ---------------- Running totals (Step 8, Live Savings Ticker) ----------------


class RunningTotalsOut(CamelModel):
    kwh_saved_today: float
    cost_saved: float
    co2_avoided: float
    autonomous_decisions: int
    human_overrides: int
    avg_response_ms: float


# ---------------- Fault injection + near-miss ledger (Step 9) ----------------


class FaultInjectRequest(CamelModel):
    zone_id: int
    pattern: str = "stuck"  # "stuck" | "missing"


class NearMissOut(CamelModel):
    id: str
    t: float
    zone_id: int
    proposal: str
    reason: str


# ---------------- Natural language command interface (Step 10) ----------------


class CommandRequest(CamelModel):
    text: str


class ChatMessageOut(CamelModel):
    id: str
    t: float
    role: str
    refusal: bool = False
    text: str


# ---------------- Full metrics summary + comparison chart + alerts (Step 11) ----------------


class MetricsSummaryOut(CamelModel):
    kwh_saved_today: float
    cost_saved: float
    co2_avoided: float
    energy_saved_pct: float
    comfort_score_pct: float
    carbon_reduced_kg: float
    autonomous_decisions: int
    human_overrides: int
    avg_response_ms: float
    spark: list[float]


class ComparisonPointOut(CamelModel):
    t: float
    ai: float
    baseline: float
    carbon: float
    violation: int


class DailySavingsOut(CamelModel):
    date: str  # simulated calendar date, ISO (YYYY-MM-DD)
    kwh_saved: float
    cost_saved: float
    co2_avoided: float
    decisions: int


class AlertOut(CamelModel):
    id: str
    text: str
