"""Every SafetyValidator rejection anywhere in the system — the winning
candidate's own check, OR a losing candidate's — becomes a near-miss
ledger entry + WebSocket push. Reuses the on_decision hook (same shape as
Step 7/8's memory recorder / decision logger) so this attaches to
ControlLoop without changing it, and never touches SafetyValidator itself
(unmodified since Step 4)."""
import uuid
from dataclasses import dataclass

from app.domain import ProposedAction, ValidationResult
from app.models import NearMissEntry


@dataclass
class _Rejection:
    action: ProposedAction
    validation: ValidationResult


def _all_rejections(outcome) -> list[_Rejection]:
    rejections = [
        _Rejection(action=c.action, validation=c.validation)
        for c in outcome.candidates
        if not c.validation.approved
    ]
    if not outcome.validation.approved:
        rejections.append(_Rejection(action=outcome.chosen_action, validation=outcome.validation))
    return rejections


def build_near_miss_logger(engine, session_factory, broadcast=None):
    async def logger_fn(outcome) -> None:
        for rejection in _all_rejections(outcome):
            # Build the payload from the values we're about to persist,
            # not by reading them back off the ORM object after commit —
            # a session commit expires instance attributes by default, and
            # reading them back after the `with` block closes the session
            # raises DetachedInstanceError.
            fields = dict(
                id=str(uuid.uuid4()),
                t=engine.sim_time_s * 1000,
                zone_id=outcome.zone_id,
                proposal=rejection.action.description,
                reason=rejection.validation.reason,
                rule_triggered=rejection.validation.rule_triggered,
            )
            with session_factory() as session:
                session.add(NearMissEntry(**fields))
                session.commit()

            if broadcast:
                await broadcast("near_miss", {
                    "id": fields["id"],
                    "t": fields["t"],
                    "zoneId": fields["zone_id"],
                    "proposal": fields["proposal"],
                    "reason": fields["reason"],
                })

    return logger_fn
