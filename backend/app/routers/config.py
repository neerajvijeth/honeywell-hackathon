"""Two-tier configuration system.

Tier 1 (policy_weights): freely editable, no auth. Read ONLY by
SupervisorAgent's scoring function (app/agents/supervisor.py, Step 5).

Tier 2 (safety_limits): GET always open; PUT requires role=="facility_engineer"
in the body, else 403. Read ONLY by SafetyValidator (app/safety/validator.py,
Step 4).

HARD RULE enforced by construction, not convention: this router is the ONLY
place either table is written, and neither write path touches the other
table. SupervisorAgent never imports SafetyLimits; SafetyValidator never
imports PolicyWeights. See tests/test_config_isolation.py (built in Step 4
once SafetyValidator exists) for the runtime proof.
"""
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.db import get_session
from app.models import ZONE_TYPE_TO_SLUG, SLUG_TO_ZONE_TYPE, PolicyWeights, SafetyLimits
from app.schemas_api import (
    PolicyWeightsOut,
    PolicyWeightsPatch,
    SafetyLimitOut,
    SafetyLimitPatch,
)

router = APIRouter(prefix="/api", tags=["config"])

MODE_PRESETS = {
    "Balanced": {"energy": 30, "comfort": 30, "carbon": 25, "cost": 15},
    "Comfort-First": {"energy": 15, "comfort": 55, "carbon": 15, "cost": 15},
    "Max Savings": {"energy": 55, "comfort": 15, "carbon": 15, "cost": 15},
    "Eco-First": {"energy": 20, "comfort": 20, "carbon": 50, "cost": 10},
}


def _normalize_weights(w: dict) -> dict:
    total = w["energy"] + w["comfort"] + w["carbon"] + w["cost"]
    total = total or 1
    return {
        "energy": round(w["energy"] / total * 100),
        "comfort": round(w["comfort"] / total * 100),
        "carbon": round(w["carbon"] / total * 100),
        "cost": round(w["cost"] / total * 100),
    }


def _safety_limit_out(row: SafetyLimits) -> SafetyLimitOut:
    return SafetyLimitOut(
        zone_type=row.zone_type,
        zone_type_slug=ZONE_TYPE_TO_SLUG[row.zone_type],
        temp_min_c=row.temp_min_c,
        temp_max_c=row.temp_max_c,
        humidity_min_pct=row.humidity_min_pct,
        humidity_max_pct=row.humidity_max_pct,
        co2_max_ppm=row.co2_max_ppm,
        cycling_max_per_hour=row.cycling_max_per_hour,
        active=row.active,
    )


@router.get("/policy-weights", response_model=PolicyWeightsOut)
def get_policy_weights(session: Session = Depends(get_session)):
    pw = session.get(PolicyWeights, 1)
    return PolicyWeightsOut(energy=pw.energy, comfort=pw.comfort, carbon=pw.carbon, cost=pw.cost, mode=pw.mode)


@router.put("/policy-weights", response_model=PolicyWeightsOut)
def put_policy_weights(patch: PolicyWeightsPatch, session: Session = Depends(get_session)):
    pw = session.get(PolicyWeights, 1)

    if patch.mode is not None and patch.mode in MODE_PRESETS:
        # Preset button: mirrors mockData.ts setMode — mode picks a fixed
        # weight vector, ignoring any individual weight fields in the same call.
        preset = MODE_PRESETS[patch.mode]
        pw.energy, pw.comfort, pw.carbon, pw.cost = preset["energy"], preset["comfort"], preset["carbon"], preset["cost"]
        pw.mode = patch.mode
    else:
        # Slider drag: mirrors mockData.ts setWeights — merge then
        # renormalize so the four always sum to 100.
        merged = {
            "energy": patch.energy if patch.energy is not None else pw.energy,
            "comfort": patch.comfort if patch.comfort is not None else pw.comfort,
            "carbon": patch.carbon if patch.carbon is not None else pw.carbon,
            "cost": patch.cost if patch.cost is not None else pw.cost,
        }
        normalized = _normalize_weights(merged)
        pw.energy, pw.comfort, pw.carbon, pw.cost = normalized["energy"], normalized["comfort"], normalized["carbon"], normalized["cost"]

    session.add(pw)
    session.commit()
    session.refresh(pw)
    return PolicyWeightsOut(energy=pw.energy, comfort=pw.comfort, carbon=pw.carbon, cost=pw.cost, mode=pw.mode)


@router.get("/safety-limits", response_model=list[SafetyLimitOut])
def get_safety_limits(session: Session = Depends(get_session)):
    """Returns currently ACTIVE (live-enforced) values — this is what the
    frontend's Tier-2 panel displays and what SafetyValidator actually
    checks against; there is no separate 'draft' state."""
    rows = session.exec(select(SafetyLimits)).all()
    return [_safety_limit_out(r) for r in rows]


@router.put("/safety-limits/{zone_type_slug}", response_model=SafetyLimitOut)
def put_safety_limits(zone_type_slug: str, patch: SafetyLimitPatch, session: Session = Depends(get_session)):
    if patch.role != "facility_engineer":
        raise HTTPException(status_code=403, detail="role must be 'facility_engineer' to modify safety limits")

    zone_type = SLUG_TO_ZONE_TYPE.get(zone_type_slug)
    row = session.get(SafetyLimits, zone_type) if zone_type else None
    if row is None:
        raise HTTPException(status_code=404, detail=f"unknown zone_type slug '{zone_type_slug}'")

    for field in (
        "temp_min_c", "temp_max_c", "humidity_min_pct", "humidity_max_pct",
        "co2_max_ppm", "cycling_max_per_hour", "active",
    ):
        value = getattr(patch, field)
        if value is not None:
            setattr(row, field, value)
    row.updated_by_role = patch.role
    row.updated_at = time.time() * 1000

    session.add(row)
    session.commit()
    session.refresh(row)
    return _safety_limit_out(row)
