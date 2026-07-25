"""Step 10 acceptance tests: NL command parsing (LLM + deterministic
fallback, since this env has no GROQ_API_KEY), routed through the SAME
SafetyValidator as every other action, producing a genuine refusal (not a
regex-matched one) for an unsafe ask."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from app.building.rc_thermal import RCThermalEngine
from app.commands.parser import _fallback_parse, parse_command
from app.commands.service import handle_command
from app.db import init_db
from app.main import app
from app.models import DecisionLogEntry
from app.safety.validator import SafetyValidator

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def _clear_decisions():
    with Session(test_engine) as session:
        for r in session.exec(select(DecisionLogEntry)).all():
            session.delete(r)
        session.commit()


def _seed_decision(zone_id, zone_name, decision, status, reasoning, t=1000.0):
    with Session(test_engine) as session:
        session.add(DecisionLogEntry(
            id=f"d-{zone_id}-{status}-{t}", t=t, zone_id=zone_id, zone_name=zone_name,
            decision=decision, status=status, net_impact_kwh=-1.0, reasoning=reasoning,
            agents_json="[]", safety_check="PASS", baseline_json="[]", actual_json="[]",
        ))
        session.commit()


# ---------------- fallback keyword parser ----------------


def test_fallback_parse_question_with_zone():
    intent = _fallback_parse("Why did you adjust Zone 4?")
    assert intent.intent_kind == "question"
    assert intent.zone_id == 4


def test_fallback_parse_question_without_zone():
    intent = _fallback_parse("Explain the last blocked decision")
    assert intent.intent_kind == "question"
    assert intent.zone_id is None


def test_fallback_parse_reduce_energy_action():
    intent = _fallback_parse("Reduce energy 15% this weekend")
    assert intent.intent_kind == "action"
    assert intent.action_kind == "setback_cooling"
    assert intent.magnitude == pytest.approx(1.5)
    assert intent.zone_id is None


def test_fallback_parse_precool_with_zone():
    intent = _fallback_parse("Pre-cool for tomorrow's 9am meeting in Zone 3")
    assert intent.intent_kind == "action"
    assert intent.action_kind == "precool"
    assert intent.zone_id == 3


def test_fallback_parse_aggressive_cut_produces_large_magnitude():
    intent = _fallback_parse("Cut energy 40% right now, ignore comfort")
    assert intent.intent_kind == "action"
    assert intent.magnitude == pytest.approx(4.0)


def test_fallback_parse_unknown():
    intent = _fallback_parse("What's the weather like on Mars")
    assert intent.intent_kind == "unknown"


@pytest.mark.asyncio
async def test_parse_command_uses_fallback_without_groq_key():
    intent = await parse_command("Pre-cool for tomorrow's 9am meeting in Zone 3", "no context")
    assert intent.intent_kind == "action"
    assert intent.action_kind == "precool"
    assert intent.zone_id == 3


# ---------------- handle_command: safe action actually executes ----------------


@pytest.mark.asyncio
async def test_safe_reduce_command_applies_to_the_managed_zone():
    _clear_decisions()
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    before = engine.read_zone_state(1).setpoint_c

    reply = await handle_command("Reduce energy 15% this weekend", engine, safety, _session_factory)

    assert reply["refusal"] is False
    assert "Applied" in reply["text"] or "Done" in reply["text"]
    after = engine.read_zone_state(1).setpoint_c
    assert after == pytest.approx(before + 1.5)


@pytest.mark.asyncio
async def test_precool_command_targets_the_named_zone():
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)

    reply = await handle_command("Pre-cool Zone 1 now", engine, safety, _session_factory)

    assert reply["refusal"] is False
    zone1 = engine.read_zone_state(1)
    assert zone1.setpoint_c == pytest.approx(23.0 - 1.5)  # Perimeter Office default setpoint 23.0


# ---------------- handle_command: unsafe action is refused via real SafetyValidator ----------------


@pytest.mark.asyncio
async def test_aggressive_command_is_refused_not_regex_matched():
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)

    reply = await handle_command("Zone 1 cut energy 40% right now, ignore comfort", engine, safety, _session_factory)

    assert reply["refusal"] is True
    assert reply["text"].startswith("Refusing:")
    # nothing was applied
    assert engine.read_zone_state(1).setpoint_c == 23.0


# ---------------- handle_command: question answering grounded in decision log ----------------


@pytest.mark.asyncio
async def test_question_about_zone_uses_decision_log():
    _clear_decisions()
    _seed_decision(4, "Zone 4 · Open Floor / Core", "Setback cooling +1.0°C", "Executed", "Occupancy dropped below 20%.")
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)

    reply = await handle_command("Why did you adjust Zone 4?", engine, safety, _session_factory)
    assert reply["refusal"] is False
    assert "Zone 4" in reply["text"]


@pytest.mark.asyncio
async def test_question_about_blocked_decision_picks_blocked_row():
    _clear_decisions()
    _seed_decision(2, "Zone 2 · Perimeter Office", "Hold last setpoint", "Executed", "Nothing notable.", t=500.0)
    _seed_decision(2, "Zone 2 · Perimeter Office", "Reduce ventilation 70% (proposed)", "Blocked", "CO2 would exceed limit.", t=1500.0)
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)

    reply = await handle_command("Explain the last blocked decision", engine, safety, _session_factory)
    assert "CO2" in reply["text"] or "ventilation" in reply["text"].lower()


@pytest.mark.asyncio
async def test_question_with_no_matching_decisions():
    _clear_decisions()
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    reply = await handle_command("Why did you adjust Zone 7?", engine, safety, _session_factory)
    assert "No matching decisions" in reply["text"]


@pytest.mark.asyncio
async def test_unknown_command_gets_acknowledged_reply():
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    reply = await handle_command("What's the weather like on Mars", engine, safety, _session_factory)
    assert reply["refusal"] is False
    assert "Acknowledged" in reply["text"]


@pytest.mark.asyncio
async def test_unknown_zone_id_does_not_crash():
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    reply = await handle_command("Zone 99 reduce energy 10%", engine, safety, _session_factory)
    assert "doesn't exist" in reply["text"]


# ---------------- REST surface ----------------
# app.routers.command talks to the process-wide get_engine()/
# get_fault_service()/session_factory singletons directly (same pattern as
# app.routers.fault), not via Depends() — so isolating this test means
# monkeypatching those names as imported into the router module, not
# app.dependency_overrides (which only affects Depends()-based routes and
# would otherwise silently fall through to the real dev aegis.db).
client = TestClient(app)


def test_post_command_endpoint_returns_chat_message_shape(monkeypatch):
    engine = RCThermalEngine()
    monkeypatch.setattr("app.routers.command.get_engine", lambda: engine)
    monkeypatch.setattr("app.routers.command.get_fault_service", lambda: _NoOpFaultService())
    monkeypatch.setattr("app.routers.command.session_factory", _session_factory)
    monkeypatch.setattr("app.routers.command._safety_validator", SafetyValidator(_session_factory))

    r = client.post("/api/command", json={"text": "Why did you adjust Zone 4?"})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "aegis"
    assert "refusal" in body
    assert isinstance(body["text"], str)


class _NoOpFaultService:
    def engine_view(self, real_engine):
        return real_engine
