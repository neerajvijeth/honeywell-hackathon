import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from app.agents.supervisor import SupervisorAgent
from app.building.engine import get_engine, physics_status
from app.config import AI_ENABLED_ZONE_IDS, CORS_ORIGINS, GROQ_API_KEY, LLM_PROVIDER
from app.db import init_db, session_factory
from app.decision_log.builder import build_decision_logger
from app.fault.near_miss import build_near_miss_logger
from app.fault.service import get_fault_service
from app.memory.providers import (
    build_memory_recorder,
    make_learned_offset_provider,
    make_memory_hint_provider,
)
from app.orchestration.ai_mode import make_ai_mode_provider
from app.orchestration.alert_state import set_current_alert
from app.orchestration.compose import compose_hooks
from app.orchestration.live_feed import build_live_feed_broadcaster
from app.orchestration.live_runner import LiveRunner
from app.orchestration.loop import ControlLoop
from app.routers import benchmark as benchmark_router
from app.routers import command as command_router
from app.routers import config as config_router
from app.routers import decisions as decisions_router
from app.routers import fault as fault_router
from app.routers import metrics as metrics_router
from app.routers import zones as zones_router
from app.routers.metrics import compute_metrics_summary
from app.safety.validator import SafetyValidator
from app.ws import manager

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("aegis")

_live_runner: LiveRunner | None = None


def _build_live_runner() -> LiveRunner:
    engine = get_engine()
    fault_service = get_fault_service()
    sensing_engine = fault_service.engine_view(engine)

    safety = SafetyValidator(session_factory)
    supervisor = SupervisorAgent(safety, session_factory)

    on_decision = compose_hooks(
        build_memory_recorder(sensing_engine, session_factory),
        build_decision_logger(sensing_engine, session_factory, broadcast=manager.broadcast),
        build_near_miss_logger(sensing_engine, session_factory, broadcast=manager.broadcast),
        build_live_feed_broadcaster(sensing_engine, manager.broadcast),
    )

    async def on_alert(alert):
        set_current_alert(alert)
        await manager.broadcast("alert", {"id": alert.id, "text": alert.text})

    control_loop = ControlLoop(
        sensing_engine,
        safety,
        supervisor,
        on_decision=on_decision,
        on_alert=on_alert,
        memory_hint_provider=make_memory_hint_provider(sensing_engine, session_factory),
        learned_offset_provider=make_learned_offset_provider(session_factory),
        # No key_by_zone gate: that existed to force zones without their own
        # Groq key to rule-based-only, back when a shared key meant real
        # cross-zone rate-limit contention. LLM_PROVIDER is now a hard switch
        # (app/agents/base.py), not a Groq-then-local fallback chain, so
        # there's no shared Groq quota left to protect via this gate. Under
        # ollama mode, AI_ENABLED_ZONE_IDS gates instead — bounding how many
        # zones' worth of concurrent load hit one local Ollama instance.
        ai_mode_provider=(
            make_ai_mode_provider(session_factory, allowed_zone_ids=AI_ENABLED_ZONE_IDS)
            if LLM_PROVIDER == "ollama"
            else make_ai_mode_provider(session_factory)
        ),
        fault_service=fault_service,
        session_factory=session_factory,
    )

    async def metrics_provider():
        with session_factory() as session:
            return compute_metrics_summary(session).model_dump(by_alias=True)

    return LiveRunner(control_loop, manager.broadcast, metrics_provider)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _live_runner
    init_db()
    get_engine()
    _live_runner = _build_live_runner()
    _live_runner.start()
    logger.info(
        "AEGIS backend up. llm_provider=%s groq_key_present=%s physics=%s",
        LLM_PROVIDER,
        bool(GROQ_API_KEY),
        physics_status(),
    )
    yield
    _live_runner.stop()


app = FastAPI(title="AEGIS Backend", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(config_router.router)
app.include_router(decisions_router.router)
app.include_router(fault_router.router)
app.include_router(command_router.router)
app.include_router(metrics_router.router)
app.include_router(zones_router.router)
app.include_router(benchmark_router.router)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "llm_provider": LLM_PROVIDER,
        "groq_key_present": bool(GROQ_API_KEY),
        "ws_clients": manager.count,
    }


@app.get("/api/system/status")
def system_status():
    return {
        "physics": physics_status(),
        "wsClients": manager.count,
        "llmProvider": LLM_PROVIDER,
        "groqKeyPresent": bool(GROQ_API_KEY),
    }


@app.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    await manager.connect(ws)
    try:
        while True:
            # Client -> server messages aren't required by the spec; drain
            # and discard to keep the socket alive / detect disconnects.
            await ws.receive_text()
    except WebSocketDisconnect:
        await manager.disconnect(ws)
