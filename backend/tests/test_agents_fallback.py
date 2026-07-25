"""Step 5 tests for the agent layer's degrade-gracefully path. This test
env has no GROQ_API_KEY set (matches this build's actual state), so these
exercise the REAL fallback-to-RuleBasedController behavior, not a mock.

AEGIS manages a single zone (id 1, Perimeter Office) as of 2026-07-25 — see
app.building.zone_defs's docstring — so every test below targets zone 1."""
import app.agents.base as base_mod
import app.agents.combined_call as combined_call_mod
import pytest
from app.agents.carbon_agent import CarbonAgent
from app.agents.comfort_agent import ComfortAgent
from app.agents.energy_agent import EnergyAgent
from app.agents.features import compute_zone_features, format_features_prompt
from app.agents.orchestrator import run_agents_for_zone
from app.building.rc_thermal import RCThermalEngine
from app.config import GROQ_API_KEY


def test_no_groq_key_in_this_test_environment():
    # Documents the environment this suite actually ran in — if this ever
    # flips true, the tests below still pass either way (real call vs
    # fallback), but it's worth knowing which path was exercised.
    assert GROQ_API_KEY == ""


def test_compute_zone_features_is_sane():
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    assert features.zone_id == 1
    assert features.zone_type == "Perimeter Office"
    assert -2.0 <= features.pmv <= 2.0
    assert 0.0 <= features.cooling_demand_frac <= 1.0
    # Only a Conference Room zone gets a real booking forecast — this is
    # the only zone type in the system, so it's always None. Confirms the
    # zone-type special case degrades gracefully rather than erroring.
    assert features.minutes_to_next_booking is None
    assert len(features.carbon_forecast_3h) > 0


def test_feature_prompt_is_compact_not_a_raw_dump():
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    prompt = format_features_prompt(features)
    assert len(prompt) < 1200  # compact, not a raw sensor/history dump
    assert "history" not in prompt.lower()


@pytest.mark.asyncio
async def test_each_agent_falls_back_to_hold_without_groq_key():
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)

    for agent_cls, name in ((EnergyAgent, "EnergyAgent"), (ComfortAgent, "ComfortAgent"), (CarbonAgent, "CarbonAgent")):
        proposal = await agent_cls().propose(features)
        assert proposal.agent == name
        assert proposal.zone_id == 1
        assert proposal.proposed_action == "hold"
        assert proposal.confidence == 0.0


@pytest.mark.asyncio
async def test_orchestrator_combined_call_returns_three_proposals():
    """run_agents_for_zone was 3 separate parallel Groq calls; it's now 1
    combined call (app.agents.combined_call.propose_combined) that still
    returns exactly 3 named proposals — everything downstream (Supervisor,
    SafetyValidator, decision log, frontend) is unaffected either way."""
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    proposals = await run_agents_for_zone(features)
    assert len(proposals) == 3
    assert {p.agent for p in proposals} == {"EnergyAgent", "ComfortAgent", "CarbonAgent"}
    assert all(p.zone_id == 1 for p in proposals)


@pytest.mark.asyncio
async def test_orchestrator_makes_exactly_one_llm_call(monkeypatch):
    """The whole point of the combined-call redesign: one decision should
    cost exactly one real Groq call in the common case (no mode-collapse/
    low-confidence signal to trigger the conditional verifier)."""
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)

    call_count = 0

    async def fake_call_structured(**kwargs):
        nonlocal call_count
        call_count += 1
        return {
            "energy": {"proposed_action": "setback_cooling", "magnitude": 2.0, "reasoning": "energy view",
                       "estimated_energy_delta_kwh": -0.05, "estimated_comfort_delta": 0.02, "estimated_carbon_delta": -0.01, "confidence": 0.8},
            "comfort": {"proposed_action": "hold", "magnitude": 0.0, "reasoning": "comfort view",
                        "estimated_energy_delta_kwh": 0.0, "estimated_comfort_delta": 0.0, "estimated_carbon_delta": 0.0, "confidence": 0.9},
            "carbon": {"proposed_action": "precool", "magnitude": 1.0, "reasoning": "carbon view",
                       "estimated_energy_delta_kwh": 0.02, "estimated_comfort_delta": -0.01, "estimated_carbon_delta": -0.03, "confidence": 0.7},
        }

    monkeypatch.setattr(combined_call_mod, "call_structured", fake_call_structured)

    proposals = await run_agents_for_zone(features)

    assert call_count == 1
    assert len(proposals) == 3
    assert {p.agent for p in proposals} == {"EnergyAgent", "ComfortAgent", "CarbonAgent"}


