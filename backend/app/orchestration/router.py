"""Step 13: cheap, LLM-free routing signal deciding whether a zone's Tier 2
decision actually needs a real LLM call. Runs the existing deterministic
benchmark stand-in agents (app.benchmark.deterministic_agents — physics-
grounded via the real counterfactual helper, not fabricated) against the
same ZoneFeatures the real agents would see, scores them with the real
SupervisorAgent.score_proposal, and compares against a synthetic zero-delta
"hold" baseline. A zone whose best deterministic proposal barely beats
holding gets the deterministic result directly instead of spending an LLM
call on a decision the LLM would very likely also just... hold on.

Two-phase by design: `rank_zone` computes the pure signal (no route
decision yet) so app.orchestration.loop can rank ALL zones in a tick before
any budget is spent; `finalize` then turns a rank plus a budget-granted
flag into the actual DecisionOutcome-shaping verdict. `evaluate` is the
single-zone convenience wrapper for callers (e.g. a standalone
run_zone_decision call) that have no cross-zone budget to share."""
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from app.agents.features import ZoneFeatures
from app.agents.schemas import AgentProposal
from app.agents.supervisor import ENERGY_NORM_KWH, SupervisorAgent
from app.benchmark.deterministic_agents import (
    DeterministicCarbonAgent,
    DeterministicComfortAgent,
    DeterministicEnergyAgent,
)
from app.building.rc_thermal import pmv_estimate
from app.building.schemas import ZoneDynamicState
from app.building.zone_defs import ZoneStatic
from app.config import ROUTER_MEMORY_CONFIDENCE_WEIGHT, ROUTER_SIGNIFICANCE_THRESHOLD, ROUTER_STALENESS_CEILING_S
from app.memory.store import find_similar_cases

Route = Literal["llm", "deterministic", "repeat_hold"]

_det_energy = DeterministicEnergyAgent()
_det_comfort = DeterministicComfortAgent()
_det_carbon = DeterministicCarbonAgent()

# Real wall-clock time (NOT engine.sim_time_s) each zone last got a REAL LLM
# decision. Process-lifetime only, like SafetyValidator's own _hvac_history —
# this is live control-loop bookkeeping, not an audit record (that's the
# decision log). Deliberately wall-clock, not sim-time: staleness exists to
# bound real LLM-call/rate-limit/cost exposure and real-world drift between
# the deterministic stand-ins and actual agent behavior, which are both
# real-time concerns. The RC-thermal test engine advances sim_time_s 1:1
# with real seconds, but the live EnergyPlusEngine advances its simulated
# clock in fixed ~15-minute jumps per physics tick regardless of real time
# elapsed — using sim_time_s here would make ROUTER_STALENESS_CEILING_S mean
# a wildly different amount of real time depending on which physics engine
# is active (confirmed live: zones were getting force-escalated almost every
# tick under EnergyPlus, not every ~30 real minutes as intended).
_last_llm_decision_wall_time: dict[int, float] = {}


def mark_llm_decision(zone_id: int) -> None:
    _last_llm_decision_wall_time[zone_id] = time.time()


def staleness_seconds(zone_id: int) -> float:
    last = _last_llm_decision_wall_time.get(zone_id)
    if last is None:
        return float("inf")  # never had a real LLM decision yet
    return max(0.0, time.time() - last)


def has_real_decision(zone_id: int) -> bool:
    return zone_id in _last_llm_decision_wall_time


def _hold_proposal(zone_id: int) -> AgentProposal:
    return AgentProposal(
        agent="EnergyAgent", zone_id=zone_id, proposed_action="hold", magnitude=0.0,
        reasoning="Synthetic hold baseline for router significance scoring.",
        estimated_energy_delta_kwh=0.0, estimated_comfort_delta=0.0, estimated_carbon_delta=0.0,
        confidence=1.0,
    )


def _hour_and_day_type(sim_time_s: float) -> tuple[int, str]:
    dt = datetime.fromtimestamp(sim_time_s, tz=timezone.utc)
    return dt.hour, ("weekend" if dt.weekday() >= 5 else "weekday")


def memory_confidence(session_factory, zone: ZoneStatic, features: ZoneFeatures, hour_of_day: int, day_type: str, top_k: int = 5) -> float:
    """0..1: how much historical precedent we have for this exact situation,
    and how accurate that precedent turned out to be. Reuses
    SupervisorAgent's own ENERGY_NORM_KWH scale so "low error" means the
    same thing here as it does everywhere else deltas get judged."""
    records = find_similar_cases(
        session_factory,
        zone_id=zone.id, zone_type=zone.type, outdoor_temp_c=features.outdoor_temp_c,
        occupancy_pct=features.occupancy_now_pct, hour_of_day=hour_of_day, day_type=day_type,
        top_k=top_k,
    )
    if not records:
        return 0.0
    mean_abs_error = sum(abs(r.predicted_energy_delta_kwh - r.actual_energy_delta_kwh) for r in records) / len(records)
    accuracy = max(0.0, 1.0 - mean_abs_error / ENERGY_NORM_KWH)
    density = min(1.0, len(records) / top_k)
    return accuracy * density


