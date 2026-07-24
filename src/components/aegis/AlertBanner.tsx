import { CloudSun, X } from "lucide-react";
import { useStore, dismissAlert } from "@/services/mockData";

export function AlertBanner() {
  const alert = useStore((s) => s.alert);
  if (!alert) return null;
  return (
    <div className="flex items-center gap-3 rounded-lg border border-warn/40 bg-warn/10 px-4 py-2.5 text-sm">
      <div className="flex h-8 w-8 items-center justify-center rounded bg-warn/20">
        <CloudSun className="h-4 w-4 text-warn" />
      </div>
      <div className="flex-1">
        <div className="text-[10px] uppercase tracking-widest text-warn">Predictive Alert</div>
        <div className="text-foreground/90">{alert.text}</div>
      </div>
      <button
        onClick={dismissAlert}
        className="rounded p-1 text-muted-foreground hover:bg-warn/10 hover:text-foreground"
        aria-label="Dismiss"
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  );
}
