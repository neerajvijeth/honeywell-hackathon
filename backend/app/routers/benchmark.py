"""Step 12 REST surface: serves the summary file scripts/run_benchmark.py
produces. Running the full week is a deliberate, occasional action (tens of
seconds of compute) — not something to trigger from a GET — so this only
reads the existing result."""
import json

from fastapi import APIRouter, HTTPException

from app.benchmark.runner import SUMMARY_PATH

router = APIRouter(prefix="/api", tags=["benchmark"])


@router.get("/benchmark/summary")
def get_benchmark_summary():
    if not SUMMARY_PATH.exists():
        raise HTTPException(status_code=404, detail="No benchmark run yet — run `python scripts/run_benchmark.py`.")
    return json.loads(SUMMARY_PATH.read_text())
