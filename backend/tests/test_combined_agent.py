"""Tests for the combined single-call agent redesign (app.agents.combined_call),
which replaced 3 separate parallel Groq calls (EnergyAgent/ComfortAgent/
CarbonAgent) with 1 call returning all three personas' proposals, plus an
optional conditional second "verifier" call that only fires on a real
mode-collapse/low-confidence signal."""
import app.agents.combined_call as combined_call_mod
import pytest
from app.agents.combined_call import maybe_verify, propose_combined
from app.agents.features import compute_zone_features
from app.agents.key_pool import KeyPool
from app.agents.llm_client import LLMCallFailed
from app.building.rc_thermal import RCThermalEngine


def _valid_combined_response(action="setback_cooling", magnitude=2.0):
    return {
        "energy": {"proposed_action": action, "magnitude": magnitude, "reasoning": "energy view",
                   "estimated_energy_delta_kwh": -0.05, "estimated_comfort_delta": 0.02, "estimated_carbon_delta": -0.01, "confidence": 0.8},
        "comfort": {"proposed_action": "hold", "magnitude": 0.0, "reasoning": "comfort view",
                    "estimated_energy_delta_kwh": 0.0, "estimated_comfort_delta": 0.0, "estimated_carbon_delta": 0.0, "confidence": 0.9},
        "carbon": {"proposed_action": "precool", "magnitude": 1.0, "reasoning": "carbon view",
                   "estimated_energy_delta_kwh": 0.02, "estimated_comfort_delta": -0.01, "estimated_carbon_delta": -0.03, "confidence": 0.7},
    }


@pytest.fixture
def features():
    engine = RCThermalEngine()
    return compute_zone_features(engine, 1)


@pytest.mark.asyncio
async def test_combined_call_falls_back_to_three_holds_on_llm_failure(monkeypatch, features):
    async def failing(**kwargs):
        raise LLMCallFailed("no key configured")

    monkeypatch.setattr(combined_call_mod, "call_structured", failing)

    proposals = await propose_combined(features)

    assert len(proposals) == 3
    assert {p.agent for p in proposals} == {"EnergyAgent", "ComfortAgent", "CarbonAgent"}
    assert all(p.proposed_action == "hold" and p.confidence == 0.0 for p in proposals)


@pytest.mark.asyncio
async def test_combined_call_malformed_response_falls_back_to_all_three_holds(monkeypatch, features):
    """All-or-nothing by design: even if only ONE sub-object is malformed,
    every persona falls back to hold rather than partially trusting the
    response — this is the accepted cost of 3 calls collapsing into 1."""
    async def malformed(**kwargs):
        bad = _valid_combined_response()
        del bad["carbon"]["confidence"]  # missing a required field
        return bad

    monkeypatch.setattr(combined_call_mod, "call_structured", malformed)

    proposals = await propose_combined(features)

    assert len(proposals) == 3
    assert all(p.proposed_action == "hold" for p in proposals)


@pytest.mark.asyncio
async def test_combined_call_agent_identity_is_positional_not_model_reported(monkeypatch, features):
    """The schema never gives the model an "agent" field to fill in —
    identity comes purely from which fixed top-level key ("energy"/
    "comfort"/"carbon") the app reads."""
    async def fake(**kwargs):
        assert "agent" not in str(kwargs["schema"])  # schema itself carries no such field
        return _valid_combined_response()

    monkeypatch.setattr(combined_call_mod, "call_structured", fake)

    proposals = await propose_combined(features)
    by_agent = {p.agent: p for p in proposals}
    assert by_agent["EnergyAgent"].proposed_action == "setback_cooling"
    assert by_agent["ComfortAgent"].proposed_action == "hold"
    assert by_agent["CarbonAgent"].proposed_action == "precool"
    assert all(p.zone_id == 1 for p in proposals)


@pytest.mark.asyncio
async def test_combined_call_uses_key_pool_when_configured(monkeypatch, features):
    pool = KeyPool(["k1", "k2"])
    monkeypatch.setattr(combined_call_mod, "_pool", pool)

    seen_keys = []

    async def fake(**kwargs):
        seen_keys.append(kwargs["api_key"])
        return _valid_combined_response()

    monkeypatch.setattr(combined_call_mod, "call_structured", fake)

    await propose_combined(features)
    await propose_combined(features)

    assert seen_keys == ["k1", "k2"]  # rotated, not reused


@pytest.mark.asyncio
async def test_combined_call_reports_failure_to_key_pool(monkeypatch, features):
    pool = KeyPool(["k1", "k2"])
    monkeypatch.setattr(combined_call_mod, "_pool", pool)

    async def failing(**kwargs):
        raise LLMCallFailed("simulated 429")

    monkeypatch.setattr(combined_call_mod, "call_structured", failing)

    await propose_combined(features)  # acquires k1, fails, reports failure

    # k1 should now be in cooldown and skipped in favor of k2 on the very next acquire.
    assert pool.acquire() == "k2"


