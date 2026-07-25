// Shared "decision transparency" rendering — used by both DecisionLog.tsx's
// historical detail dialog and LiveDecisionFeed.tsx's expandable live cards,
// so the two views can never drift apart on how a decision's full pipeline
// (router verdict -> agent proposals -> supervisor pick -> action) is shown.
import { useState } from "react";
import { ChevronDown, ChevronRight, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  type AgentProposalDetail,
  type Decision,
  type RawAgentId,
  type RouteLabel,
  type ZoneFeaturesDetail,
} from "@/services/mockData";
import { ResponsiveContainer, AreaChart, Area, XAxis, YAxis, Tooltip } from "recharts";

const RAW_AGENT_LABEL: Record<RawAgentId, string> = {
  EnergyAgent: "Energy Agent",
  ComfortAgent: "Comfort Agent",
  CarbonAgent: "Carbon Agent",
};

const RAW_AGENT_COLOR: Record<RawAgentId, string> = {
  EnergyAgent: "var(--energy)",
  ComfortAgent: "var(--comfort)",
  CarbonAgent: "var(--carbon)",
};

const ROUTE_STYLE: Record<string, { label: string; className: string }> = {
  llm: { label: "LLM · 3-Agent Ensemble", className: "border-ok/40 text-ok" },
  deterministic: {
    label: "Deterministic · Cheap Path",
    className: "border-warn/40 text-warn",
  },
  repeat_hold: {
    label: "Repeat Hold · No Change",
    className: "border-muted-foreground/40 text-muted-foreground",
  },
  "": {
    label: "Rule-Based · No Agents Consulted",
    className: "border-muted-foreground/40 text-muted-foreground",
  },
};

export function RouteBadge({ route }: { route?: RouteLabel }) {
  const style = ROUTE_STYLE[route ?? ""] ?? ROUTE_STYLE[""];
  return (
    <Badge variant="outline" className={`gap-1 text-[10px] ${style.className}`}>
      <Sparkles className="h-3 w-3" />
      {style.label}
    </Badge>
  );
}

export function RouterMeta({ d }: { d: Decision }) {
  if (!d.routeReason && d.significance == null) return null;
  return (
    <div className="rounded border border-border bg-background/40 p-3 text-xs">
      <div className="text-[10px] uppercase tracking-widest text-muted-foreground mb-1">
        Router Verdict
      </div>
      <p className="text-foreground/80">{d.routeReason}</p>
      {d.significance != null && (
        <div className="mono mt-1 text-muted-foreground">
          significance = {d.significance.toFixed(3)}
        </div>
      )}
    </div>
  );
}

function ProposalCard({
  p,
  score,
  isWinner,
}: {
  p: AgentProposalDetail;
  score?: number;
  isWinner: boolean;
}) {
  const color = RAW_AGENT_COLOR[p.agent];
  return (
    <div
      className={`rounded border p-3 text-xs transition-colors ${
        isWinner ? "border-ai/60 bg-ai/5" : "border-border bg-background/40"
      }`}
    >
      <div className="flex items-center justify-between">
        <span className="font-medium" style={{ color }}>
          {RAW_AGENT_LABEL[p.agent]}
        </span>
        {isWinner && (
          <Badge variant="outline" className="border-ai/50 text-ai text-[9px]">
            Selected
          </Badge>
        )}
      </div>
      <div className="mono mt-1.5 text-foreground/90">
        {p.proposedAction} <span className="text-muted-foreground">×{p.magnitude.toFixed(2)}</span>
      </div>
      <p className="mt-1.5 text-foreground/70 leading-relaxed">{p.reasoning}</p>
      <div className="mono mt-2 grid grid-cols-3 gap-1 text-[10px] text-muted-foreground">
        <div>ΔE {p.estimatedEnergyDeltaKwh.toFixed(2)}</div>
        <div>ΔPMV {p.estimatedComfortDelta.toFixed(2)}</div>
        <div>ΔC {p.estimatedCarbonDelta.toFixed(2)}</div>
      </div>
      <div className="mt-2 flex items-center gap-2">
        <div className="h-1 flex-1 overflow-hidden rounded-full bg-border">
          <div
            className="h-full rounded-full"
            style={{ width: `${Math.round(p.confidence * 100)}%`, background: color }}
          />
        </div>
        <span className="mono text-[10px] text-muted-foreground">
          conf {p.confidence.toFixed(2)}
        </span>
      </div>
      {score != null && (
        <div className="mono mt-1 text-[10px] text-muted-foreground">score {score.toFixed(3)}</div>
      )}
    </div>
  );
}

