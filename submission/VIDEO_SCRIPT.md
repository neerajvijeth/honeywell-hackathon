# AEGIS — PoC Demonstration Video: Shot Script (≤ 3:00)

**This is a shooting script for the user to record, not a video file — screen recording and narration are outside what this assistant can produce.** Everything below points at real, already-verified behavior in this exact environment (real EnergyPlus co-sim confirmed live, real Groq calls confirmed working, real decisions confirmed firing) — no staging needed.

Target runtime: **2:40–3:00**. Record at 1080p/60fps if possible; trim in any editor to the final cut.

---

## Pre-recording checklist

1. **Start the EnergyPlus co-sim container** (already built in this environment — don't rebuild):
   ```
   cd backend && bash scripts/start_cosim.sh    # polls until the MCP server is healthy
   ```
2. **Confirm `backend/.env` has `LLM_PROVIDER=groq`** and the `GROQ_API_KEY_ZONE_1..6` slots filled — these feed the key-pool rotation (`app/agents/key_pool.py`), so the demo makes real, rotating Groq calls rather than falling back to hold.
3. **Start the backend** with a demo-friendly decision cadence (physics stays at EnergyPlus's real 900s/15-min timestep — see `ARCHITECTURE.md` §7 for why that must NOT be lowered):
   ```
   cd backend && DECISION_TICK_SECONDS=100 SCHEDULER_POLL_SECONDS=10 uvicorn app.main:app --port 8000
   ```
   Confirm `GET /api/system/status` reports `"mode": "energyplus"` (not the RC-thermal fallback reason) — capture this on screen once as live proof.
4. **Start the frontend**: `npm run dev`, open the dashboard.
5. **Pre-run buffer**: let the system run live for 20–30 real minutes before recording, so the Decision Log / temp trend already have real accumulated history rather than an empty first-load state. (A real decision already observed in this environment during testing: *"Pre-cool -1.5°C — Pre-cooling the Perimeter Office by 1.5°C now lowers the zone's peak load during the anticipated carbon spike in the next 3 hours..."* — expect something in this shape, not identical wording.)
6. Optional but strong: use **Fault Injection** on Zone 1 to trigger one visible safety event mid-recording — proves the safety layer is real, not decorative.

---

## Shot list

| # | Time | Screen / component | What to say | Why it matters |
|---|---|---|---|---|
| 1 | 0:00–0:15 | Terminal: `GET /api/system/status` showing `"mode": "energyplus"` + backend startup log (`llm_provider=groq`) | "AEGIS is running against a real EnergyPlus co-simulation, driven over the Model Context Protocol, with a live Groq API key rotating across a pool of keys for its agent calls." | Proves the two hardest-to-fake claims — real physics engine, real LLM, real MCP — before any UI |
| 2 | 0:15–0:35 | **Digital Twin · Focused Room** — Zone 1 · Perimeter Office, live temp/humidity/CO₂/occupancy/HVAC/PMV updating | "This is one real room inside a DOE Reference Medium Office — EnergyPlus simulates the whole building; AEGIS manages this one room end to end, streamed live over a WebSocket." | Establishes the closed-loop feedback path: EnergyPlus → AEGIS |
| 3 | 0:35–1:10 | **Live Decision Feed / Decision Log** — expand a real decision card: the combined call's Energy/Comfort/Carbon proposals, the Supervisor's chosen action, the Safety check | "One Groq tool call proposes three independent perspectives — Energy, Comfort, Carbon — in a single response. A deterministic Supervisor scores them against facility policy and picks one; Safety validates it before it ever reaches EnergyPlus." | The core tool-calling / agentic-autonomy story — show the actual expanded card |
| 4 | 1:10–1:30 | Same card / Zone panel — point out the HVAC status (e.g. `pre-cool`) now matching the chosen action | "The setpoint change is injected straight back into the live EnergyPlus instance — this is the closed loop completing, not a dashboard number changing in isolation." | Forward Injection: AI → EnergyPlus, explicitly required by the brief |
| 5 | 1:30–1:50 | **Fault Injection** on Zone 1 → watch it go to `warn`/`danger` → the next decision shows `Rule-Based · No Agents Consulted` | "A hard safety violation skips the LLM entirely — sub-10ms rule-based correction. The LLM is only ever consulted when it's safe to consult." | Proves the safety-gate claim live |
| 6 | 1:50–2:10 | **Config Panel** — switch the priority mode (Balanced → Max Savings) live, next decision visibly changes | "The same code, the same safety limits — only the facility's policy weights change — and the system's real behavior shifts with it. No code change, no extra LLM call." | Tunable-policy story, ties directly into the quantitative results |
| 7 | 2:10–2:40 | Cut to the **Quantitative Savings Dashboard** (`submission/savings_dashboard.html`) — the three-mode comparison | "Comfort-First and Balanced both trade a small amount of energy for roughly halving occupant comfort violations; Max Savings flips to a genuine 13% energy reduction at real comfort cost — the same policy knob you just saw, now shown across a full simulated week." | Delivers the required quantitative proof, and directly demonstrates the tunable tradeoff wasn't cherry-picked |
| 8 | 2:40–3:00 | Cut back to the live Zone Grid | "AEGIS — EnergyPlus to decision to setpoint, closing the loop live." | Clean close on the live system |

---

## Framing notes

- **Don't narrate over dead air.** Physics ticks every 15 real minutes at genuine 1x real-time (deliberately not sped up — see `ARCHITECTURE.md`). If nothing visibly changes for a stretch, cut to the pre-existing history/dashboard rather than waiting live.
- **Keep every claim tied to something visibly on screen at the moment you say it.**
- **Be upfront about which benchmark ran on which engine.** The live demo runs on real EnergyPlus; the quantitative dashboard's full-week comparison runs on the fast RC-thermal benchmark harness by design (so a full simulated week finishes in seconds, not real-time) — say this plainly if you show both back to back, exactly as the architecture doc and dashboard footer already do. Don't let a viewer assume the dashboard numbers came from live EnergyPlus.

---

## After recording

- Trim to ≤ 3:00 exactly.
- Export H.264 MP4, 1080p.
- Store the final file alongside the other deliverables, e.g. `submission/aegis_demo.mp4` (not created by this pass — this document is the shot list, not the recording).
