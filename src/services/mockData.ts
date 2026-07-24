// Central mock-data service. Swap this file to wire real WebSocket/REST later.
import { useEffect, useState, useSyncExternalStore } from "react";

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
  temp: number;          // °C
  humidity: number;      // %
  occupancy: number;     // %
  hvac: HvacStatus;
  pmv: number;           // -2..+2
  co2: number;           // ppm
  fault: boolean;
  history: { t: number; temp: number; energy: number }[];
}

export interface Metrics {
  kwhSavedToday: number;
  costSaved: number;   // ₹
  co2Avoided: number;  // kg
  energySavedPct: number;
  comfortScorePct: number;
  carbonReducedKg: number;
  autonomousDecisions: number;
  humanOverrides: number;
  avgResponseMs: number;
  spark: number[];
}

export type AgentSource =
  | "Energy Agent"
  | "Comfort Agent"
  | "Carbon Agent"
  | "Supervisor"
  | "Safety Validator";

export interface FeedLine {
  id: string;
  t: number;
  source: AgentSource;
  message: string;
  rejected?: boolean;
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

// ---------------- Store ----------------

const ZONE_DEFS: Pick<Zone, "id" | "name" | "type">[] = [
  { id: 1, name: "Zone 1 · Perimeter Office", type: "Perimeter Office" },
  { id: 2, name: "Zone 2 · Perimeter Office", type: "Perimeter Office" },
  { id: 3, name: "Zone 3 · Conference Room", type: "Conference Room" },
  { id: 4, name: "Zone 4 · Open Floor / Core", type: "Open Floor / Core" },
  { id: 5, name: "Zone 5 · Reception / Lobby", type: "Reception / Lobby" },
  { id: 6, name: "Zone 6 · Server / Equipment", type: "Server / Equipment Room" },
  { id: 7, name: "Zone 7 · Storage / Back Office", type: "Storage / Back Office" },
  { id: 8, name: "Zone 8 · 2F Perimeter Office", type: "Perimeter Office" },
];

const rand = (min: number, max: number) => min + Math.random() * (max - min);
const clamp = (v: number, a: number, b: number) => Math.min(b, Math.max(a, v));

function seedZone(def: (typeof ZONE_DEFS)[number]): Zone {
  const temp = rand(21, 25);
  const now = Date.now();
  const history = Array.from({ length: 24 }, (_, i) => ({
    t: now - (24 - i) * 60_000,
    temp: temp + rand(-0.8, 0.8),
    energy: rand(1.5, 4),
  }));
  return {
    ...def,
    temp,
    humidity: rand(42, 58),
    occupancy: def.type === "Server / Equipment Room" ? 0 : Math.round(rand(0, 90)),
    hvac: "cooling",
    pmv: rand(-0.4, 0.4),
    co2: Math.round(rand(450, 700)),
    fault: false,
    history,
  };
}

function seedDecisions(): Decision[] {
  return [
    {
      id: "d1",
      t: Date.now() - 8 * 60_000,
      zoneId: 3,
      zoneName: "Zone 3 · Conference Room",
      decision: "Pre-cool 12 min before 15:00 booking",
      status: "Executed",
      netImpactKwh: -1.8,
      reasoning:
        "Booking at 15:00 for 8 people. Shifting cooling to low-carbon grid window at 14:48 lowers peak draw and improves comfort on arrival.",
      agents: ["Energy Agent", "Comfort Agent", "Carbon Agent", "Supervisor"],
      safetyCheck: "PASS — within temp/CO2/cycling bounds.",
      baseline: makeSeries(24, 4.2, 0.5),
      actual: makeSeries(24, 3.1, 0.1),
    },
    {
      id: "d2",
      t: Date.now() - 22 * 60_000,
      zoneId: 2,
      zoneName: "Zone 2 · Perimeter Office",
      decision: "Reduce ventilation 30% (proposed)",
      status: "Blocked",
      netImpactKwh: 0,
      reasoning: "Energy Agent proposed cutting fresh-air intake to save fan power during low occupancy.",
      agents: ["Energy Agent", "Safety Validator"],
      safetyCheck: "FAIL — CO2 projected to exceed 1000 ppm limit within 18 min.",
      blockedRule: "CO2 ppm ≤ 1000 (Tier-2 facility limit)",
      fallback: "Held ventilation at baseline; nudged setpoint +0.5°C instead.",
      missedSavingsKwh: 0.9,
      baseline: makeSeries(24, 3.6, -0.1),
      actual: makeSeries(24, 3.4, -0.15),
    },
  ];
}

function makeSeries(n: number, base: number, comfortBias: number) {
  return Array.from({ length: n }, (_, i) => ({
    setpoint: 23 + Math.sin(i / 3) * 0.4,
    energy: clamp(base + Math.sin(i / 2) * 0.4 + rand(-0.2, 0.2), 0.5, 8),
    pmv: comfortBias + Math.sin(i / 4) * 0.2,
    carbon: clamp(base * 0.45 + Math.sin(i / 3) * 0.1, 0.2, 5),
  }));
}

interface Store {
  zones: Zone[];
  metrics: Metrics;
  feed: FeedLine[];
  decisions: Decision[];
  nearMisses: NearMiss[];
  chat: ChatMessage[];
  comparison: { t: number; ai: number; baseline: number; carbon: number; violation: number }[];
  alert: { id: string; text: string } | null;
  weights: { energy: number; comfort: number; carbon: number; cost: number };
  mode: "Balanced" | "Comfort-First" | "Max Savings" | "Eco-First";
}

const store: Store = {
  zones: ZONE_DEFS.map(seedZone),
  metrics: {
    kwhSavedToday: 128.4,
    costSaved: 1284,
    co2Avoided: 62.3,
    energySavedPct: 27,
    comfortScorePct: 96,
    carbonReducedKg: 62,
    autonomousDecisions: 143,
    humanOverrides: 2,
    avgResponseMs: 184,
    spark: Array.from({ length: 24 }, () => rand(20, 40)),
  },
  feed: [],
  decisions: seedDecisions(),
  nearMisses: [
    { id: "n1", t: Date.now() - 3 * 60_000, zoneId: 2, proposal: "Disable ventilation Zone 2", reason: "CO2 would exceed 1000 ppm limit" },
    { id: "n2", t: Date.now() - 11 * 60_000, zoneId: 6, proposal: "Raise Zone 6 setpoint +3°C", reason: "Server room max temp 24°C exceeded" },
    { id: "n3", t: Date.now() - 26 * 60_000, zoneId: 3, proposal: "Skip pre-cool Zone 3", reason: "Booking within comfort window" },
  ],
  chat: [],
  comparison: Array.from({ length: 48 }, (_, i) => {
    const hour = i / 2;
    const base = 40 + Math.sin((hour - 6) / 3) * 22 + (hour > 8 && hour < 20 ? 20 : 0);
    return {
      t: hour,
      baseline: clamp(base + rand(-2, 2), 10, 90),
      ai: clamp(base * 0.72 + rand(-2, 2), 8, 70),
      carbon: clamp(200 + Math.sin(hour / 4) * 60 + rand(-10, 10), 80, 320),
      violation: Math.random() < 0.06 ? 1 : 0,
    };
  }),
  alert: {
    id: "a1",
    text: "Heatwave forecast in 3 hours — pre-cooling Zones 1, 2, 8 using low-carbon morning energy.",
  },
  weights: { energy: 30, comfort: 30, carbon: 25, cost: 15 },
  mode: "Balanced",
};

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

// ---------------- Simulation ticks ----------------

const AGENT_SAMPLES: { source: AgentSource; msg: () => string; rejected?: boolean }[] = [
  { source: "Energy Agent", msg: () => `proposes: reduce Zone ${1 + Math.floor(Math.random() * 8)} setpoint 1°C` },
  { source: "Energy Agent", msg: () => `detects load shed opportunity on chiller circuit` },
  { source: "Comfort Agent", msg: () => `PMV drift +0.3 in Zone ${1 + Math.floor(Math.random() * 8)} — nudge airflow` },
  { source: "Comfort Agent", msg: () => `REJECTED — booking in 20 min`, rejected: true },
  { source: "Carbon Agent", msg: () => `grid intensity 182 gCO₂/kWh — favorable window` },
  { source: "Carbon Agent", msg: () => `shifting 4.2 kWh load to next low-carbon interval` },
  { source: "Supervisor", msg: () => `approved alternative — pre-cool Zone 5` },
  { source: "Supervisor", msg: () => `arbitration complete: 3 proposals, 1 accepted` },
  { source: "Safety Validator", msg: () => `BLOCKED: CO2 would exceed 1000 ppm in Zone 2`, rejected: true },
  { source: "Safety Validator", msg: () => `PASS: setpoint delta within Tier-2 bounds` },
];

let feedSeq = 0;
function pushFeed() {
  const s = AGENT_SAMPLES[Math.floor(Math.random() * AGENT_SAMPLES.length)];
  const t = Date.now();
  const line: FeedLine = {
    id: `f${++feedSeq}-${t}`,
    t,
    source: s.source,
    message: s.msg(),
    rejected: s.rejected,
  };
  store.feed = [line, ...store.feed].slice(0, 80);
}

function tickZones() {
  store.zones = store.zones.map((z) => {
    if (z.fault) return z;
    const drift = rand(-0.15, 0.15);
    const temp = clamp(z.temp + drift, 19, 28);
    const humidity = clamp(z.humidity + rand(-0.6, 0.6), 35, 65);
    const occDelta = rand(-4, 4);
    const occupancy = z.type === "Server / Equipment Room" ? 0 : clamp(z.occupancy + occDelta, 0, 100);
    const co2 = clamp(z.co2 + rand(-15, 20), 420, 1100);
    const pmv = clamp((temp - 23) * 0.35 + rand(-0.1, 0.1), -2, 2);
    const history = [...z.history.slice(1), { t: Date.now(), temp, energy: rand(1.2, 4.5) }];
    return { ...z, temp, humidity, occupancy: Math.round(occupancy), co2: Math.round(co2), pmv, history };
  });
}

function tickMetrics() {
  const m = store.metrics;
  store.metrics = {
    ...m,
    kwhSavedToday: +(m.kwhSavedToday + rand(0.05, 0.25)).toFixed(2),
    costSaved: +(m.costSaved + rand(0.5, 2.5)).toFixed(0),
    co2Avoided: +(m.co2Avoided + rand(0.02, 0.12)).toFixed(2),
    autonomousDecisions: m.autonomousDecisions + (Math.random() < 0.35 ? 1 : 0),
    avgResponseMs: Math.round(clamp(m.avgResponseMs + rand(-6, 6), 120, 260)),
    spark: [...m.spark.slice(1), rand(18, 44)],
    energySavedPct: clamp(m.energySavedPct + rand(-0.2, 0.25), 15, 35),
    comfortScorePct: clamp(m.comfortScorePct + rand(-0.15, 0.15), 90, 99.5),
    carbonReducedKg: +(m.carbonReducedKg + rand(0.01, 0.08)).toFixed(2),
  };
}

let started = false;
export function startSimulation() {
  if (started || typeof window === "undefined") return;
  started = true;
  setInterval(() => { tickZones(); emit(); }, 1500);
  setInterval(() => { tickMetrics(); emit(); }, 1200);
  setInterval(() => { pushFeed(); emit(); }, 1800);
  setInterval(() => {
    // occasional near-miss
    if (Math.random() < 0.35) {
      const z = 1 + Math.floor(Math.random() * 8);
      store.nearMisses = [
        {
          id: `n${Date.now()}`,
          t: Date.now(),
          zoneId: z,
          proposal: `Cut HVAC Zone ${z}`,
          reason: "Would breach comfort/CO2 bound",
        },
        ...store.nearMisses,
      ].slice(0, 20);
      emit();
    }
  }, 9000);
}

// ---------------- Actions ----------------

export function injectFault(zoneId: number) {
  store.zones = store.zones.map((z) =>
    z.id === zoneId ? { ...z, fault: true, hvac: "fault" } : z,
  );
  store.feed = [
    {
      id: `f-fault-${Date.now()}`,
      t: Date.now(),
      source: "Safety Validator" as AgentSource,
      message: `SENSOR FAULT Zone ${zoneId} — engaging fallback control profile`,
      rejected: true,
    },
    ...store.feed,
  ].slice(0, 80);
  emit();
  setTimeout(() => {
    store.zones = store.zones.map((z) =>
      z.id === zoneId ? { ...z, fault: false, hvac: "cooling" } : z,
    );
    store.feed = [
      {
        id: `f-fault-clear-${Date.now()}`,
        t: Date.now(),
        source: "Supervisor" as AgentSource,
        message: `Zone ${zoneId} sensor recovered — resuming normal control`,
      },
      ...store.feed,
    ].slice(0, 80);
    emit();
  }, 18000);
}

export function setWeights(w: Partial<Store["weights"]>) {
  const merged = { ...store.weights, ...w };
  const sum = merged.energy + merged.comfort + merged.carbon + merged.cost || 1;
  store.weights = {
    energy: Math.round((merged.energy / sum) * 100),
    comfort: Math.round((merged.comfort / sum) * 100),
    carbon: Math.round((merged.carbon / sum) * 100),
    cost: Math.round((merged.cost / sum) * 100),
  };
  emit();
}

export function setMode(mode: Store["mode"]) {
  store.mode = mode;
  const presets: Record<Store["mode"], Store["weights"]> = {
    Balanced: { energy: 30, comfort: 30, carbon: 25, cost: 15 },
    "Comfort-First": { energy: 15, comfort: 55, carbon: 15, cost: 15 },
    "Max Savings": { energy: 55, comfort: 15, carbon: 15, cost: 15 },
    "Eco-First": { energy: 20, comfort: 20, carbon: 50, cost: 10 },
  };
  store.weights = presets[mode];
  emit();
}

export function dismissAlert() {
  store.alert = null;
  emit();
}

const UNSAFE_PATTERNS = [/ignore comfort/i, /disable safety/i, /override.*(co2|ventilation)/i, /40% right now/i];

export function sendChat(text: string) {
  const t = Date.now();
  store.chat = [
    ...store.chat,
    { id: `u${t}`, role: "user", text, t },
  ];
  emit();
  setTimeout(() => {
    const unsafe = UNSAFE_PATTERNS.some((r) => r.test(text));
    if (unsafe) {
      store.chat = [
        ...store.chat,
        {
          id: `a${Date.now()}`,
          role: "aegis",
          refusal: true,
          t: Date.now(),
          text: "Refusing: that command would breach Tier-2 comfort and CO2 safety limits. Instead I'm applying a 12% reduction via low-carbon load shift and 0.7°C setpoint drift — projected 9.3 kWh saved without violations.",
        },
      ];
    } else {
      store.chat = [
        ...store.chat,
        {
          id: `a${Date.now()}`,
          role: "aegis",
          t: Date.now(),
          text: mockReply(text),
        },
      ];
    }
    emit();
  }, 700);
}

function mockReply(q: string): string {
  if (/why/i.test(q)) return "Zone 4 setpoint was raised 0.6°C because occupancy dropped below 20% and the grid entered a high-carbon window (312 gCO₂/kWh).";
  if (/weekend/i.test(q)) return "Applied 15% weekend reduction plan: setback schedules Fri 19:00 → Mon 07:00 across Zones 1-5 and 7. Estimated 42 kWh saved, comfort unchanged.";
  return "Acknowledged. Coordinating with Comfort and Carbon agents — you'll see the resulting decisions in the log within ~30s.";
}

// Convenience derived selectors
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
