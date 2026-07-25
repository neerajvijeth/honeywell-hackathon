"""Step 8: persists every resolved decision (Tier 1 or Tier 2) to the
decision log, with a genuine counterfactual comparison — the chosen action
vs. RuleBasedController's baseline, simulated forward over the SAME short
fixed window using only data available at decision time (see
app.orchestration.counterfactual) — and updates the running totals the
frontend's Live Savings Ticker reads.

Returned factory produces an on_decision-shaped callable, same as
app.memory.providers.build_memory_recorder, so both attach to ControlLoop
without it changing again.
"""
import json
import time
import uuid
from dataclasses import asdict

from app.agents.features import compute_zone_features
from app.agents.supervisor import electricity_price_per_kwh, short_action_label
from app.building import weather
from app.building.zone_defs import ZONES_BY_ID
from app.models import DecisionLogEntry, RunningTotals
from app.orchestration.counterfactual import simulate_action_vs_baseline, total_energy_kwh_delta
from app.orchestration.tiers import DecisionOutcome
from app.schemas_api import (
    AgentProposalOut,
    CandidateScoreOut,
    DecisionDetailOut,
    TrajectoryPointOut,
    ZoneFeaturesOut,
)

DECISION_WINDOW_MINUTES = 20.0  # spec: "next 15-30 simulated minutes"

AGENT_DISPLAY_NAME = {
    "EnergyAgent": "Energy Agent",
    "ComfortAgent": "Comfort Agent",
    "CarbonAgent": "Carbon Agent",
}


def _agents_list(outcome: DecisionOutcome) -> list[str]:
    if outcome.tier == "tier1":
        return ["Safety Validator"]
    names = [AGENT_DISPLAY_NAME[p.agent] for p in outcome.all_proposals]
    names.append("Supervisor")
    if outcome.status == "Blocked":
        names.append("Safety Validator")
    return names


def _blocked_candidate(outcome: DecisionOutcome):
    if outcome.status != "Blocked" or not outcome.candidates:
        return None
    rejected = [c for c in outcome.candidates if not c.validation.approved]
    if not rejected:
        return None
    return max(rejected, key=lambda c: c.score)


def _candidate_scores_json(outcome: DecisionOutcome) -> str:
    """Supervisor's per-proposal weighted score (already computed in
    SupervisorAgent.decide, just not previously persisted) — only populated
    for the real LLM route, where `outcome.candidates` holds all 3 scored
    proposals. Empty for the deterministic/tier1 paths, which don't build a
    ScoredCandidate list."""
    return json.dumps([
        {"agent": c.proposal.agent, "score": c.score} for c in outcome.candidates
    ])


