"""Small utility: ControlLoop takes exactly one on_decision/on_alert hook,
but Step 11 needs several independent hooks (memory recorder, decision
logger, near-miss logger, live reasoning-feed broadcaster) to all run for
every resolved decision. Composing them here keeps each hook's own module
single-purpose and untouched."""
import asyncio
from typing import Awaitable, Callable


def compose_hooks(*hooks: Callable[..., Awaitable[None] | None]):
    async def composed(*args, **kwargs) -> None:
        for hook in hooks:
            result = hook(*args, **kwargs)
            if asyncio.iscoroutine(result):
                await result
    return composed
