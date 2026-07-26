import { useEffect, useState } from "react";
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  Cell,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  ReferenceLine,
} from "recharts";
import { getDailySavings, type DailySavings } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";
import { Battery, Leaf, IndianRupee, ListChecks } from "lucide-react";
import type { LucideIcon } from "lucide-react";

// net_impact_kwh is signed (see backend app/routers/metrics.py:_day_savings) —
// a day where the AI used MORE energy than baseline nets negative here, not
// zero. Format explicitly so a loss reads as "-₹500", not the confusing
// "₹-500" Math.round(...).toLocaleString() would otherwise produce.
function formatInr(v: number): string {
  const sign = v < 0 ? "-" : "";
  return `${sign}₹${Math.round(Math.abs(v)).toLocaleString("en-IN")}`;
}

function StatTile({
  label,
  value,
  unit,
  icon: Icon,
  tone,
}: {
  label: string;
  value: string;
  unit?: string;
  icon: LucideIcon;
  tone: "ok" | "energy" | "carbon" | "ai" | "danger";
}) {
  const color = `var(--${tone})`;
  return (
    <div className="rounded-lg border border-border bg-panel p-4">
      <div className="flex items-center justify-between">
        <span className="text-[10px] uppercase tracking-widest text-muted-foreground">{label}</span>
        <Icon className="h-3.5 w-3.5" style={{ color }} />
      </div>
      <div className="mono mt-2 truncate text-2xl font-light">
        {value}
        {unit && <span className="ml-1 text-xs text-muted-foreground">{unit}</span>}
      </div>
    </div>
  );
}

export function DailySavingsTab() {
  const [days, setDays] = useState<DailySavings[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getDailySavings(30)
      .then((v) => {
        if (!cancelled) setDays(v);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const totalKwh = days.reduce((s, d) => s + d.kwhSaved, 0);
  const totalCost = days.reduce((s, d) => s + d.costSaved, 0);
  const totalCo2 = days.reduce((s, d) => s + d.co2Avoided, 0);
  const totalDecisions = days.reduce((s, d) => s + d.decisions, 0);

  return (
    <section className="panel flex flex-col gap-4 p-5">
      <SectionHeader
        title="Day-wise Savings"
        hint="Each simulated day resets independently — not a running total"
      />

      {loading && <p className="text-xs text-muted-foreground">Loading…</p>}
      {error && (
        <p className="text-xs text-danger">
          Could not reach the AEGIS backend — check that it's running.
        </p>
      )}

      {!loading && !error && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <StatTile
              label="Net Energy Saved"
              value={totalKwh.toFixed(1)}
              unit="kWh"
              icon={Battery}
              tone={totalKwh >= 0 ? "ok" : "danger"}
            />
            <StatTile
              label="Net Cost Saved"
              value={formatInr(totalCost)}
              icon={IndianRupee}
              tone={totalCost >= 0 ? "energy" : "danger"}
            />
            <StatTile
              label="Net CO₂ Avoided"
              value={totalCo2.toFixed(1)}
              unit="kg"
              icon={Leaf}
              tone={totalCo2 >= 0 ? "carbon" : "danger"}
            />
            <StatTile
              label="Total Decisions"
              value={totalDecisions.toString()}
              icon={ListChecks}
              tone="ai"
            />
          </div>

          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={days} margin={{ top: 6, right: 10, bottom: 0, left: -10 }}>
                <CartesianGrid stroke="var(--grid-line)" strokeDasharray="2 4" vertical={false} />
                <XAxis dataKey="date" tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} />
                <YAxis tick={{ fontSize: 10, fill: "var(--muted-foreground)" }} unit=" kWh" />
                <ReferenceLine y={0} stroke="var(--border)" />
                <Tooltip
                  contentStyle={{
                    background: "var(--panel-2)",
                    border: "1px solid var(--border)",
                    fontSize: 11,
                  }}
                  formatter={(value: number) => [
                    `${value.toFixed(1)} kWh`,
                    value >= 0 ? "Net saved" : "Net used more than baseline",
                  ]}
                />
                <Bar dataKey="kwhSaved" name="Net energy saved" radius={[4, 4, 0, 0]}>
                  {days.map((d) => (
                    <Cell key={d.date} fill={d.kwhSaved >= 0 ? "var(--ok)" : "var(--danger)"} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-border text-[10px] uppercase tracking-widest text-muted-foreground">
                  <th className="py-2 pr-4 font-normal">Date</th>
                  <th className="py-2 pr-4 font-normal">Net Energy Saved</th>
                  <th className="py-2 pr-4 font-normal">Net Cost Saved</th>
                  <th className="py-2 pr-4 font-normal">Net CO₂ Avoided</th>
                  <th className="py-2 pr-4 font-normal">Decisions</th>
                </tr>
              </thead>
              <tbody>
                {days.length === 0 && (
                  <tr>
                    <td colSpan={5} className="py-3 text-muted-foreground">
                      No decisions logged yet.
                    </td>
                  </tr>
                )}
                {[...days].reverse().map((d) => (
                  <tr key={d.date} className="mono border-b border-border/50">
                    <td className="py-2 pr-4">{d.date}</td>
                    <td className={`py-2 pr-4 ${d.kwhSaved < 0 ? "text-danger" : ""}`}>
                      {d.kwhSaved.toFixed(1)} kWh
                    </td>
                    <td className={`py-2 pr-4 ${d.costSaved < 0 ? "text-danger" : ""}`}>
                      {formatInr(d.costSaved)}
                    </td>
                    <td className={`py-2 pr-4 ${d.co2Avoided < 0 ? "text-danger" : ""}`}>
                      {d.co2Avoided.toFixed(1)} kg
                    </td>
                    <td className="py-2 pr-4">{d.decisions}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
