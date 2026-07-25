"""Step 5 end-to-end test of the LangGraph decision flow: FeatureEngineering
-> parallel agents -> SupervisorAgent -> explanation. Runs against the real
RCThermalEngine and an isolated in-memory config DB; no GROQ_API_KEY in this
env, so this also proves the whole graph degrades to RuleBasedController
cleanly rather than raising."""
import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.agents.graph import build_decision_graph
from app.agents.supervisor import SupervisorAgent
from app.building.rc_thermal import RCThermalEngine
from app.db import init_db
from app.safety.validator import SafetyValidator

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


@pytest.mark.asyncio
async def test_full_graph_runs_end_to_end_for_every_zone():
    engine = RCThermalEngine()
    supervisor = SupervisorAgent(SafetyValidator(_session_factory), _session_factory)
    graph = build_decision_graph(engine, supervisor)

    for zone in engine.list_zones():
        result = await graph.ainvoke({"zone_id": zone.id})
        assert result["features"].zone_id == zone.id
        assert len(result["proposals"]) == 3
        decision = result["decision"]
        assert decision.zone_id == zone.id
        assert decision.status in ("Executed", "Blocked")
        assert isinstance(result["explanation"], str)
        assert len(result["explanation"]) > 0


@pytest.mark.asyncio
async def test_graph_decision_is_safe_even_without_llm():
    """With no GROQ key, every agent proposes 'hold', so every decision
    should just be an approved, harmless hold — never blocked, never a
    boundary-violating setpoint."""
    engine = RCThermalEngine()
    supervisor = SupervisorAgent(SafetyValidator(_session_factory), _session_factory)
    graph = build_decision_graph(engine, supervisor)

    result = await graph.ainvoke({"zone_id": 1})  # Perimeter Office, the one managed zone
    decision = result["decision"]
    assert decision.status == "Executed"
    assert decision.chosen_action.setpoint_delta_c in (0.0, None)
