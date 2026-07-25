"""Step 9 REST surface: 'Simulate Sensor Fault' button + near-miss ledger
history (the ledger's live updates arrive over /ws/live; this GET is just
so a freshly-loaded dashboard isn't empty until the next event)."""
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.building.engine import get_engine
from app.building.zone_defs import ZONES_BY_ID
from app.db import get_session
from app.fault.service import get_fault_service
from app.models import NearMissEntry
from app.schemas_api import FaultInjectRequest, NearMissOut

router = APIRouter(prefix="/api", tags=["fault"])


@router.post("/fault/inject")
async def inject_fault(req: FaultInjectRequest):
    if req.zone_id not in ZONES_BY_ID:
        raise HTTPException(status_code=404, detail=f"unknown zone_id {req.zone_id}")
    if req.pattern not in ("stuck", "missing"):
        raise HTTPException(status_code=422, detail="pattern must be 'stuck' or 'missing'")

    engine = get_engine()
    service = get_fault_service()
    await service.inject(req.zone_id, engine, pattern=req.pattern)
    return {"status": "ok", "zoneId": req.zone_id, "pattern": req.pattern}


@router.get("/near-misses", response_model=list[NearMissOut])
def list_near_misses(limit: int = 20, session: Session = Depends(get_session)):
    rows = session.exec(
        select(NearMissEntry).order_by(NearMissEntry.t.desc()).limit(limit)
    ).all()
    return [
        NearMissOut(id=r.id, t=r.t, zone_id=r.zone_id, proposal=r.proposal, reason=r.reason)
        for r in rows
    ]