@pytest.mark.asyncio
async def test_base_agent_uses_zones_dedicated_key_when_configured(monkeypatch):
    """Step 13 follow-up: a zone with its own GROQ_API_KEY_BY_ZONE entry
    must have its Groq calls made with THAT key, not the shared global one
    — that's the whole point of a dedicated per-zone rate-limit bucket."""
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    monkeypatch.setitem(base_mod.GROQ_API_KEY_BY_ZONE, 1, "gsk_zone1_dedicated_key")

    seen_keys = []

    async def fake_call_structured(**kwargs):
        seen_keys.append(kwargs["api_key"])
        raise base_mod.LLMCallFailed("forced failure for this test")

    monkeypatch.setattr(base_mod, "call_structured", fake_call_structured)

    await EnergyAgent().propose(features)  # falls through to local/hold fallback, that's fine

    assert seen_keys == ["gsk_zone1_dedicated_key"]


@pytest.mark.asyncio
async def test_base_agent_falls_back_to_global_key_when_no_dedicated_key(monkeypatch):
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    monkeypatch.setitem(base_mod.GROQ_API_KEY_BY_ZONE, 1, "")  # no dedicated key for this zone

    seen_keys = []

    async def fake_call_structured(**kwargs):
        seen_keys.append(kwargs["api_key"])
        raise base_mod.LLMCallFailed("forced failure for this test")

    monkeypatch.setattr(base_mod, "call_structured", fake_call_structured)

    await EnergyAgent().propose(features)

    assert seen_keys == [base_mod.GROQ_API_KEY]  # "" in this test env, matching the global default


@pytest.mark.asyncio
async def test_base_agent_dispatches_to_ollama_when_provider_is_ollama(monkeypatch):
    """LLM_PROVIDER is a hard switch (app.config) — when set to "ollama",
    BaseAgent.propose must call call_structured_local, never call_structured
    (Groq), regardless of GROQ_API_KEY/GROQ_API_KEY_BY_ZONE state."""
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    monkeypatch.setattr(base_mod, "LLM_PROVIDER", "ollama")

    groq_calls = []
    ollama_calls = []

    async def fake_call_structured(**kwargs):
        groq_calls.append(kwargs)
        raise base_mod.LLMCallFailed("should not be called in ollama mode")

    async def fake_call_structured_local(**kwargs):
        ollama_calls.append(kwargs)
        return {
            "proposed_action": "hold",
            "magnitude": 0.0,
            "reasoning": "local model proposal",
            "estimated_energy_delta_kwh": 0.0,
            "estimated_comfort_delta": 0.0,
            "estimated_carbon_delta": 0.0,
            "confidence": 0.6,
        }

    monkeypatch.setattr(base_mod, "call_structured", fake_call_structured)
    monkeypatch.setattr(base_mod, "call_structured_local", fake_call_structured_local)

    proposal = await EnergyAgent().propose(features)

    assert groq_calls == []
    assert len(ollama_calls) == 1
    assert proposal.reasoning == "local model proposal"
    assert proposal.confidence == 0.6


@pytest.mark.asyncio
async def test_base_agent_ollama_failure_falls_back_to_hold(monkeypatch):
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    monkeypatch.setattr(base_mod, "LLM_PROVIDER", "ollama")

    async def failing_call_structured_local(**kwargs):
        raise base_mod.LLMCallFailed("local model unreachable")

    monkeypatch.setattr(base_mod, "call_structured_local", failing_call_structured_local)

    proposal = await EnergyAgent().propose(features)

    assert proposal.proposed_action == "hold"
    assert proposal.confidence == 0.0
