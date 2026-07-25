"""Regression test for the scheduler poll/gate split (2026-07-25):
LiveRunner.run() used to sleep ZONE_TICK_SECONDS as one unit between
iterations, so tick_decisions could never fire faster than 900s regardless
of DECISION_TICK_SECONDS. The fix polls frequently (SCHEDULER_POLL_SECONDS)
but gates each concern independently against its own last-run timestamp.
This test pins the one thing that must never regress: shrinking the poll
interval must NOT make tick_physics fire more often than ZONE_TICK_SECONDS
— that would silently make simulated time run faster than real time again."""
import asyncio

import pytest
from app.orchestration import live_runner as live_runner_mod
from app.orchestration.live_runner import LiveRunner


class _FakeEngine:
    def list_zones(self):
        return []


class _FakeLoop:
    def __init__(self):
        self.physics_calls = 0
        self.decision_calls = 0
        self.engine = _FakeEngine()

    def tick_physics(self):
        self.physics_calls += 1

    async def tick_decisions(self):
        self.decision_calls += 1
        return []

    async def tick_forecast(self):
        return None


@pytest.mark.asyncio
async def test_live_runner_physics_cadence_decoupled_from_fast_poll(monkeypatch):
    monkeypatch.setattr(live_runner_mod, "SCHEDULER_POLL_SECONDS", 0.02)
    monkeypatch.setattr(live_runner_mod, "ZONE_TICK_SECONDS", 0.08)
    monkeypatch.setattr(live_runner_mod, "DECISION_TICK_SECONDS", 10_000.0)  # never due in this short run
    monkeypatch.setattr(live_runner_mod, "TIER3_FORECAST_POLL_SECONDS", 10_000.0)
    monkeypatch.setattr(live_runner_mod, "get_ai_modes", lambda session_factory: {})

    fake_loop = _FakeLoop()

    async def fake_broadcast(msg_type, payload):
        pass

    async def fake_metrics_provider():
        return {}

    runner = LiveRunner(fake_loop, fake_broadcast, fake_metrics_provider)
    task = asyncio.create_task(runner.run())
    await asyncio.sleep(0.25)  # ~12 poll intervals, ~3 physics-tick intervals
    runner.stop()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # Over ~0.25s real time at a 0.08s physics cadence, physics should fire
    # roughly 3 times (0.25/0.08) -- NOT ~12 times (0.25/0.02), which is what
    # the bug this fix targets would have produced (physics firing on every
    # poll instead of on its own cadence).
    assert 1 <= fake_loop.physics_calls <= 5


@pytest.mark.asyncio
async def test_live_runner_decisions_can_run_faster_than_the_legacy_900s_lockstep(monkeypatch):
    """The whole point of the redesign: a shorter DECISION_TICK_SECONDS must
    actually take effect, which requires the poll interval to be shorter
    than it -- this was structurally impossible before the fix, since the
    old code slept ZONE_TICK_SECONDS (900s) as its only interval."""
    monkeypatch.setattr(live_runner_mod, "SCHEDULER_POLL_SECONDS", 0.02)
    monkeypatch.setattr(live_runner_mod, "ZONE_TICK_SECONDS", 10_000.0)  # physics not under test here
    monkeypatch.setattr(live_runner_mod, "DECISION_TICK_SECONDS", 0.05)
    monkeypatch.setattr(live_runner_mod, "TIER3_FORECAST_POLL_SECONDS", 10_000.0)
    monkeypatch.setattr(live_runner_mod, "get_ai_modes", lambda session_factory: {})

    fake_loop = _FakeLoop()

    async def fake_broadcast(msg_type, payload):
        pass

    async def fake_metrics_provider():
        return {}

    runner = LiveRunner(fake_loop, fake_broadcast, fake_metrics_provider)
    task = asyncio.create_task(runner.run())
    await asyncio.sleep(0.25)
    runner.stop()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # ~0.25s / 0.05s cadence -> roughly 5 decision ticks; more than 1 proves
    # the faster cadence is genuinely honored, not silently capped at 900s.
    assert fake_loop.decision_calls >= 2
