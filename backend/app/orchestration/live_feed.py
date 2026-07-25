"""Step 11: turns every resolved decision into reasoning-feed WebSocket
lines — one per agent proposal, one for the Supervisor's pick, and (if
blocked) one for Safety Validator. Distinct from app.fault.service's own
feed pushes (sensor fault detection/recovery); both use the same "feed"
WS message type so the frontend's single ReasoningFeed panel shows both.

Timestamps use engine.sim_time_s (the same simulated clock the decision
log and near-miss ledger use), NOT wall-clock time — using time.time()
here was a real bug: it made this panel's timestamps disagree with every
other panel's, which both use the physics engine's own simulated clock
(in EnergyPlus mode, the weather file's TMY calendar date)."""
import uuid

from app.decision_log.builder import AGENT_DISPLAY_NAME


def build_live_feed_broadcaster(engine, broadcast):
    async def hook(outcome) -> None:
        lines: list[tuple[str, str, bool]] = []

        for p in outcome.all_proposals:
            lines.append((
                AGENT_DISPLAY_NAME[p.agent],
                f"zone {outcome.zone_id}: {p.proposed_action} (magnitude {p.magnitude:.1f}) — {p.reasoning}",
                False,
            ))

        if outcome.chosen_proposal is not None:
            lines.append((
                "Supervisor",
                f"zone {outcome.zone_id}: selected {outcome.chosen_proposal.agent}'s proposal — {outcome.chosen_action.description}",
                False,
            ))
        else:
            lines.append(("Supervisor", f"zone {outcome.zone_id}: {outcome.chosen_action.description}", False))

        if outcome.status == "Blocked":
            lines.append(("Safety Validator", f"zone {outcome.zone_id}: BLOCKED — {outcome.validation.reason}", True))

        for source, message, rejected in lines:
            await broadcast("feed", {
                "id": f"feed-{uuid.uuid4()}",
                "t": engine.sim_time_s * 1000,
                "source": source,
                "message": message,
                "rejected": rejected,
                "zoneId": outcome.zone_id,
            })

    return hook
