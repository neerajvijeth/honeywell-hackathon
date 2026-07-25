"""Always-available, zero-LLM, zero-dependency safe default. Used as (a)
the Tier-1 responder when a hard limit is already violated or every agent
proposal is rejected, and (b) the automatic fallback whenever the LLM layer
times out or fails schema validation twice (Step 5)."""
from app.building.schemas import ZoneDynamicState
from app.building.zone_defs import ZoneStatic
from app.domain import ProposedAction
from app.models import SafetyLimits


class RuleBasedController:
    # Push past the violated bound by this much (not just barely back to
    # the edge) so the zone actually recovers into a comfortable part of
    # the band, not straight back to the line it just crossed.
    CORRECTION_MARGIN_C = 2.0
    # Cap a single tick's push -- deliberately at the aggressive end of what
    # EnergyAgent's own prompt calls "large" (2-4C), since this only fires
    # when a hard safety limit is ALREADY being violated, where a passive
    # hold would leave the zone stuck out of bounds indefinitely (found
    # 2026-07-25: a zone's temp fell for the entire visible history because
    # "hold" never attempts to correct the very violation that triggered it).
    MAX_CORRECTION_C = 3.0
    # CO2 correction nudges ventilation up by this fraction per tick.
    VENTILATION_BOOST_FRAC = 0.3

    def propose(
        self,
        zone: ZoneStatic,
        zone_state: ZoneDynamicState,
        limits: SafetyLimits | None = None,
    ) -> ProposedAction:
        """`limits` is only passed by callers that already know this is a
        genuine Tier-1 hard-limit violation (see app.orchestration.tiers) —
        callers using this as a generic "AI disabled" or "all proposals
        rejected" fallback for an otherwise-fine zone should omit it and get
        a pure hold, since there's nothing to correct in that case."""
        if limits is not None and not zone_state.fault:
            if zone_state.temp_c < limits.temp_min_c:
                deficit = limits.temp_min_c - zone_state.temp_c
                wanted = min(deficit + self.CORRECTION_MARGIN_C, self.MAX_CORRECTION_C)
                # Never propose a resulting setpoint SafetyValidator would
                # itself reject -- clamp to what's still inside the band.
                delta = max(0.0, min(wanted, limits.temp_max_c - zone_state.setpoint_c))
                if delta > 0.0:
                    return ProposedAction(
                        zone_id=zone.id,
                        source="RuleBasedController",
                        description=(
                            f"Corrective warm-up: raise setpoint {delta:.1f}C "
                            f"(temp {zone_state.temp_c:.1f}C is {deficit:.1f}C below the "
                            f"{limits.temp_min_c:.1f}C floor)"
                        ),
                        setpoint_delta_c=delta,
                    )
            elif zone_state.temp_c > limits.temp_max_c:
                excess = zone_state.temp_c - limits.temp_max_c
                wanted = min(excess + self.CORRECTION_MARGIN_C, self.MAX_CORRECTION_C)
                delta = max(0.0, min(wanted, zone_state.setpoint_c - limits.temp_min_c))
                if delta > 0.0:
                    return ProposedAction(
                        zone_id=zone.id,
                        source="RuleBasedController",
                        description=(
                            f"Corrective cool-down: lower setpoint {delta:.1f}C "
                            f"(temp {zone_state.temp_c:.1f}C is {excess:.1f}C above the "
                            f"{limits.temp_max_c:.1f}C ceiling)"
                        ),
                        setpoint_delta_c=-delta,
                    )
            if zone_state.co2_ppm > limits.co2_max_ppm:
                boost = min(1.0, zone_state.ventilation_frac + self.VENTILATION_BOOST_FRAC)
                if boost > zone_state.ventilation_frac:
                    return ProposedAction(
                        zone_id=zone.id,
                        source="RuleBasedController",
                        description=(
                            f"Corrective ventilation boost to {boost:.0%} "
                            f"(CO2 {zone_state.co2_ppm:.0f}ppm above the "
                            f"{limits.co2_max_ppm:.0f}ppm limit)"
                        ),
                        ventilation_frac=boost,
                    )
        return ProposedAction(
            zone_id=zone.id,
            source="RuleBasedController",
            description="Hold last setpoint (rule-based safe default)",
            setpoint_delta_c=0.0,
        )
