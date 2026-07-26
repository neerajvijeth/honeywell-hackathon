import { useState } from "react";
import { Lock, Unlock, ShieldCheck } from "lucide-react";
import { Slider } from "@/components/ui/slider";
import { Badge } from "@/components/ui/badge";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { SectionHeader } from "./ZoneGrid";
import { useStore, setWeights, setMode } from "@/services/mockData";

const MODES = ["Balanced", "Comfort-First", "Max Savings", "Eco-First"] as const;

export function ConfigPanel() {
  const weights = useStore((s) => s.weights);
  const mode = useStore((s) => s.mode);
  const SAFETY_LIMITS = useStore((s) => s.safetyLimits);
  const [unlocked, setUnlocked] = useState(false);
  const [role, setRole] = useState<string>("");

  const setW = (key: keyof typeof weights, v: number) => setWeights({ [key]: v });

  return (
    <div className="flex flex-col gap-6">
      {/* Tier 1 */}
      <section className="panel p-5">
        <SectionHeader
          title="Tier 1 · Optimization Preferences"
          hint="Freely editable · steers the AI's objective"
          right={
            <Badge variant="secondary" className="text-[10px]">
              Operator
            </Badge>
          }
        />
        <div className="mt-4 grid grid-cols-2 gap-4">
          <WeightSlider
            label="Energy"
            color="var(--energy)"
            value={weights.energy}
            onChange={(v) => setW("energy", v)}
          />
          <WeightSlider
            label="Comfort"
            color="var(--comfort)"
            value={weights.comfort}
            onChange={(v) => setW("comfort", v)}
          />
          <WeightSlider
            label="Carbon"
            color="var(--carbon)"
            value={weights.carbon}
            onChange={(v) => setW("carbon", v)}
          />
          <WeightSlider
            label="Cost"
            color="var(--warn)"
            value={weights.cost}
            onChange={(v) => setW("cost", v)}
          />
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <span className="text-[10px] uppercase tracking-widest text-muted-foreground mr-1">
            Priority mode
          </span>
          {MODES.map((m) => (
            <button
              key={m}
              onClick={() => setMode(m)}
              className={`rounded-full border px-3 py-1 text-xs transition ${
                mode === m
                  ? "border-primary bg-primary/15 text-primary"
                  : "border-border text-muted-foreground hover:text-foreground"
              }`}
            >
              {m}
            </button>
          ))}
        </div>
      </section>

      {/* Tier 2 */}
      <section className="panel relative overflow-hidden p-5 border-warn/30">
        <div className="pointer-events-none absolute inset-0 grid-bg opacity-30" />
        <div className="relative">
          <SectionHeader
            title="Tier 2 · Facility Safety Limits"
            hint="Hard bounds · never overridden by AI"
            right={
              <Badge variant="outline" className="border-warn/40 text-warn gap-1 text-[10px]">
                <Lock className="h-3 w-3" /> Facility Engineer
              </Badge>
            }
          />
          <div className="mt-3 rounded border border-warn/25 bg-warn/5 p-2 text-[11px] text-warn/90">
            These limits cannot be overridden by optimization settings or AI decisions, regardless
            of priority mode.
          </div>

          <div className="mono mt-3 overflow-hidden rounded border border-border bg-background/60 text-[11px]">
            <div className="grid grid-cols-[1.4fr_repeat(5,1fr)_auto] gap-2 border-b border-border bg-background/60 px-2 py-1.5 text-[9px] uppercase tracking-widest text-muted-foreground">
              <span>Zone type</span>
              <span>T min</span>
              <span>T max</span>
              <span>H min</span>
              <span>H max</span>
              <span>CO₂</span>
              <span>Active</span>
            </div>
            {SAFETY_LIMITS.map((l) => (
              <div
                key={l.type}
                className="grid grid-cols-[1.4fr_repeat(5,1fr)_auto] items-center gap-2 border-b border-border/60 px-2 py-1.5 last:border-0"
              >
                <span className="font-sans text-foreground/90">{l.type}</span>
                <span>{l.tMin}°</span>
                <span>{l.tMax}°</span>
                <span>{l.hMin}%</span>
                <span>{l.hMax}%</span>
                <span>{l.co2}</span>
                <span className="flex items-center gap-1 text-ok">
                  <span
                    className="status-dot"
                    style={{ background: "var(--ok)", color: "var(--ok)" }}
                  />{" "}
                  ON
                </span>
              </div>
            ))}
          </div>

          <div className="mt-3 flex items-center gap-2">
            <button
              onClick={() => setUnlocked((u) => !u)}
              className={`flex items-center gap-1.5 rounded border px-3 py-1.5 text-xs transition ${
                unlocked
                  ? "border-danger/50 bg-danger/10 text-danger"
                  : "border-border text-muted-foreground hover:text-foreground"
              }`}
            >
              {unlocked ? <Unlock className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
              {unlocked ? "Locked pending role" : "Unlock to edit"}
            </button>
            {unlocked && (
              <Select value={role} onValueChange={setRole}>
                <SelectTrigger className="w-52 text-xs">
                  <SelectValue placeholder="Select role to authorize" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="operator">Operator (insufficient)</SelectItem>
                  <SelectItem value="engineer">Facility Engineer</SelectItem>
                  <SelectItem value="admin">Safety Administrator</SelectItem>
                </SelectContent>
              </Select>
            )}
            {unlocked && role && role !== "operator" && (
              <span className="flex items-center gap-1 text-[11px] text-ok">
                <ShieldCheck className="h-3.5 w-3.5" /> Edit mode granted (demo)
              </span>
            )}
            {unlocked && role === "operator" && (
              <span className="text-[11px] text-danger">
                Role insufficient — edits still blocked.
              </span>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}

function WeightSlider({
  label,
  color,
  value,
  onChange,
}: {
  label: string;
  color: string;
  value: number;
  onChange: (v: number) => void;
}) {
  return (
    <div>
      <div className="flex items-center justify-between text-xs">
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2 w-2 rounded-full" style={{ background: color }} />
          {label}
        </span>
        <span className="mono text-muted-foreground">{value}%</span>
      </div>
      <Slider
        value={[value]}
        max={100}
        step={1}
        onValueChange={(v) => onChange(v[0])}
        className="mt-2"
      />
    </div>
  );
}
