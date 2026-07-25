// Real-data service: talks to the AEGIS FastAPI backend over REST (initial
// load + actions) and WebSocket (live zone/feed/metrics/near-miss/alert
// updates). Exported types/functions are unchanged from the mock version
// this replaced, so no component needed to change.
import { useEffect, useState, useSyncExternalStore } from "react";

const API_BASE = "http://localhost:8000";
const WS_URL = "ws://localhost:8000/ws/live";

export type ZoneType =
  | "Perimeter Office"
  | "Conference Room"
  | "Open Floor / Core"
  | "Reception / Lobby"
  | "Server / Equipment Room"
  | "Storage / Back Office";

export type HvacStatus = "cooling" | "heating" | "idle" | "pre-cool" | "fault";
export type ZoneState = "ok" | "warn" | "danger";

export interface Zone {
  id: number;
  name: string;
  type: ZoneType;
  temp: number; // °C
  humidity: number; // %
  occupancy: number; // %
  hvac: HvacStatus;
  pmv: number; // -2..+2
  co2: number; // ppm
  fault: boolean;
  history: { t: number; temp: number; energy: number }[];
  aiEnabled: boolean; // false = zone forced to rule-based control, LLM never consulted
}

export interface ZoneSavings {
  zoneId: number;
  totalDecisions: number;
  aiDecisions: number;
  ruleBasedDecisions: number;
  totalKwhSaved: number;
  energySavedPct: number;
}

export interface Metrics {
  kwhSavedToday: number;
  costSaved: number; // ₹
  co2Avoided: number; // kg
  energySavedPct: number;
  comfortScorePct: number;
  carbonReducedKg: number;
  autonomousDecisions: number;
  humanOverrides: number;
  avgResponseMs: number;
  spark: number[];
}

export type AgentSource =
  "Energy Agent" | "Comfort Agent" | "Carbon Agent" | "Supervisor" | "Safety Validator";

export interface FeedLine {
  id: string;
  t: number;
  source: AgentSource;
  message: string;
  rejected?: boolean;
  zoneId?: number;
}

export type RouteLabel = "llm" | "deterministic" | "repeat_hold" | "";

// Raw agent identity as returned by the backend's AgentProposal schema —
// distinct from the frontend's `AgentSource` (which has a display-friendly
// space, e.g. "Energy Agent") used elsewhere in the app.
export type RawAgentId = "EnergyAgent" | "ComfortAgent" | "CarbonAgent";

export interface AgentProposalDetail {
  agent: RawAgentId;
  proposedAction: string;
  magnitude: number;
  reasoning: string;
  estimatedEnergyDeltaKwh: number;
  estimatedComfortDelta: number;
  estimatedCarbonDelta: number;
  confidence: number;
}

export interface CarbonForecastPoint {
  t: number;
  carbonGPerKwh: number;
}

export interface ZoneFeaturesDetail {
  zoneId: number;
  zoneType: string;
  pmv: number;
  coolingDemandFrac: number;
  occupancyNowPct: number;
  occupancyForecast30MinPct: number;
  energyIntensityWhPerM2: number;
  setpointC: number;
  tempC: number;
  co2Ppm: number;
  outdoorTempC: number;
  gridCarbonNowGPerKwh: number;
  carbonForecast3H: CarbonForecastPoint[];
  minutesToNextBooking: number | null;
  memoryHint: string;
  learnedComfortOffset: number;
}

export interface Decision {
  id: string;
  t: number;
  zoneId: number;
  zoneName: string;
  decision: string;
  status: "Executed" | "Blocked";
  netImpactKwh: number; // negative = saved
  reasoning: string;
  agents: AgentSource[];
  safetyCheck: string;
  blockedRule?: string;
  fallback?: string;
  missedSavingsKwh?: number;
  baseline: { setpoint: number; energy: number; pmv: number; carbon: number }[];
  actual: { setpoint: number; energy: number; pmv: number; carbon: number }[];
  // Step 13 routing transparency — present on decisions fetched via the
  // detail endpoint (both historical loadFullDecisions and the live WS feed).
  agentProposals?: AgentProposalDetail[];
  route?: RouteLabel;
  routeReason?: string;
  significance?: number | null;
  deterministicProposals?: AgentProposalDetail[];
  zoneFeatures?: ZoneFeaturesDetail | null;
  // Supervisor's per-proposal weighted score — only populated for the real
  // LLM route (the deterministic/tier1 paths don't build a scored-candidate
  // list), so this is often empty even on a fully "transparent" decision.
  candidateScores?: { agent: RawAgentId; score: number }[];
}

