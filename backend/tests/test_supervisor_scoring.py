"""Step 5 Supervisor tests. Uses hand-built AgentProposal objects — no LLM
call anywhere in this file — so the deterministic scoring/safety-gating
logic is tested independent of Groq availability."""
from datetime import datetime, timezone

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.agents.schemas import AgentProposal
from app.agents.supervisor import (
    PEAK_HOURS,
    SupervisorAgent,
    electricity_price_per_kwh,
    proposal_to_action,
)
from app.building.schemas import ZoneDynamicState
from app.building.zone_defs import ZONES_BY_ID
from app.db import init_db
from app.models import PolicyWeights
from app.safety.validator import SafetyValidator

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def _set_weights(energy, comfort, carbon, cost, mode="Balanced"):
    with Session(test_engine) as session:
        pw = session.get(PolicyWeights, 1)
        pw.energy, pw.comfort, pw.carbon, pw.cost, pw.mode = energy, comfort, carbon, cost, mode
        session.add(pw)
        session.commit()


def _state(**overrides) -> ZoneDynamicState:
    defaults = dict(
        zone_id=1, temp_c=23.0, humidity_pct=50.0, occupancy_pct=50.0,
        co2_ppm=600.0, setpoint_c=23.0, hvac_status="idle", fault=False,
        ventilation_frac=1.0, history=[],
    )
    defaults.update(overrides)
    return ZoneDynamicState(**defaults)


def _proposal(agent, energy=0.0, comfort=0.0, carbon=0.0, confidence=0.8, action="hold", magnitude=0.0, zone_id=1):
    return AgentProposal(
        agent=agent, zone_id=zone_id, proposed_action=action, magnitude=magnitude,
        reasoning=f"{agent} test proposal", estimated_energy_delta_kwh=energy,
        estimated_comfort_delta=comfort, estimated_carbon_delta=carbon, confidence=confidence,
    )


def _midday_sim_time() -> float:
    # a fixed weekday midday timestamp, outside PEAK_HOURS (18-22)
    return datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc).timestamp()


def _peak_sim_time() -> float:
    return datetime(2026, 7, 20, 19, 0, tzinfo=timezone.utc).timestamp()


# ---------------- scoring math ----------------


def test_energy_only_weights_prefers_biggest_energy_saving():
    _set_weights(100, 0, 0, 0)
    sup = SupervisorAgent(SafetyValidator(_session_factory), _session_factory)
    weights = sup._read_policy_weights()
    t = _midday_sim_time()

    small_save = _proposal("EnergyAgent", energy=-1.0)
    big_save = _proposal("EnergyAgent", energy=-5.0)
    assert sup.score_proposal(big_save, weights, t) > sup.score_proposal(small_save, weights, t)


def test_comfort_only_weights_prefers_comfort_improvement_even_if_costly():
    _set_weights(0, 100, 0, 0)
    sup = SupervisorAgent(SafetyValidator(_session_factory), _session_factory)
    weights = sup._read_policy_weights()
    t = _midday_sim_time()

    comfort_win_energy_loss = _proposal("ComfortAgent", energy=+3.0, comfort=-0.8)  # uses more energy, improves comfort
    energy_win_comfort_loss = _proposal("EnergyAgent", energy=-3.0, comfort=+0.8)  # saves energy, worsens comfort
    assert sup.score_proposal(comfort_win_energy_loss, weights, t) > sup.score_proposal(energy_win_comfort_loss, weights, t)


def test_electricity_price_is_higher_in_peak_hours():
    assert electricity_price_per_kwh(_peak_sim_time()) > electricity_price_per_kwh(_midday_sim_time())


# ---------------- proposal -> action mapping ----------------


def test_proposal_to_action_setback_cooling_raises_setpoint():
    p = _proposal("EnergyAgent", action="setback_cooling", magnitude=2.0)
    action = proposal_to_action(p, _state(setpoint_c=23.0))
    assert action.setpoint_delta_c == 2.0


def test_proposal_to_action_reduce_ventilation_scales_from_current():
    p = _proposal("EnergyAgent", action="reduce_ventilation", magnitude=0.5)
    action = proposal_to_action(p, _state(ventilation_frac=0.8))
    assert action.ventilation_frac == 0.4


# ---------------- decide(): safety gating + picking the winner ----------------


