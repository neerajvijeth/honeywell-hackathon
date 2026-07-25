import { useMemo, useState } from "react";
import { useStore, formatSimTime, focusZone, type Decision } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";
import { DecisionPipelineDetail } from "./DecisionPipeline";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, Legend } from "recharts";
import { ShieldAlert, CheckCircle2, XCircle } from "lucide-react";

export function DecisionLog() {
  const zones = useStore((s) => s.zones);
  const allDecisions = useStore((s) => s.decisions);
  const focusId = focusZone(zones)?.id;
  const decisions = useMemo(
    () => allDecisions.filter((d) => d.zoneId === focusId),
    [allDecisions, focusId],
  );
  const [open, setOpen] = useState<Decision | null>(null);

  return (
    <section className="panel p-5">
      <SectionHeader
        title="Decision Log"
        hint="Persistent record of AI actions for this room · times are simulated-clock, not wall-clock"
      />
      <div className="mt-3 overflow-hidden rounded border border-border">
        <table className="w-full text-sm">
          <thead className="bg-background/60 text-[10px] uppercase tracking-widest text-muted-foreground">
            <tr>
              <th className="px-3 py-2 text-left font-medium">Time</th>
              <th className="px-3 py-2 text-left font-medium">Decision</th>
              <th className="px-3 py-2 text-left font-medium">Status</th>
              <th className="px-3 py-2 text-right font-medium">Net Impact</th>
            </tr>
          </thead>
          <tbody>
            {decisions.map((d) => (
              <tr
                key={d.id}
                onClick={() => setOpen(d)}
                className="cursor-pointer border-t border-border transition-colors hover:bg-accent/30"
              >
                <td className="mono whitespace-nowrap px-3 py-2 text-xs text-muted-foreground">
                  {formatSimTime(d.t)}
                </td>
                <td className="px-3 py-2 text-xs">{d.decision}</td>
                <td className="px-3 py-2">
                  {d.status === "Executed" ? (
                    <Badge variant="outline" className="border-ok/40 text-ok gap-1">
                      <CheckCircle2 className="h-3 w-3" /> Executed
                    </Badge>
                  ) : (
                    <Badge variant="outline" className="border-danger/40 text-danger gap-1">
                      <XCircle className="h-3 w-3" /> Blocked
                    </Badge>
                  )}
                </td>
                <td className="mono px-3 py-2 text-right text-xs">
                  {d.netImpactKwh === 0
                    ? "—"
                    : `${d.netImpactKwh > 0 ? "+" : ""}${d.netImpactKwh.toFixed(2)} kWh`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Dialog open={!!open} onOpenChange={(v) => !v && setOpen(null)}>
        <DialogContent className="max-w-4xl max-h-[85vh] overflow-y-auto">
          {open && <DecisionDetail d={open} />}
        </DialogContent>
      </Dialog>
    </section>
  );
}

function DecisionDetail({ d }: { d: Decision }) {
  const merged = d.baseline.map((b, i) => ({
    i,
    baselineEnergy: b.energy,
    aiEnergy: d.actual[i].energy,
    baselinePmv: b.pmv,
    aiPmv: d.actual[i].pmv,
    baselineCarbon: b.carbon,
    aiCarbon: d.actual[i].carbon,
  }));

  return (
    <>
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          {d.status === "Blocked" ? (
            <ShieldAlert className="h-4 w-4 text-danger" />
          ) : (
            <CheckCircle2 className="h-4 w-4 text-ok" />
          )}
          {d.decision} · {d.zoneName}
        </DialogTitle>
      </DialogHeader>

      <div className="grid grid-cols-2 gap-3">
        <ComparisonPane
          title="Without AI (baseline)"
          tone="baseline"
          data={merged}
          keyEnergy="baselineEnergy"
          keyPmv="baselinePmv"
          keyCarbon="baselineCarbon"
        />
        <ComparisonPane
          title="With AI (actual)"
          tone="ai"
          data={merged}
          keyEnergy="aiEnergy"
          keyPmv="aiPmv"
          keyCarbon="aiCarbon"
        />
      </div>

      <div className="rounded border border-border bg-background/40 p-3 text-sm">
        <div className="text-[10px] uppercase tracking-widest text-muted-foreground mb-1">
          Reasoning
        </div>
        <p className="text-foreground/90">{d.reasoning}</p>
        <div className="mt-2 flex flex-wrap gap-1.5">
          {d.agents.map((a) => (
            <Badge key={a} variant="secondary" className="text-[10px]">
              {a}
            </Badge>
          ))}
        </div>
        <div className="mt-3 flex items-center gap-2 text-xs">
          <span className="text-muted-foreground">Safety check:</span>
          <span className={d.status === "Executed" ? "text-ok" : "text-danger"}>
            {d.safetyCheck}
          </span>
        </div>
      </div>

      <DecisionPipelineDetail d={d} />

      {d.status === "Blocked" && (
        <div className="rounded border border-danger/40 bg-danger/5 p-3 text-sm">
          <div className="text-[10px] uppercase tracking-widest text-danger mb-1">
            Blocked · Safety Fallback
          </div>
          <div className="grid grid-cols-3 gap-3 text-xs">
            <div>
              <div className="text-muted-foreground">Rule triggered</div>
              <div className="mt-1">{d.blockedRule}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Fallback executed</div>
              <div className="mt-1">{d.fallback}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Cost of being safe</div>
              <div className="mono mt-1">{d.missedSavingsKwh?.toFixed(2)} kWh not saved</div>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

type MergedRow = {
  i: number;
  baselineEnergy: number;
  aiEnergy: number;
  baselinePmv: number;
  aiPmv: number;
  baselineCarbon: number;
  aiCarbon: number;
};

function ComparisonPane({
  title,
  tone,
  data,
  keyEnergy,
  keyPmv,
  keyCarbon,
}: {
  title: string;
  tone: "baseline" | "ai";
  data: MergedRow[];
  keyEnergy: "baselineEnergy" | "aiEnergy";
  keyPmv: "baselinePmv" | "aiPmv";
  keyCarbon: "baselineCarbon" | "aiCarbon";
}) {
  const color = tone === "ai" ? "var(--ai)" : "var(--muted-foreground)";
  return (
    <div className="rounded border border-border bg-background/40 p-3">
      <div className="text-[10px] uppercase tracking-widest text-muted-foreground mb-2">
        {title}
      </div>
      <div className="h-40">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
            <XAxis dataKey="i" hide />
            <YAxis tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} />
            <Tooltip
              contentStyle={{
                background: "var(--panel-2)",
                border: "1px solid var(--border)",
                fontSize: 11,
              }}
            />
            <Legend wrapperStyle={{ fontSize: 10 }} />
            <Line
              type="monotone"
              dataKey={keyEnergy}
              name="Energy kWh"
              stroke={color}
              strokeWidth={1.5}
              dot={false}
            />
            <Line
              type="monotone"
              dataKey={keyCarbon}
              name="Carbon"
              stroke="var(--carbon)"
              strokeWidth={1}
              dot={false}
              strokeDasharray="4 3"
            />
            <Line
              type="monotone"
              dataKey={keyPmv}
              name="PMV"
              stroke="var(--warn)"
              strokeWidth={1}
              dot={false}
              strokeDasharray="2 3"
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