export function AgentProposalGrid({ d }: { d: Decision }) {
  const proposals = d.agentProposals?.length ? d.agentProposals : (d.deterministicProposals ?? []);
  if (proposals.length === 0) return null;

  const scoreByAgent = new Map((d.candidateScores ?? []).map((c) => [c.agent, c.score]));
  const winnerAgent =
    scoreByAgent.size > 0
      ? [...scoreByAgent.entries()].reduce((a, b) => (b[1] > a[1] ? b : a))[0]
      : null;

  return (
    <div>
      <div className="text-[10px] uppercase tracking-widest text-muted-foreground mb-2">
        Agent Proposals{d.route === "deterministic" ? " (deterministic stand-ins)" : ""}
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {proposals.map((p) => (
          <ProposalCard
            key={p.agent}
            p={p}
            score={scoreByAgent.get(p.agent)}
            isWinner={p.agent === winnerAgent}
          />
        ))}
      </div>
    </div>
  );
}

export function ZoneFeaturesPanel({ f }: { f: ZoneFeaturesDetail }) {
  const [expanded, setExpanded] = useState(false);
  const stats: [string, string][] = [
    ["Temp", `${f.tempC.toFixed(1)}°C`],
    ["Setpoint", `${f.setpointC.toFixed(1)}°C`],
    ["PMV", f.pmv.toFixed(2)],
    ["CO2", `${f.co2Ppm.toFixed(0)} ppm`],
    ["Occupancy now", `${(f.occupancyNowPct * 100).toFixed(0)}%`],
    ["Occupancy +30m", `${(f.occupancyForecast30MinPct * 100).toFixed(0)}%`],
    ["Outdoor temp", `${f.outdoorTempC.toFixed(1)}°C`],
    ["Grid carbon now", `${f.gridCarbonNowGPerKwh.toFixed(0)} g/kWh`],
    ["Cooling demand", `${(f.coolingDemandFrac * 100).toFixed(0)}%`],
    [
      "Next booking",
      f.minutesToNextBooking != null
        ? `${f.minutesToNextBooking.toFixed(0)} min`
        : "none scheduled",
    ],
    ["Learned comfort offset", f.learnedComfortOffset.toFixed(2)],
  ];

  return (
    <div className="rounded border border-border bg-background/40 text-xs">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full items-center justify-between p-3 text-left"
      >
        <span className="text-[10px] uppercase tracking-widest text-muted-foreground">
          Input Features (what the agents saw)
        </span>
        {expanded ? (
          <ChevronDown className="h-3.5 w-3.5 text-muted-foreground" />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />
        )}
      </button>
      {expanded && (
        <div className="border-t border-border p-3">
          <div className="mono grid grid-cols-2 gap-x-4 gap-y-1.5 sm:grid-cols-3">
            {stats.map(([label, value]) => (
              <div key={label} className="flex justify-between gap-2">
                <span className="text-muted-foreground">{label}</span>
                <span className="text-foreground/90">{value}</span>
              </div>
            ))}
          </div>
          {f.memoryHint && (
            <div className="mt-2 border-t border-border pt-2 text-foreground/70">
              <span className="text-muted-foreground">Memory hint: </span>
              {f.memoryHint}
            </div>
          )}
          {f.carbonForecast3H.length > 1 && (
            <div className="mt-3">
              <div className="mb-1 text-[10px] uppercase tracking-widest text-muted-foreground">
                Carbon forecast (3h)
              </div>
              <div className="h-16">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart
                    data={f.carbonForecast3H}
                    margin={{ top: 2, right: 2, bottom: 0, left: 2 }}
                  >
                    <XAxis dataKey="t" hide />
                    <YAxis hide domain={["dataMin - 5", "dataMax + 5"]} />
                    <Tooltip
                      contentStyle={{
                        background: "var(--panel-2)",
                        border: "1px solid var(--border)",
                        fontSize: 11,
                      }}
                      formatter={(v: number) => [`${v.toFixed(0)} g/kWh`, "Carbon"]}
                    />
                    <Area
                      type="monotone"
                      dataKey="carbonGPerKwh"
                      stroke="var(--carbon)"
                      fill="var(--carbon)"
                      fillOpacity={0.15}
                      strokeWidth={1.5}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// Full pipeline: Route -> Router verdict -> Agent proposals -> Input features.
// Deliberately doesn't repeat the reasoning/safety-check block that both
// DecisionLog.tsx and LiveDecisionFeed.tsx already render themselves
// (their existing "final action" narrative), so callers compose this
// alongside their own header/reasoning section rather than this owning it.
export function DecisionPipelineDetail({ d }: { d: Decision }) {
  const hasTransparencyData =
    (d.agentProposals && d.agentProposals.length > 0) ||
    (d.deterministicProposals && d.deterministicProposals.length > 0) ||
    d.zoneFeatures;

  if (!hasTransparencyData) return null;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <RouteBadge route={d.route} />
      </div>
      <RouterMeta d={d} />
      <AgentProposalGrid d={d} />
      {d.zoneFeatures && <ZoneFeaturesPanel f={d.zoneFeatures} />}
    </div>
  );
}