def test_decide_picks_highest_scoring_safe_proposal_and_never_blends():
    _set_weights(50, 30, 10, 10)
    sup = SupervisorAgent(SafetyValidator(_session_factory), _session_factory)
    zone = ZONES_BY_ID[1]  # Perimeter Office, temp bounds 19-26
    state = _state(zone_id=1, setpoint_c=23.0, occupancy_pct=10.0)

    weak = _proposal("ComfortAgent", energy=-0.5, comfort=-0.1, action="setback_cooling", magnitude=0.5)
    strong = _proposal("EnergyAgent", energy=-3.0, comfort=+0.2, action="setback_cooling", magnitude=1.5)
    carbon = _proposal("CarbonAgent", energy=-1.0, carbon=-0.5, action="hold", magnitude=0.0)

    decision = sup.decide(zone, state, [weak, strong, carbon], _midday_sim_time())
    assert decision.status == "Executed"
    assert decision.chosen_proposal.agent == "EnergyAgent"
    # chosen action must equal exactly one candidate's mapped action, not an average
    assert decision.chosen_action.setpoint_delta_c == 1.5


def test_decide_falls_back_to_rule_based_when_all_proposals_unsafe():
    """2026-07-25: setpoint-based proposals (setback_cooling/heating/precool)
    are no longer excludable this way -- proposal_to_action now clamps an
    oversized setpoint delta to the largest one still inside the safety
    band (see its docstring), rather than submitting the raw, out-of-band
    delta for SafetyValidator to flatly reject. That's an intentional fix
    (a fixed-magnitude ask used to get rejected outright every tick instead
    of the system taking the best safe version of it) -- see
    test_decide_100pct_energy_weight_clamps_unsafe_proposal_to_band_edge
    below for that behavior. This test now exercises a kind of unsafe
    proposal clamping doesn't touch at all (ventilation/CO2), so the
    all-rejected -> rule-based fallback path still has real coverage."""
    sup = SupervisorAgent(SafetyValidator(_session_factory), _session_factory)
    zone = ZONES_BY_ID[1]  # co2_max_ppm 1000
    state = _state(zone_id=1, setpoint_c=23.0, occupancy_pct=95.0, co2_ppm=950.0, ventilation_frac=1.0)

    # Cutting ventilation to near-zero on a near-full, already-near-limit
    # zone projects CO2 well past co2_max_ppm -- proposal_to_action has no
    # clamp for ventilation_frac, so this stays genuinely unsafe.
    unsafe_vent_cut = _proposal("EnergyAgent", action="reduce_ventilation", magnitude=0.95)

    decision = sup.decide(zone, state, [unsafe_vent_cut], _midday_sim_time())
    assert decision.chosen_proposal is None
    assert decision.chosen_action.description == "Hold last setpoint (rule-based safe default)"
    assert decision.status == "Executed"  # holding is always safe


def test_decide_100pct_energy_weight_clamps_unsafe_proposal_to_band_edge():
    """Same hard rule as Step 4 (safety can never be bought off by policy
    weight), exercised through the full Supervisor path -- but updated
    2026-07-25: an oversized setpoint ask is no longer discarded, it's
    clamped to the largest still-safe move in the same direction (see
    proposal_to_action's docstring) and then judged on its merits like any
    other proposal. A 100%-energy policy legitimately preferring the
    largest SAFE saving over a timid one is not a safety bypass -- nothing
    outside [temp_min_c, temp_max_c] is ever executed, which the assertions
    below confirm directly."""
    _set_weights(100, 0, 0, 0)
    sup = SupervisorAgent(SafetyValidator(_session_factory), _session_factory)
    zone = ZONES_BY_ID[1]  # temp bounds 19-26
    state = _state(zone_id=1, setpoint_c=23.0)

    huge_saving_but_unsafe = _proposal("EnergyAgent", energy=-50.0, action="setback_cooling", magnitude=15.0)  # raw setpoint 38C
    tiny_safe_saving = _proposal("EnergyAgent", energy=-0.5, action="setback_cooling", magnitude=0.5)

    decision = sup.decide(zone, state, [huge_saving_but_unsafe, tiny_safe_saving], _midday_sim_time())
    assert decision.chosen_proposal is not None
    # Clamped to exactly the band edge (26 - 23 = 3.0), never the raw +15.
    assert decision.chosen_action.setpoint_delta_c == 3.0
    assert state.setpoint_c + decision.chosen_action.setpoint_delta_c == 26.0  # never past temp_max_c

    _set_weights(30, 30, 25, 15)  # restore
