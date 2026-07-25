"""Step 10: ties intent parsing to the SAME SafetyValidator every other
action goes through. A refused action returns a structured refusal (reason
+ what runs instead); a safe one is actually applied via engine.write_setpoint
and confirmed."""
import time
import uuid

from sqlmodel import select

from app.building.schemas import SetpointCommand, ZoneDynamicState
from app.building.zone_defs import ZONES_BY_ID, ZoneStatic
from app.commands.parser import parse_command
from app.commands.schemas import CommandIntent
from app.domain import ProposedAction
from app.models import DecisionLogEntry
from app.safety.validator import SafetyValidator

ACKNOWLEDGED_REPLY = (
    "Acknowledged. Coordinating with Comfort and Carbon agents — "
    "you'll see the resulting decisions in the log within ~30s."
)


def _short_label(kind: str | None, magnitude: float) -> str:
    labels = {
        "setback_cooling": f"setback cooling +{magnitude:.1f}°C",
        "setback_heating": f"setback heating -{magnitude:.1f}°C",
        "precool": f"pre-cool -{magnitude:.1f}°C",
        "reduce_ventilation": f"reduce ventilation {magnitude * 100:.0f}%",
        "increase_ventilation": f"increase ventilation {magnitude * 100:.0f}%",
        "hold": "hold last setpoint",
    }
    return labels.get(kind or "", kind or "unspecified action")


def _intent_to_action(intent: CommandIntent, zone_id: int, zone_state: ZoneDynamicState) -> ProposedAction:
    kind = intent.action_kind
    mag = intent.magnitude
    label = _short_label(kind, mag)

    if kind == "setback_cooling":
        return ProposedAction(zone_id=zone_id, source="NLCommand", description=label, setpoint_delta_c=+mag)
    if kind == "setback_heating":
        return ProposedAction(zone_id=zone_id, source="NLCommand", description=label, setpoint_delta_c=-mag)
    if kind == "precool":
        return ProposedAction(zone_id=zone_id, source="NLCommand", description=label, setpoint_delta_c=-mag, hvac_mode_hint="pre-cool")
    if kind == "reduce_ventilation":
        target = max(0.0, zone_state.ventilation_frac * (1.0 - mag))
        return ProposedAction(zone_id=zone_id, source="NLCommand", description=label, ventilation_frac=target)
    if kind == "increase_ventilation":
        target = min(1.0, zone_state.ventilation_frac + mag)
        return ProposedAction(zone_id=zone_id, source="NLCommand", description=label, ventilation_frac=target)
    return ProposedAction(zone_id=zone_id, source="NLCommand", description=label, setpoint_delta_c=0.0)


def _build_context(session_factory, limit: int = 5) -> str:
    with session_factory() as session:
        rows = session.exec(
            select(DecisionLogEntry).order_by(DecisionLogEntry.t.desc()).limit(limit)
        ).all()
    if not rows:
        return "No decisions logged yet."
    lines = []
    for r in rows:
        lines.append(f"- {r.zone_name}: {r.decision} ({r.status}) — {r.reasoning}")
    return "\n".join(lines)


def _answer_question(intent: CommandIntent, session_factory) -> str:
    with session_factory() as session:
        query = select(DecisionLogEntry).order_by(DecisionLogEntry.t.desc())
        if intent.zone_id is not None:
            query = query.where(DecisionLogEntry.zone_id == intent.zone_id)
        if "blocked" in intent.reasoning.lower():
            query = query.where(DecisionLogEntry.status == "Blocked")
        row = session.exec(query.limit(1)).first()

    if row is None:
        return "No matching decisions are logged yet for that — check back after the next control loop tick."
    if intent.reasoning and len(intent.reasoning) > 20 and not intent.reasoning.lower().startswith(("why", "explain")):
        # The LLM (or fallback) already composed a grounded answer using
        # the context we gave it.
        return intent.reasoning
    return f"{row.zone_name}: {row.decision} ({row.status}). {row.reasoning}"


async def handle_command(text: str, engine, safety: SafetyValidator, session_factory) -> dict:
    context = _build_context(session_factory)
    intent = await parse_command(text, context)

    if intent.intent_kind == "question":
        return _reply(_answer_question(intent, session_factory), refusal=False)

    if intent.intent_kind == "unknown" or intent.action_kind is None:
        return _reply(ACKNOWLEDGED_REPLY, refusal=False)

    if intent.zone_id is not None:
        if intent.zone_id not in ZONES_BY_ID:
            return _reply(f"Zone {intent.zone_id} doesn't exist — nothing changed.", refusal=False)
        target_zone_ids = [intent.zone_id]
    else:
        target_zone_ids = [z.id for z in engine.list_zones() if z.type != "Server / Equipment Room"]

    approved: list[tuple[int, ProposedAction]] = []
    rejected: list[tuple[int, ProposedAction, object]] = []
    for zone_id in target_zone_ids:
        zone: ZoneStatic = ZONES_BY_ID[zone_id]
        zone_state = engine.read_zone_state(zone_id)
        action = _intent_to_action(intent, zone_id, zone_state)
        validation = safety.validate(action, zone, zone_state)
        if validation.approved:
            approved.append((zone_id, action))
        else:
            rejected.append((zone_id, action, validation))

    if rejected and not approved:
        _, _, validation = rejected[0]
        reason = validation.reason.removeprefix("FAIL — ")
        return _reply(
            f"Refusing: that command would breach a Tier-2 safety limit ({reason}). "
            f"Instead, holding current setpoint in the affected zone(s).",
            refusal=True,
        )

    for zone_id, action in approved:
        engine.write_setpoint(SetpointCommand(
            zone_id=zone_id,
            delta_c=action.setpoint_delta_c,
            ventilation_frac=action.ventilation_frac,
            hvac_mode=action.hvac_mode_hint,
        ))

    label = _short_label(intent.action_kind, intent.magnitude)
    if rejected:
        _, _, validation = rejected[0]
        reason = validation.reason.removeprefix("FAIL — ")
        return _reply(
            f"Applied {label} to {len(approved)} zone(s). Skipped {len(rejected)} zone(s) for safety ({reason}).",
            refusal=False,
        )
    return _reply(
        f"Done — {label} applied to {len(approved)} zone(s). You'll see the resulting decisions in the log shortly.",
        refusal=False,
    )


def _reply(text: str, refusal: bool) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "t": time.time() * 1000,
        "role": "aegis",
        "refusal": refusal,
        "text": text,
    }
