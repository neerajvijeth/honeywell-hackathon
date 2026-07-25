"""Step 13: shared per-tick LLM token budget allocator across zones. Pure,
dependency-free ranking/allocation logic (no engine, no agents, no DB) so
it's independently testable — see app.orchestration.router for where the
significance/staleness inputs actually come from."""
from dataclasses import dataclass


@dataclass
class ZoneRankInfo:
    zone_id: int
    significance: float
    staleness_s: float
    forced: bool  # staleness ceiling already tripped for this zone


def allocate(ranked: list[ZoneRankInfo], budget_tokens: float, tokens_per_decision: float) -> set[int]:
    """Returns the zone_ids granted a real LLM call this tick. Callers
    should only pass zones that are already eligible to compete at all
    (e.g. above the significance threshold, or forced) — this function
    itself does not apply any threshold, it only rations a shared budget
    across whatever candidates it's given.

    Forced zones (staleness ceiling tripped) always get a slot — staleness
    must never be defeated by budget pressure, even if that means this tick
    runs over budget (an explicit, expected over-budget event, not a silent
    drop). Remaining zones are ranked by significance descending, tie-broken
    by staleness descending so the longest-neglected zone among equals wins
    — this is what prevents starvation without a separate rotation rule."""
    granted: set[int] = {z.zone_id for z in ranked if z.forced}
    spent = len(granted) * tokens_per_decision

    candidates = sorted(
        (z for z in ranked if not z.forced),
        key=lambda z: (z.significance, z.staleness_s),
        reverse=True,
    )
    for z in candidates:
        if spent + tokens_per_decision > budget_tokens:
            break  # fixed per-decision cost: nothing lower-ranked fits either
        granted.add(z.zone_id)
        spent += tokens_per_decision
    return granted