# ---------------- conditional verifier ----------------


@pytest.mark.asyncio
async def test_maybe_verify_skips_when_proposals_look_independent(monkeypatch, features):
    from app.agents.schemas import AgentProposal

    proposals = [
        AgentProposal(agent="EnergyAgent", zone_id=1, proposed_action="setback_cooling", magnitude=2.5,
                      reasoning="x", estimated_energy_delta_kwh=-0.05, estimated_comfort_delta=0.02,
                      estimated_carbon_delta=-0.01, confidence=0.9),
        AgentProposal(agent="ComfortAgent", zone_id=1, proposed_action="hold", magnitude=0.0,
                      reasoning="x", estimated_energy_delta_kwh=0.0, estimated_comfort_delta=0.0,
                      estimated_carbon_delta=0.0, confidence=0.9),
        AgentProposal(agent="CarbonAgent", zone_id=1, proposed_action="precool", magnitude=1.0,
                      reasoning="x", estimated_energy_delta_kwh=0.02, estimated_comfort_delta=-0.01,
                      estimated_carbon_delta=-0.03, confidence=0.9),
    ]

    call_count = 0

    async def fake(**kwargs):
        nonlocal call_count
        call_count += 1
        return _valid_combined_response()

    monkeypatch.setattr(combined_call_mod, "call_structured", fake)
    monkeypatch.setattr(combined_call_mod, "ENABLE_CONDITIONAL_VERIFIER", True)

    result = await maybe_verify(proposals, features, api_key="")

    assert call_count == 0  # no verifier call — nothing looked suspect
    assert result is proposals


@pytest.mark.asyncio
async def test_maybe_verify_triggers_on_collapsed_proposals(monkeypatch, features):
    from app.agents.schemas import AgentProposal

    # All three land on the same action with near-identical magnitude —
    # the mode-collapse signal.
    collapsed = [
        AgentProposal(agent=name, zone_id=1, proposed_action="setback_cooling", magnitude=2.0,
                      reasoning="x", estimated_energy_delta_kwh=-0.05, estimated_comfort_delta=0.02,
                      estimated_carbon_delta=-0.01, confidence=0.9)
        for name in ("EnergyAgent", "ComfortAgent", "CarbonAgent")
    ]

    call_count = 0

    async def fake(**kwargs):
        nonlocal call_count
        call_count += 1
        return _valid_combined_response(action="hold", magnitude=0.0)

    monkeypatch.setattr(combined_call_mod, "call_structured", fake)
    monkeypatch.setattr(combined_call_mod, "ENABLE_CONDITIONAL_VERIFIER", True)

    result = await maybe_verify(collapsed, features, api_key="")

    assert call_count == 1  # the backstop fired
    assert result[0].proposed_action == "hold"  # revised by the verifier pass


@pytest.mark.asyncio
async def test_maybe_verify_disabled_via_config_never_calls(monkeypatch, features):
    from app.agents.schemas import AgentProposal

    collapsed = [
        AgentProposal(agent=name, zone_id=1, proposed_action="setback_cooling", magnitude=2.0,
                      reasoning="x", estimated_energy_delta_kwh=-0.05, estimated_comfort_delta=0.02,
                      estimated_carbon_delta=-0.01, confidence=0.9)
        for name in ("EnergyAgent", "ComfortAgent", "CarbonAgent")
    ]

    call_count = 0

    async def fake(**kwargs):
        nonlocal call_count
        call_count += 1
        return _valid_combined_response()

    monkeypatch.setattr(combined_call_mod, "call_structured", fake)
    monkeypatch.setattr(combined_call_mod, "ENABLE_CONDITIONAL_VERIFIER", False)

    result = await maybe_verify(collapsed, features, api_key="")

    assert call_count == 0
    assert result is collapsed


@pytest.mark.asyncio
async def test_maybe_verify_failure_keeps_original_proposals(monkeypatch, features):
    from app.agents.schemas import AgentProposal

    collapsed = [
        AgentProposal(agent=name, zone_id=1, proposed_action="setback_cooling", magnitude=2.0,
                      reasoning="x", estimated_energy_delta_kwh=-0.05, estimated_comfort_delta=0.02,
                      estimated_carbon_delta=-0.01, confidence=0.9)
        for name in ("EnergyAgent", "ComfortAgent", "CarbonAgent")
    ]

    async def failing(**kwargs):
        raise LLMCallFailed("verifier call failed")

    monkeypatch.setattr(combined_call_mod, "call_structured", failing)
    monkeypatch.setattr(combined_call_mod, "ENABLE_CONDITIONAL_VERIFIER", True)

    result = await maybe_verify(collapsed, features, api_key="")

    assert result is collapsed  # backstop failing is not a new point of failure
