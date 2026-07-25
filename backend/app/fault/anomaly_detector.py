"""Independent anomaly detection (Step 9): given a zone's raw sensor
reading (which may or may not be corrupted — this class has no knowledge
of SensorFaultSimulator), detects a missing or stuck-value pattern and
proposes a fallback: a healthy neighboring zone of the same type, or the
last-known-good reading for this zone."""
from collections import defaultdict, deque
from dataclasses import dataclass

HISTORY_LEN = 3  # a real thermal zone's temp always drifts a little each
# tick from continuous ODE integration; an EXACT repeat across this many
# consecutive readings is itself the anomaly signal for "stuck".


@dataclass
class AnomalyResult:
    zone_id: int
    detected: bool
    pattern: str | None  # "missing" | "stuck"
    fallback_source: str | None  # "neighbor:<zone_id>" | "last_known_good"
    corrected_reading: dict


class AnomalyDetector:
    def __init__(self):
        # RAW incoming readings only — never the corrected/fallback value.
        # Mixing corrected values back in here would let a still-ongoing
        # fault "look healthy" again the moment it's first corrected once
        # (the corrected value breaks the run of identical entries), so a
        # persistently stuck sensor would flicker detected/undetected
        # instead of staying flagged for as long as it's actually stuck.
        self._raw_history: dict[int, deque] = defaultdict(lambda: deque(maxlen=HISTORY_LEN))
        self._last_known_good: dict[int, dict] = {}

    def check(self, zone_id: int, reading: dict, sibling_readings: dict[int, dict]) -> AnomalyResult:
        raw_history = self._raw_history[zone_id]

        pattern = None
        if reading.get("temp_c") is None:
            pattern = "missing"
        elif len(raw_history) == HISTORY_LEN and all(h == reading for h in raw_history):
            pattern = "stuck"

        if pattern is None and len(raw_history) == HISTORY_LEN:
            # The oldest entry is about to be evicted and just survived a
            # full window without ever being part of an all-identical run —
            # only NOW is it confirmed safe to trust as "last known good".
            # (A reading gets provisionally appended to raw_history the
            # instant it arrives, before we know whether it's the start of
            # a stuck run — so we can't trust it as "good" until it's aged
            # out of the window unscathed.)
            self._last_known_good[zone_id] = raw_history[0]

        raw_history.append(reading)

        if pattern is None:
            return AnomalyResult(zone_id=zone_id, detected=False, pattern=None, fallback_source=None, corrected_reading=reading)

        neighbor_id, neighbor_reading = None, None
        for sid, sreading in sibling_readings.items():
            if sreading.get("temp_c") is not None:
                neighbor_id, neighbor_reading = sid, sreading
                break

        if neighbor_reading is not None:
            corrected, source = neighbor_reading, f"neighbor:{neighbor_id}"
        else:
            corrected = self._last_known_good.get(zone_id, reading)
            source = "last_known_good"

        return AnomalyResult(zone_id=zone_id, detected=True, pattern=pattern, fallback_source=source, corrected_reading=corrected)
