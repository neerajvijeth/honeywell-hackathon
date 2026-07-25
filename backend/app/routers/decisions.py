"""Step 8 REST surface: Decision Log table + detail view, and the running
totals the Live Savings Ticker reads."""
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.db import get_session
from app.models import DecisionLogEntry, RunningTotals
from app.schemas_api import (
    AgentProposalOut,
    CandidateScoreOut,
    DecisionDetailOut,
    DecisionSummaryOut,
    RunningTotalsOut,
    TrajectoryPointOut,
    ZoneFeaturesOut,
)

router = APIRouter(prefix="/api", tags=["decisions"])


def _summary_out(row: DecisionLogEntry) -> DecisionSummaryOut:
    return DecisionSummaryOut(
        id=row.id,
        t=row.t,
        zone_id=row.zone_id,
        zone_name=row.zone_name,
        decision=row.decision,
        status=row.status,
        net_impact_kwh=row.net_impact_kwh,
        reasoning=row.reasoning,
        agents=json.loads(row.agents_json),
        safety_check=row.safety_check,
        blocked_rule=row.blocked_rule,
        fallback=row.fallback,
        missed_savings_kwh=row.missed_savings_kwh,
    )


@router.get("/decisions", response_model=list[DecisionSummaryOut])
def list_decisions(limit: int = 50, session: Session = Depends(get_session)):
    rows = session.exec(
        select(DecisionLogEntry).order_by(DecisionLogEntry.t.desc()).limit(limit)
    ).all()
    return [_summary_out(r) for r in rows]


@router.get("/decisions/{decision_id}", response_model=DecisionDetailOut)
def get_decision_detail(decision_id: str, session: Session = Depends(get_session)):
    row = session.get(DecisionLogEntry, decision_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"unknown decision id '{decision_id}'")

    summary = _summary_out(row)
    feature_snapshot = json.loads(row.feature_snapshot_json)
    zone_features = ZoneFeaturesOut(**feature_snapshot) if feature_snapshot else None
    return DecisionDetailOut(
        **summary.model_dump(),
        baseline=[TrajectoryPointOut(**p) for p in json.loads(row.baseline_json)],
        actual=[TrajectoryPointOut(**p) for p in json.loads(row.actual_json)],
        agent_proposals=[AgentProposalOut(**p) for p in json.loads(row.proposals_json)],
        route=row.route,
        route_reason=row.route_reason,
        significance=row.significance,
        deterministic_proposals=[
            AgentProposalOut(**p) for p in json.loads(row.deterministic_proposals_json)
        ],
        zone_features=zone_features,
        candidate_scores=[CandidateScoreOut(**c) for c in json.loads(row.candidates_json)],
    )


@router.get("/metrics/running-totals", response_model=RunningTotalsOut)
def get_running_totals(session: Session = Depends(get_session)):
    totals = session.get(RunningTotals, 1)
    avg_response_ms = (
        totals.sum_response_ms / totals.decisions_total if totals.decisions_total else 0.0
    )
    return RunningTotalsOut(
        kwh_saved_today=totals.kwh_saved_total,
        cost_saved=totals.cost_saved_total_inr,
        co2_avoided=totals.co2_avoided_kg_total,
        autonomous_decisions=totals.autonomous_decisions_count,
        human_overrides=totals.human_overrides_count,
        avg_response_ms=avg_response_ms,
    )