export interface DailySavings {
  date: string; // simulated calendar date, ISO (YYYY-MM-DD)
  kwhSaved: number;
  costSaved: number;
  co2Avoided: number;
  decisions: number;
}

export interface NearMiss {
  id: string;
  t: number;
  zoneId: number;
  proposal: string;
  reason: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "aegis";
  refusal?: boolean;
  text: string;
  t: number;
}

// Field names match ConfigPanel.tsx's existing local SAFETY_LIMITS shape
// exactly (type/tMin/tMax/hMin/hMax/co2/cycle) so that component only needs
// its hardcoded array swapped for a store read — nothing else about it changes.
interface SafetyLimitRow {
  type: string;
  tMin: number;
  tMax: number;
  hMin: number;
  hMax: number;
  co2: number;
  cycle: number;
}

// ---------------- Store ----------------

interface Store {
  zones: Zone[];
  metrics: Metrics;
  feed: FeedLine[];
  decisions: Decision[];
  // Rolling window of full decision-detail objects pushed live over the
  // WebSocket's "decision" message — same shape as a loadFullDecisions()
  // row, just arriving in real time rather than fetched on click. Kept
  // separate from `decisions` (the persisted historical log) so the live
  // feed component can render immediately without waiting on the log's
  // 15s poll.
  liveDecisions: Decision[];
  nearMisses: NearMiss[];
  chat: ChatMessage[];
  comparison: { t: number; ai: number; baseline: number; carbon: number; violation: number }[];
  alert: { id: string; text: string } | null;
  weights: { energy: number; comfort: number; carbon: number; cost: number };
  mode: "Balanced" | "Comfort-First" | "Max Savings" | "Eco-First";
  safetyLimits: SafetyLimitRow[];
  // The physics engine's own simulated clock (ms) — see formatSimTime below
  // for why this, not wall-clock time, is what the UI shows.
  simTimeMs: number | null;
}

const EMPTY_METRICS: Metrics = {
  kwhSavedToday: 0,
  costSaved: 0,
  co2Avoided: 0,
  energySavedPct: 0,
  comfortScorePct: 0,
  carbonReducedKg: 0,
  autonomousDecisions: 0,
  humanOverrides: 0,
  avgResponseMs: 0,
  spark: Array.from({ length: 24 }, () => 0),
};

const store: Store = {
  zones: [],
  metrics: EMPTY_METRICS,
  feed: [],
  decisions: [],
  liveDecisions: [],
  nearMisses: [],
  chat: [],
  comparison: [],
  alert: null,
  weights: { energy: 30, comfort: 30, carbon: 25, cost: 15 },
  mode: "Balanced",
  safetyLimits: [],
  simTimeMs: null,
};

// Bump store.simTimeMs forward if this candidate is newer — every message
// that carries a sim-clock timestamp (zone history, feed lines) can advance
// it; we never want a slightly-stale push to move the clock backwards.
function advanceSimTime(candidateMs: number | undefined | null) {
  if (candidateMs != null && candidateMs > (store.simTimeMs ?? 0)) {
    store.simTimeMs = candidateMs;
  }
}

function latestZoneHistoryMs(zones: Zone[]): number | null {
  let latest: number | null = null;
  for (const z of zones) {
    const last = z.history[z.history.length - 1];
    if (last && (latest === null || last.t > latest)) latest = last.t;
  }
  return latest;
}

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
function subscribe(l: () => void) {
  listeners.add(l);
  return () => listeners.delete(l);
}
export function useStore<T>(sel: (s: Store) => T): T {
  return useSyncExternalStore(
    subscribe,
    () => sel(store),
    () => sel(store),
  );
}

// ---------------- REST helpers ----------------

