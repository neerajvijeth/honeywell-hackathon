import { useState } from "react";
import { AlertTriangle, Wrench } from "lucide-react";
import { useStore, injectFault } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export function FaultInjection() {
  const zones = useStore((s) => s.zones);
  const [zone, setZone] = useState("1");

  return (
    <section className="panel p-5">
      <SectionHeader
        title="Fault Injection"
        hint="Demo tool · simulate hardware faults"
        right={
          <span className="flex items-center gap-1 text-[10px] uppercase tracking-widest text-warn">
            <Wrench className="h-3 w-3" /> Admin
          </span>
        }
      />
      <div className="mt-3 flex items-center gap-2">
        <Select value={zone} onValueChange={setZone}>
          <SelectTrigger className="w-40 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {zones.map((z) => (
              <SelectItem key={z.id} value={String(z.id)} className="text-xs">
                Zone {z.id}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <button
          onClick={() => injectFault(parseInt(zone, 10))}
          className="flex items-center gap-1.5 rounded border border-danger/40 bg-danger/10 px-3 py-1.5 text-xs font-medium text-danger transition hover:bg-danger/20"
        >
          <AlertTriangle className="h-3.5 w-3.5" /> Simulate Sensor Fault
        </button>
      </div>
      <p className="mt-2 text-[11px] text-muted-foreground">
        Fault clears automatically after ~18s and the supervisor logs recovery.
      </p>
    </section>
  );
}
