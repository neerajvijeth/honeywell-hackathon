"""Deterministic stand-ins for EnergyAgent/ComfortAgent/CarbonAgent, used in
two places:

1. Step 12 benchmark: exclusively because this environment has no
   GROQ_API_KEY configured. The real, deployed agents (app/agents/
   energy_agent.py etc.) are LLM-first with a "hold" fallback — running the
   benchmark against the real agents as actually deployed here would
   legitimately show ~0% difference from the RuleBasedController baseline,
   since every decision degrades to "hold" without a working LLM (this is
   exercised directly in run_realistic_as_deployed() in runner.py, to prove
   that honestly rather than hide it).

2. Step 13's intelligent LLM router (app.orchestration.router): live, in
   production, as the cheap pre-LLM significance signal — deciding whether a
   zone's Tier 2 decision is worth a real LLM call at all, BEFORE any Groq
   call happens. This is a real production dependency now, not just a
   benchmark convenience; if these heuristics drift from what the real
   agents would actually decide, that drift is bounded by the router's
   staleness ceiling (ROUTER_STALENESS_CEILING_S, app/config.py), which
   forces a periodic real-LLM check regardless.

These classes implement the SAME heuristics described in each real agent's
system prompt (see app/agents/*_agent.py), computed deterministically
instead of via a language model, so both the benchmark and the router show
the system's INTENDED behavior. Every proposal's estimated_*_delta fields
are computed via the same physics counterfactual helper
(app.orchestration.counterfactual) the real supervisor scoring uses — never
fabricated constants — so scoring behaves identically to the live system.
"""
from app.agents.features import ZoneFeatures
from app.agents.schemas import AgentProposal, ProposedActionKind
from app.agents.supervisor import proposal_to_action
from app.orchestration.counterfactual import aggregate_deltas, simulate_action_vs_baseline, total_energy_kwh_delta


async def _build_proposal(
    engine, agent: str, zone_id: int, action_kind: ProposedActionKind, magnitude: float, reasoning: str, confidence: float,
) -> AgentProposal:
    placeholder = AgentProposal(
        agent=agent, zone_id=zone_id, proposed_action=action_kind, magnitude=magnitude,
        reasoning=reasoning, estimated_energy_delta_kwh=0.0, estimated_comfort_delta=0.0,
        estimated_carbon_delta=0.0, confidence=confidence,
    )
    zone_state = engine.read_zone_state(zone_id)
    action = proposal_to_action(placeholder, zone_state)
    actual_series, baseline_series = simulate_action_vs_baseline(engine, zone_id, action, horizon_minutes=15.0)
    energy_delta = total_energy_kwh_delta(actual_series, baseline_series)
    other_deltas = aggregate_deltas(actual_series, baseline_series)
    return AgentProposal(
        agent=agent, zone_id=zone_id, proposed_action=action_kind, magnitude=magnitude, reasoning=reasoning,
        estimated_energy_delta_kwh=energy_delta,
        estimated_comfort_delta=other_deltas["comfort_delta_pmv"],
        estimated_carbon_delta=other_deltas["carbon_delta_kg"],
        confidence=confidence,
    )


class DeterministicEnergyAgent:
    """Mirrors app/agents/energy_agent.py's prompt: propose the most
    aggressive plausible saving on low/dropping occupancy; never
    self-moderate for *thermal* comfort (the Supervisor's band guard does
    that). It does, however, respect the occupancy FORECAST — setting a zone
    back moments before people arrive just means the zone is still recovering
    (and out of the comfort band) at occupancy, so a setback is only proposed
    when occupancy is not forecast to return within the window."""

    NAME = "EnergyAgent"
    RETURNING_PCT = 25  # occupancy forecast at/above this = "people coming back soon"

    async def propose(self, engine, features: ZoneFeatures) -> AgentProposal:
        returning = features.occupancy_forecast_30min_pct >= self.RETURNING_PCT
        dropping = features.occupancy_forecast_30min_pct < features.occupancy_now_pct - 10
        if (features.occupancy_now_pct < 20 or dropping) and not returning:
            return await _build_proposal(
                engine, self.NAME, features.zone_id, "setback_cooling", 2.5,
                "Low/dropping occupancy, not forecast to return — aggressive setback to save energy.", 0.85,
            )
        if features.cooling_demand_frac > 0.1 and not returning:
            return await _build_proposal(
                engine, self.NAME, features.zone_id, "setback_cooling", 1.0,
                "Cooling demand present, occupancy not returning imminently — moderate setback.", 0.7,
            )
        return await _build_proposal(engine, self.NAME, features.zone_id, "hold", 0.0, "No safe energy-saving move (occupancy returning or already low demand).", 0.5)


class DeterministicComfortAgent:
    """Mirrors app/agents/comfort_agent.py's prompt: correct PMV back
    toward the -0.5..+0.5 band, prioritize an imminent booking."""

    NAME = "ComfortAgent"
    COMFORT_BAND = 0.5

    async def propose(self, engine, features: ZoneFeatures) -> AgentProposal:
        if abs(features.pmv) > self.COMFORT_BAND:
            magnitude = min(1.5, abs(features.pmv))
            kind = "setback_heating" if features.pmv > 0 else "setback_cooling"
            return await _build_proposal(
                engine, self.NAME, features.zone_id, kind, magnitude,
                f"PMV {features.pmv:+.2f} outside comfort band — corrective action.", 0.8,
            )
        if features.minutes_to_next_booking is not None and features.minutes_to_next_booking < 20:
            return await _build_proposal(
                engine, self.NAME, features.zone_id, "precool", 1.0,
                "Booking imminent — pre-cool ahead of arrival.", 0.75,
            )
        return await _build_proposal(engine, self.NAME, features.zone_id, "hold", 0.0, "PMV within comfort band, no booking imminent.", 0.6)


class DeterministicCarbonAgent:
    """Mirrors app/agents/carbon_agent.py's prompt: shift load ahead of a
    forecast carbon spike, or bank cheap energy during the current low."""

    NAME = "CarbonAgent"
    SPIKE_RATIO = 1.3

    async def propose(self, engine, features: ZoneFeatures) -> AgentProposal:
        if features.carbon_forecast_3h:
            peak = max(p["carbon_g_per_kwh"] for p in features.carbon_forecast_3h)
            trough = min(p["carbon_g_per_kwh"] for p in features.carbon_forecast_3h)
            if peak >= features.grid_carbon_now_g_per_kwh * self.SPIKE_RATIO:
                return await _build_proposal(
                    engine, self.NAME, features.zone_id, "precool", 1.0,
                    f"Carbon spike forecast ({peak:.0f} gCO2/kWh) — shifting load to the clean window now.", 0.8,
                )
            if features.grid_carbon_now_g_per_kwh <= trough * 1.05:
                return await _build_proposal(
                    engine, self.NAME, features.zone_id, "setback_cooling", 0.5,
                    "Grid near its cleanest point — banking cheap thermal mass.", 0.65,
                )
        return await _build_proposal(engine, self.NAME, features.zone_id, "hold", 0.0, "No forecast basis for a shift.", 0.5)
