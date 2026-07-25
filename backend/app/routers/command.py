"""Step 10 REST surface: the frontend's command bar."""
from fastapi import APIRouter

from app.building.engine import get_engine
from app.commands.service import handle_command
from app.db import session_factory
from app.fault.service import get_fault_service
from app.schemas_api import ChatMessageOut, CommandRequest
from app.safety.validator import SafetyValidator

router = APIRouter(prefix="/api", tags=["command"])

_safety_validator = SafetyValidator(session_factory)


@router.post("/command", response_model=ChatMessageOut)
async def post_command(req: CommandRequest):
    engine = get_fault_service().engine_view(get_engine())
    reply = await handle_command(req.text, engine, _safety_validator, session_factory)
    return ChatMessageOut(**reply)
