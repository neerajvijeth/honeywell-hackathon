"""Broadcast hub for live dashboard updates.

Wire envelope: {"type": <str>, "payload": <json>}. Types used across the
system: "zones", "feed", "metrics", "near_miss", "alert", "decision".
"""
import asyncio
import json
import logging

from fastapi import WebSocket

logger = logging.getLogger("aegis.ws")


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._connections.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(ws)

    async def broadcast(self, msg_type: str, payload) -> None:
        data = json.dumps({"type": msg_type, "payload": payload}, default=str)
        dead: list[WebSocket] = []
        async with self._lock:
            targets = list(self._connections)
        for ws in targets:
            try:
                await ws.send_text(data)
            except Exception:
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._connections.discard(ws)

    @property
    def count(self) -> int:
        return len(self._connections)


manager = ConnectionManager()
