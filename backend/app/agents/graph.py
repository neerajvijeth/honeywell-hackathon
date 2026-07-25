"""LangGraph wiring for the Step 5 multi-agent decision flow:

    FeatureEngineering -> [EnergyAgent | ComfortAgent | CarbonAgent] -> SupervisorAgent -> explain

The middle stage still runs the three agents concurrently via
asyncio.gather (app/agents/orchestrator.py) inside a single graph node —
that's the spec's explicit instruction ("Run all 3 in parallel via
asyncio.gather"); LangGraph provides the overall state machine these nodes
sit in, not the fan-out mechanism itself.
"""
from typing import TypedDict

from langgraph.graph import END, StateGraph

from app.agents.features import ZoneFeatures, compute_zone_features
from app.agents.orchestrator import run_agents_for_zone
from app.agents.schemas import AgentProposal
from app.agents.supervisor import SupervisorAgent, SupervisorDecision, phrase_explanation
from app.building.rc_thermal import RCThermalEngine
from app.building.zone_defs import ZONES_BY_ID


class DecisionState(TypedDict, total=False):
    zone_id: int
    memory_hint: str
    learned_comfort_offset: float
    features: ZoneFeatures
    proposals: list[AgentProposal]
    decision: SupervisorDecision
    explanation: str


def build_decision_graph(engine: RCThermalEngine, supervisor: SupervisorAgent):
    """Compiled once per (engine, supervisor) pair — cheap to invoke
    repeatedly with a fresh {"zone_id": ...} state per zone/tick."""

    async def feature_engineering_node(state: DecisionState) -> dict:
        features = compute_zone_features(
            engine,
            state["zone_id"],
            memory_hint=state.get("memory_hint", ""),
            learned_comfort_offset=state.get("learned_comfort_offset", 0.0),
        )
        return {"features": features}

    async def agents_node(state: DecisionState) -> dict:
        proposals = await run_agents_for_zone(state["features"])
        return {"proposals": proposals}

    async def supervisor_node(state: DecisionState) -> dict:
        zone = ZONES_BY_ID[state["zone_id"]]
        zone_state = engine.read_zone_state(state["zone_id"])
        decision = supervisor.decide(zone, zone_state, state["proposals"], engine.sim_time_s)
        return {"decision": decision}

    async def explain_node(state: DecisionState) -> dict:
        zone = ZONES_BY_ID[state["zone_id"]]
        text = await phrase_explanation(state["decision"], zone)
        return {"explanation": text}

    graph = StateGraph(DecisionState)
    graph.add_node("feature_engineering", feature_engineering_node)
    graph.add_node("agents", agents_node)
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("explain", explain_node)

    graph.set_entry_point("feature_engineering")
    graph.add_edge("feature_engineering", "agents")
    graph.add_edge("agents", "supervisor")
    graph.add_edge("supervisor", "explain")
    graph.add_edge("explain", END)

    return graph.compile()
