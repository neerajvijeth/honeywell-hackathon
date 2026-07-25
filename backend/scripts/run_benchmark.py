"""Step 12: run the full simulated week and print/save the headline stats.

Usage (from backend/, with the venv active):
    python scripts/run_benchmark.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.benchmark.runner import SUMMARY_PATH, run_full_benchmark  # noqa: E402
from app.db import init_db  # noqa: E402


async def main():
    init_db()
    print("Running full simulated week (baseline, as-deployed, with-agent-heuristics)...")
    summary = await run_full_benchmark()

    print(f"\nWrote {SUMMARY_PATH}\n")
    print(f"groqKeyPresentDuringRun: {summary['groqKeyPresentDuringRun']}\n")

    for label, key in (("AS DEPLOYED (this environment)", "asDeployed"), ("WITH AGENT HEURISTICS (headline)", "withAgentHeuristics")):
        h = summary["headline"][key]
        print(f"=== {label} ===")
        print(f"  Energy saved:       {h['energySavedPct']:.1f}%")
        print(f"  Comfort violations: {h['comfortViolationCount']}")
        print(f"  CO2 avoided:        {h['co2AvoidedKg']:.1f} kg")
        print()

    print(summary["note"])


if __name__ == "__main__":
    asyncio.run(main())