def build_decision_logger(engine, session_factory, broadcast=None):
    """`broadcast`, when supplied (Step 13 frontend transparency layer), gets
    the exact same full detail payload the historical decision-log detail
    endpoint (`GET /api/decisions/:id`) returns, pushed as a `"decision"` WS
    message — so the live feed and the historical inspector render from
    identical data with no separate code path to drift out of sync."""
    async def logger_fn(outcome: DecisionOutcome) -> None:
        zone = ZONES_BY_ID[outcome.zone_id]
        sim_time_s = engine.sim_time_s

        actual_series, baseline_series = simulate_action_vs_baseline(
            engine, outcome.zone_id, outcome.chosen_action, horizon_minutes=DECISION_WINDOW_MINUTES,
        )
        net_impact_kwh = total_energy_kwh_delta(actual_series, baseline_series)

        decision_text = outcome.chosen_action.description
        blocked_rule = None
        fallback_text = None
        missed_savings_kwh = None

        if outcome.status == "Blocked":
            blocked = _blocked_candidate(outcome)
            if blocked is not None:
                decision_text = f"{short_action_label(blocked.proposal.proposed_action, blocked.proposal.magnitude)} (proposed)"
                blocked_rule = blocked.validation.rule_triggered
                if blocked.proposal.estimated_energy_delta_kwh < 0:
                    missed_savings_kwh = abs(blocked.proposal.estimated_energy_delta_kwh)
            else:
                blocked_rule = outcome.validation.rule_triggered
            fallback_text = outcome.chosen_action.description

        features = compute_zone_features(engine, outcome.zone_id)

        entry_id = str(uuid.uuid4())
        t_ms = sim_time_s * 1000

        entry = DecisionLogEntry(
            id=entry_id,
            t=t_ms,
            zone_id=outcome.zone_id,
            zone_name=zone.name,
            decision=decision_text,
            status=outcome.status,
            net_impact_kwh=net_impact_kwh,
            reasoning=outcome.explanation,
            agents_json=json.dumps(_agents_list(outcome)),
            safety_check=outcome.validation.reason,
            blocked_rule=blocked_rule,
            fallback=fallback_text,
            missed_savings_kwh=missed_savings_kwh,
            baseline_json=json.dumps(baseline_series),
            actual_json=json.dumps(actual_series),
            feature_snapshot_json=json.dumps(asdict(features)),
            proposals_json=json.dumps([p.model_dump() for p in outcome.all_proposals]),
            # outcome.route is "" for genuine tier1 (or AI-disabled) decisions
            # where no agents were ever consulted — pass that through as-is
            # rather than mislabeling it "llm"; the frontend renders "" as a
            # distinct "rule-based only" badge.
            route=outcome.route,
            route_reason=outcome.route_reason,
            significance=outcome.significance,
            deterministic_proposals_json=json.dumps([p.model_dump() for p in outcome.deterministic_proposals]),
            candidates_json=_candidate_scores_json(outcome),
        )

        with session_factory() as session:
            session.add(entry)

            totals = session.get(RunningTotals, 1) or RunningTotals(id=1)
            saved_kwh = max(0.0, -net_impact_kwh)
            totals.kwh_saved_total += saved_kwh
            totals.cost_saved_total_inr += saved_kwh * electricity_price_per_kwh(sim_time_s)
            totals.co2_avoided_kg_total += saved_kwh * (weather.grid_carbon_intensity_g_per_kwh(sim_time_s) / 1000.0)
            totals.autonomous_decisions_count += 1
            totals.decisions_total += 1
            totals.sum_response_ms += outcome.elapsed_ms
            session.add(totals)

            session.commit()

        if broadcast is not None:
            # Built entirely from local values computed above the `with
            # session_factory()` block, not from `entry` — SQLAlchemy expires
            # an ORM instance's attributes on commit, and `entry` is no
            # longer attached to a session by this point (accessing entry.*
            # here previously raised DetachedInstanceError on every single
            # decision tick, silently breaking this broadcast entirely).
            detail = DecisionDetailOut(
                id=entry_id,
                t=t_ms,
                zone_id=outcome.zone_id,
                zone_name=zone.name,
                decision=decision_text,
                status=outcome.status,
                net_impact_kwh=net_impact_kwh,
                reasoning=outcome.explanation,
                agents=_agents_list(outcome),
                safety_check=outcome.validation.reason,
                blocked_rule=blocked_rule,
                fallback=fallback_text,
                missed_savings_kwh=missed_savings_kwh,
                baseline=[TrajectoryPointOut(**p) for p in baseline_series],
                actual=[TrajectoryPointOut(**p) for p in actual_series],
                agent_proposals=[AgentProposalOut(**p.model_dump()) for p in outcome.all_proposals],
                route=outcome.route,
                route_reason=outcome.route_reason,
                significance=outcome.significance,
                deterministic_proposals=[
                    AgentProposalOut(**p.model_dump()) for p in outcome.deterministic_proposals
                ],
                zone_features=ZoneFeaturesOut(**asdict(features)),
                candidate_scores=[
                    CandidateScoreOut(agent=c.proposal.agent, score=c.score) for c in outcome.candidates
                ],
            )
            await broadcast("decision", detail.model_dump(by_alias=True))

    return logger_fn
