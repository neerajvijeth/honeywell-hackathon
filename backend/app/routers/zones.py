"""Step 11: initial-load GET for the Zone Grid — live updates arrive over
/ws/live ("zones" messages), but the dashboard needs something to render
for the few seconds before the first WebSocket message arrives."""
import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlmodel import select

from app.building.engine import get_engine
from app.db import session_factory
from app.fault.service import get_fault_service
from app.models import DecisionLogEntry
from app.orchestration.ai_mode import get_ai_modes, set_ai_mode
from app.orchestration.counterfactual import total_energy_kwh
from app.orchestration.zone_payload import zone_payload

router = APIRouter(prefix="/api", tags=["zones"])


@router.get("/zones")
def get_zones():
    engine = get_fault_service().engine_view(get_engine())
    ai_modes = get_ai_modes(session_factory)
    return [zone_payload(engine, z, ai_modes.get(z.id, True)) for z in engine.list_zones()]


class AIModePatch(BaseModel):
    aiEnabled: bool


@router.put("/zones/{zone_id}/ai-mode")
def put_zone_ai_mode(zone_id: int, patch: AIModePatch):
    engine = get_engine()
    if zone_id not in {z.id for z in engine.list_zones()}:
        raise HTTPException(status_code=404, detail=f"Unknown zone {zone_id}")
    enabled = set_ai_mode(session_factory, zone_id, patch.aiEnabled)
    return {"zoneId": zone_id, "aiEnabled": enabled}


@router.get("/zones/{zone_id}/savings")
def get_zone_savings(zone_id: int):
    """Cumulative savings for this one zone, derived from its own decision
    log rows — the same net_impact_kwh convention (negative = saved vs.
    holding) RunningTotals uses for the whole-building ticker, just scoped
    to a single zone so a room can be compared against itself."""
    engine = get_engine()
    if zone_id not in {z.id for z in engine.list_zones()}:
        raise HTTPException(status_code=404, detail=f"Unknown zone {zone_id}")

    with session_factory() as session:
        rows = session.exec(
            select(DecisionLogEntry).where(DecisionLogEntry.zone_id == zone_id)
        ).all()

    ai_decisions = 0
    rule_based_decisions = 0
    total_saved_kwh = 0.0
    total_baseline_kwh = 0.0
    total_actual_kwh = 0.0

    for r in rows:
        agents = json.loads(r.agents_json)
        if agents == ["Safety Validator"]:
            rule_based_decisions += 1
        else:
            ai_decisions += 1
        total_saved_kwh += max(0.0, -r.net_impact_kwh)
        total_baseline_kwh += total_energy_kwh(json.loads(r.baseline_json))
        total_actual_kwh += total_energy_kwh(json.loads(r.actual_json))

    pct_saved = (
        (total_baseline_kwh - total_actual_kwh) / total_baseline_kwh * 100.0
        if total_baseline_kwh > 0
        else 0.0
    )

    return {
        "zoneId": zone_id,
        "totalDecisions": len(rows),
        "aiDecisions": ai_decisions,
        "ruleBasedDecisions": rule_based_decisions,
        "totalKwhSaved": total_saved_kwh,
        "energySavedPct": pct_saved,
    }