@dataclass
class RankResult:
    zone_id: int
    significance: float  # best deterministic proposal's score minus a synthetic hold's score, memory-adjusted
    staleness_s: float
    forced: bool  # staleness ceiling tripped since a PRIOR real decision -> unconditionally bypasses the budget
    never_observed: bool  # zone has no prior real decision at all -> eligible, but competes for budget normally
    proposals: list[AgentProposal] = field(default_factory=list)
    best_proposal: AgentProposal | None = None


@dataclass
class RouteVerdict:
    zone_id: int
    use_llm: bool
    route: Route
    reason: str
    significance: float
    proposals: list[AgentProposal] = field(default_factory=list)
    best_proposal: AgentProposal | None = None


async def _run_deterministic_agents(engine, features: ZoneFeatures) -> list[AgentProposal]:
    return [
        await _det_energy.propose(engine, features),
        await _det_comfort.propose(engine, features),
        await _det_carbon.propose(engine, features),
    ]


async def rank_zone(
    zone: ZoneStatic,
    engine,
    supervisor: SupervisorAgent,
    session_factory,
    features: ZoneFeatures,
    zone_state: ZoneDynamicState,
    sim_time_s: float,
) -> RankResult:
    """Pure signal, no LLM call, no route decision — safe to run for every
    zone every tick before any budget is spent."""
    proposals = await _run_deterministic_agents(engine, features)
    # Reuses SupervisorAgent's own policy-weights read rather than
    # re-implementing it — same Tier-1-only read `decide()` already does.
    weights = supervisor._read_policy_weights()
    current_abs_pmv = abs(pmv_estimate(zone_state.temp_c, zone_state.humidity_pct))

    scored = [(p, supervisor.score_proposal(p, weights, sim_time_s, current_abs_pmv)) for p in proposals]
    best_proposal, best_score = max(scored, key=lambda ps: ps[1])
    hold_score = supervisor.score_proposal(_hold_proposal(zone.id), weights, sim_time_s, current_abs_pmv)
    raw_significance = best_score - hold_score

    hour, day_type = _hour_and_day_type(sim_time_s)
    confidence = memory_confidence(session_factory, zone, features, hour, day_type)
    significance = raw_significance - ROUTER_MEMORY_CONFIDENCE_WEIGHT * confidence

    staleness = staleness_seconds(zone.id)
    never_observed = not has_real_decision(zone.id)
    # Only a zone that HAS previously had a real decision, and has since
    # drifted stale, unconditionally bypasses the budget — a zone that's
    # simply never been checked yet (e.g. right after server startup)
    # shouldn't force every zone through the LLM at once regardless of
    # budget; it's still eligible to compete (see is_eligible), just not a
    # forced override.
    forced = (not never_observed) and staleness >= ROUTER_STALENESS_CEILING_S

    return RankResult(
        zone_id=zone.id, significance=significance, staleness_s=staleness, forced=forced,
        never_observed=never_observed, proposals=proposals, best_proposal=best_proposal,
    )


def is_eligible(rank: RankResult) -> bool:
    """Whether a zone even competes for the shared LLM budget this tick."""
    return rank.forced or rank.never_observed or rank.significance >= ROUTER_SIGNIFICANCE_THRESHOLD


def finalize(rank: RankResult, granted_llm: bool) -> RouteVerdict:
    if granted_llm:
        if rank.forced:
            reason = f"staleness {rank.staleness_s:.0f}s >= ceiling {ROUTER_STALENESS_CEILING_S:.0f}s"
        elif rank.never_observed:
            reason = "zone has no prior real decision yet — first check"
        else:
            reason = f"significance {rank.significance:.3f} met threshold {ROUTER_SIGNIFICANCE_THRESHOLD:.3f} and cleared the tick's LLM budget"
        return RouteVerdict(
            zone_id=rank.zone_id, use_llm=True, route="llm", reason=reason,
            significance=rank.significance, proposals=rank.proposals, best_proposal=rank.best_proposal,
        )

    if rank.best_proposal is not None and rank.best_proposal.proposed_action == "hold":
        route, reason = "repeat_hold", "deterministic best action is hold — no LLM call needed"
    else:
        route, reason = "deterministic", f"significance {rank.significance:.3f} handled by the deterministic path"
    return RouteVerdict(
        zone_id=rank.zone_id, use_llm=False, route=route, reason=reason,
        significance=rank.significance, proposals=rank.proposals, best_proposal=rank.best_proposal,
    )


async def evaluate(
    zone: ZoneStatic,
    engine,
    supervisor: SupervisorAgent,
    session_factory,
    features: ZoneFeatures,
    zone_state: ZoneDynamicState,
    sim_time_s: float,
) -> RouteVerdict:
    """Single-zone convenience path (no cross-zone budget to share, so an
    eligible zone always gets its LLM call — there's nothing to ration
    against)."""
    rank = await rank_zone(zone, engine, supervisor, session_factory, features, zone_state, sim_time_s)
    return finalize(rank, granted_llm=is_eligible(rank))
