import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Force the Groq branch regardless of what's in backend/.env for the real
# running server (whose default is now LLM_PROVIDER=ollama) — several tests
# assert Groq-specific behavior (dedicated per-zone keys, monkeypatching
# call_structured by name, the "no GROQ_API_KEY" fallback-to-RuleBasedController
# behavior) and would silently break, or start hitting a real local Ollama
# instance, if a developer's local .env has LLM_PROVIDER=ollama set.
os.environ["LLM_PROVIDER"] = "groq"

# Force the test suite to always run key-less/offline, regardless of what's
# in backend/.env for the real running server. Several tests explicitly
# assert the "no GROQ_API_KEY" fallback-to-RuleBasedController behavior, and
# none should make real network calls to Groq (slow, non-deterministic,
# burns quota). python-dotenv's load_dotenv() (called in app/config.py)
# does not override an already-set os.environ value by default, so setting
# this here — before any test imports app.config — wins.
os.environ["GROQ_API_KEY"] = ""

# Same principle for the per-zone dedicated keys (Step 13) — backend/.env
# has real keys filled in for zones 1-2 for the live server. Without this,
# GROQ_API_KEY_BY_ZONE would pick those up via os.getenv() and tests that
# assert the no-key fallback behavior for zone 1/2 would instead make real
# Groq calls (burning quota, non-deterministic, and defeating the whole
# point of forcing GROQ_API_KEY="" above).
for _zone_id in range(1, 9):
    os.environ[f"GROQ_API_KEY_ZONE_{_zone_id}"] = ""

# Belt-and-suspenders alongside forcing LLM_PROVIDER=groq above: point the
# Ollama URL at a port nothing listens on so any test path that somehow still
# reaches call_structured_local fails fast and deterministically
# (immediate connection-refused, not a slow timeout) instead of hitting a
# real local Ollama instance if one happens to be running on the machine
# running the tests.
os.environ["OLLAMA_BASE_URL"] = "http://127.0.0.1:1"

# Force RC-thermal physics for the test suite so tests never require the
# EnergyPlus co-sim container. The real app defaults to PHYSICS_MODE=energyplus.
os.environ["PHYSICS_MODE"] = "rc"

# The live control loop staggers real-LLM zone dispatch by 30s (rolling
# Groq TPM window — see app/config.py's ZONE_DISPATCH_STAGGER_SECONDS
# comment). Tests don't need that real-world pacing and it would make any
# test touching tick_decisions' unrouted fallback path take minutes.
os.environ["ZONE_DISPATCH_STAGGER_SECONDS"] = "0"
