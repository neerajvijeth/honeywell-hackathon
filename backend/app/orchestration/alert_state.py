"""Tracks the single most-recent Tier-3 predictive alert, for the
frontend's AlertBanner: GET /api/alerts/current serves it on initial page
load, the on_alert hook updates it and pushes it over WebSocket as it
happens. Dismissal is client-side only (matching the existing frontend
behavior) — there's nothing to acknowledge server-side."""

_current: dict | None = None


def set_current_alert(alert) -> dict:
    global _current
    _current = {"id": alert.id, "text": alert.text}
    return _current


def get_current_alert() -> dict | None:
    return _current