async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`);
  if (!res.ok) throw new Error(`GET ${path} -> ${res.status}`);
  return res.json() as Promise<T>;
}

async function apiPut<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`PUT ${path} -> ${res.status}`);
  return res.json() as Promise<T>;
}

async function apiPost<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`POST ${path} -> ${res.status}`);
  return res.json() as Promise<T>;
}

// ---------------- Wire-shape -> frontend-shape mapping ----------------

interface SafetyLimitApiRow {
  zoneType: string;
  tempMinC: number;
  tempMaxC: number;
  humidityMinPct: number;
  humidityMaxPct: number;
  co2MaxPpm: number;
  cyclingMaxPerHour: number;
}

function mapSafetyLimit(row: SafetyLimitApiRow): SafetyLimitRow {
  return {
    type: row.zoneType,
    tMin: row.tempMinC,
    tMax: row.tempMaxC,
    hMin: row.humidityMinPct,
    hMax: row.humidityMaxPct,
    co2: row.co2MaxPpm,
    cycle: row.cyclingMaxPerHour,
  };
}

interface PolicyWeightsApi {
  energy: number;
  comfort: number;
  carbon: number;
  cost: number;
  mode: string;
}

function applyPolicyWeights(res: PolicyWeightsApi) {
  store.weights = { energy: res.energy, comfort: res.comfort, carbon: res.carbon, cost: res.cost };
  store.mode = res.mode as Store["mode"];
}

interface DecisionDetailApi extends Omit<
  Decision,
  "blockedRule" | "fallback" | "missedSavingsKwh"
> {
  blockedRule: string | null;
  fallback: string | null;
  missedSavingsKwh: number | null;
}

function mapDecisionDetail(d: DecisionDetailApi): Decision {
  return {
    ...d,
    blockedRule: d.blockedRule ?? undefined,
    fallback: d.fallback ?? undefined,
    missedSavingsKwh: d.missedSavingsKwh ?? undefined,
  };
}

// The list endpoint is intentionally lightweight (no baseline/actual
// arrays); DecisionLog.tsx's detail dialog opens directly off the row
// object already in `store.decisions` rather than fetching on click, so
// full Decision objects (fetched via the detail endpoint) are what get
// stored — this keeps that component completely unmodified.
async function loadFullDecisions(limit = 20): Promise<Decision[]> {
  const summaries = await apiGet<{ id: string }[]>(`/api/decisions?limit=${limit}`);
  const details = await Promise.all(
    summaries.map((s) => apiGet<DecisionDetailApi>(`/api/decisions/${s.id}`)),
  );
  return details.map(mapDecisionDetail);
}

// ---------------- Initial load + live WebSocket ----------------

let started = false;
let ws: WebSocket | null = null;

async function loadInitial() {
  const results = await Promise.allSettled([
    apiGet<Zone[]>("/api/zones").then((v) => {
      store.zones = v;
      advanceSimTime(latestZoneHistoryMs(v));
    }),
    apiGet<Metrics>("/api/metrics/summary").then((v) => {
      store.metrics = v;
    }),
    loadFullDecisions().then((v) => {
      store.decisions = v;
    }),
    apiGet<NearMiss[]>("/api/near-misses?limit=20").then((v) => {
      store.nearMisses = v;
    }),
    apiGet<Store["comparison"]>("/api/comparison/today").then((v) => {
      store.comparison = v;
    }),
    apiGet<PolicyWeightsApi>("/api/policy-weights").then(applyPolicyWeights),
    apiGet<SafetyLimitApiRow[]>("/api/safety-limits").then((v) => {
      store.safetyLimits = v.map(mapSafetyLimit);
    }),
    apiGet<{ id: string; text: string } | null>("/api/alerts/current").then((v) => {
      store.alert = v;
    }),
  ]);
  for (const r of results) {
    if (r.status === "rejected")
      console.error("AEGIS: initial load failed for one resource", r.reason);
  }
  emit();
}

function connectWebSocket() {
  ws = new WebSocket(WS_URL);
  ws.onmessage = (event) => {
    let msg: { type: string; payload: unknown };
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    switch (msg.type) {
      case "zones":
        store.zones = msg.payload as Zone[];
        advanceSimTime(latestZoneHistoryMs(store.zones));
        break;
      case "feed": {
        const line = msg.payload as FeedLine;
        store.feed = [line, ...store.feed].slice(0, 80);
        advanceSimTime(line.t);
        break;
      }
      case "metrics":
        store.metrics = msg.payload as Metrics;
        break;
      case "near_miss":
        store.nearMisses = [msg.payload as NearMiss, ...store.nearMisses].slice(0, 20);
        break;
      case "decision": {
        const detail = mapDecisionDetail(msg.payload as DecisionDetailApi);
        store.liveDecisions = [detail, ...store.liveDecisions].slice(0, 30);
        break;
      }
      case "alert":
        store.alert = msg.payload as { id: string; text: string };
        break;
      default:
        return;
    }
    emit();
  };
  ws.onclose = () => {
    if (started) setTimeout(connectWebSocket, 2000);
  };
  ws.onerror = () => {
    ws?.close();
  };
}

export function startSimulation() {
  if (started || typeof window === "undefined") return;
  started = true;
  loadInitial();
  connectWebSocket();

  // Decisions and the comparison chart aren't pushed over the socket —
  // refresh them periodically so new entries/trends show up without a
  // page reload.
  setInterval(() => {
    loadFullDecisions()
      .then((d) => {
        store.decisions = d;
        emit();
      })
      .catch(() => {});
  }, 15_000);
  setInterval(() => {
    apiGet<Store["comparison"]>("/api/comparison/today")
      .then((c) => {
        store.comparison = c;
        emit();
      })
      .catch(() => {});
  }, 60_000);
}

// ---------------- Actions ----------------

export function injectFault(zoneId: number) {
  apiPost("/api/fault/inject", { zoneId, pattern: "stuck" }).catch((e) =>
    console.error("AEGIS: injectFault failed", e),
  );
}

export function setWeights(w: Partial<Store["weights"]>) {
  apiPut<PolicyWeightsApi>("/api/policy-weights", w)
    .then((res) => {
      applyPolicyWeights(res);
      emit();
    })
    .catch((e) => console.error("AEGIS: setWeights failed", e));
}

export function setMode(mode: Store["mode"]) {
  apiPut<PolicyWeightsApi>("/api/policy-weights", { mode })
    .then((res) => {
      applyPolicyWeights(res);
      emit();
    })
    .catch((e) => console.error("AEGIS: setMode failed", e));
}

export function setZoneAIMode(zoneId: number, aiEnabled: boolean) {
  // Optimistic local update — the next WS "zones" push confirms/corrects it.
  store.zones = store.zones.map((z) => (z.id === zoneId ? { ...z, aiEnabled } : z));
  emit();
  apiPut<{ zoneId: number; aiEnabled: boolean }>(`/api/zones/${zoneId}/ai-mode`, {
    aiEnabled,
  }).catch((e) => console.error("AEGIS: setZoneAIMode failed", e));
}

export function getZoneSavings(zoneId: number): Promise<ZoneSavings> {
  return apiGet<ZoneSavings>(`/api/zones/${zoneId}/savings`);
}

export function getDailySavings(days = 30): Promise<DailySavings[]> {
  return apiGet<DailySavings[]>(`/api/savings/daily?days=${days}`);
}

export function dismissAlert() {
  store.alert = null;
  emit();
}

export function sendChat(text: string) {
  const t = Date.now();
  store.chat = [...store.chat, { id: `u${t}`, role: "user", text, t }];
  emit();

  apiPost<ChatMessage>("/api/command", { text })
    .then((reply) => {
      store.chat = [...store.chat, reply];
      emit();
    })
    .catch((e) => {
      store.chat = [
        ...store.chat,
        {
          id: `a${Date.now()}`,
          role: "aegis",
          text: "Could not reach the AEGIS backend — check that it's running.",
          t: Date.now(),
        },
      ];
      emit();
      console.error("AEGIS: sendChat failed", e);
    });
}

// Convenience derived selectors
// All timestamps in this app are SIMULATED time, not wall-clock time — `t`
// is derived from the physics engine's own clock. In EnergyPlus mode
// (app.building.energyplus_engine) that clock comes straight from the TMY
// weather file's own calendar date, which is not today's real date (TMY =
// "Typical Meteorological Year," a splice of representative months from
// different real years — e.g. currently 24 Jan 1986). Showing only
// hour:minute:second (as this app used to) silently drops that date,
// which reads as "wrong"/"random" once the sim crosses a day boundary.
// Always render the full date alongside the time so it's unambiguous.
export function formatSimTime(t: number): string {
  return new Date(t).toLocaleString("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

// AEGIS controls one focused room at a time — the backend only ever runs
// the LLM decision pipeline for the zone(s) listed in its AI_ENABLED_ZONE_IDS
// config, so "the room" is simply whichever zone has aiEnabled=true. Falls
// back to the first zone before that data has loaded / if AI is off
// everywhere, so callers always get a stable zone to render.
export function focusZone(zones: Zone[]): Zone | undefined {
  return zones.find((z) => z.aiEnabled) ?? zones[0];
}

export function zoneState(z: Zone): ZoneState {
  if (z.fault) return "danger";
  if (Math.abs(z.pmv) > 1 || z.co2 > 950 || z.temp > 26.5 || z.temp < 20) return "danger";
  if (Math.abs(z.pmv) > 0.6 || z.co2 > 800) return "warn";
  return "ok";
}

// Auto-start on client
export function useStartSimulation() {
  useEffect(() => {
    startSimulation();
  }, []);
}

// small helper hook for animated number flash
export function useFlash<T>(value: T) {
  const [flash, setFlash] = useState(false);
  useEffect(() => {
    setFlash(true);
    const id = setTimeout(() => setFlash(false), 500);
    return () => clearTimeout(id);
  }, [value]);
  return flash;
}
