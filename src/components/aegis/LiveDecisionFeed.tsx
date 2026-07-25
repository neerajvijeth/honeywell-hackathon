import { useMemo, useState } from "react";
import { ChevronRight, CheckCircle2, XCircle } from "lucide-react";
import { useStore, formatSimTime, focusZone, type Decision } from "@/services/mockData";
import { SectionHeader } from "./ZoneGrid";
import { RouteBadge, DecisionPipelineDetail } from "./DecisionPipeline";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";

// Live, real-time complement to the historical Decision Log: every decision
// the control loop resolves arrives here immediately over the "decision" WS
// message (see mockData.ts's connectWebSocket), full detail included — no
// click-to-fetch step, since the whole payload is already pushed.
export function LiveDecisionFeed() {
  const zones = useStore((s) => s.zones);
  const allLiveDecisions = useStore((s) => s.liveDecisions);
  const focusId = focusZone(zones)?.id;
  const liveDecisions = useMemo(
    () => allLiveDecisions.filter((d) => d.zoneId === focusId),
    [allLiveDecisions, focusId],
  );
  const [open, setOpen] = useState<Decision | null>(null);

  return (
    <section className="panel flex flex-col p-5">
      <SectionHeader
        title="Live Decision Feed"
        hint="Every resolved decision, in real time · click a row to see the full agent pipeline"
      />
      <div className="mt-3 flex-1 overflow-y-auto" style={{ maxHeight: 480 }}>
        {liveDecisions.length === 0 && (
          <div className="p-3 text-sm text-muted-foreground">
            Waiting for the next decision tick…
          </div>
        )}
        <div className="flex flex-col gap-2">
          {liveDecisions.map((d) => (
            <button
              key={d.id}
              type="button"
              onClick={() => setOpen(d)}
              className="flex w-full items-center gap-2 rounded border border-border bg-background/40 p-3 text-left transition-colors hover:bg-accent/30"
            >
              <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="mono text-[11px] text-muted-foreground">
                    {formatSimTime(d.t)}
                  </span>
                  <span className="text-xs font-medium">{d.zoneName}</span>
                  <RouteBadge route={d.route} />
                  {d.status === "Executed" ? (
                    <Badge variant="outline" className="border-ok/40 text-ok gap-1 text-[10px]">
                      <CheckCircle2 className="h-2.5 w-2.5" /> Executed
                    </Badge>
                  ) : (
                    <Badge
                      variant="outline"
                      className="border-danger/40 text-danger gap-1 text-[10px]"
                    >
                      <XCircle className="h-2.5 w-2.5" /> Blocked
                    </Badge>
                  )}
                </div>
                <div className="mt-1 truncate text-xs text-foreground/80">{d.decision}</div>
              </div>
              <span className="mono shrink-0 text-xs text-muted-foreground">
                {d.netImpactKwh === 0
                  ? "—"
                  : `${d.netImpactKwh > 0 ? "+" : ""}${d.netImpactKwh.toFixed(2)} kWh`}
              </span>
            </button>
          ))}
        </div>
      </div>

      <Dialog open={!!open} onOpenChange={(v) => !v && setOpen(null)}>
        <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
          {open && (
            <>
              <DialogHeader>
                <DialogTitle className="flex items-center gap-2">
                  {open.status === "Executed" ? (
                    <CheckCircle2 className="h-4 w-4 text-ok" />
                  ) : (
                    <XCircle className="h-4 w-4 text-danger" />
                  )}
                  {open.decision} · {open.zoneName}
                </DialogTitle>
              </DialogHeader>
              <ExpandedDecision d={open} />
            </>
          )}
        </DialogContent>
      </Dialog>
    </section>
  );
}

function ExpandedDecision({ d }: { d: Decision }) {
  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-foreground/90">{d.reasoning}</p>
      <div className="flex items-center gap-2 text-xs">
        <span className="text-muted-foreground">Safety check:</span>
        <span className={d.status === "Executed" ? "text-ok" : "text-danger"}>{d.safetyCheck}</span>
      </div>
      <DecisionPipelineDetail d={d} />
    </div>
  );
}
