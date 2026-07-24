import { createFileRoute } from "@tanstack/react-router";
import { useStartSimulation } from "@/services/mockData";
import { HeaderBar } from "@/components/aegis/HeaderBar";
import { ZoneGrid } from "@/components/aegis/ZoneGrid";
import { ReasoningFeed } from "@/components/aegis/ReasoningFeed";
import { DecisionLog } from "@/components/aegis/DecisionLog";
import { NearMissLedger } from "@/components/aegis/NearMissLedger";
import { ComparisonChart } from "@/components/aegis/ComparisonChart";
import { AlertBanner } from "@/components/aegis/AlertBanner";
import { CommandBar } from "@/components/aegis/CommandBar";
import { FaultInjection } from "@/components/aegis/FaultInjection";
import { MetricsSummary } from "@/components/aegis/MetricsSummary";
import { ConfigPanel } from "@/components/aegis/ConfigPanel";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "AEGIS · Autonomous Energy Governance & Intelligence" },
      { name: "description", content: "AEGIS — AI-powered autonomous building energy management dashboard with multi-agent optimization, live safety validation, and mission-control telemetry." },
      { property: "og:title", content: "AEGIS · Autonomous Building Energy Management" },
      { property: "og:description", content: "Mission control for a self-optimizing building: agents propose, safety validates, AEGIS executes." },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary_large_image" },
    ],
  }),
  component: Dashboard,
});

function Dashboard() {
  useStartSimulation();
  return (
    <div className="min-h-screen text-foreground">
      <div className="pointer-events-none fixed inset-0 grid-bg opacity-40" />
      <div className="relative">
        <HeaderBar />
        <main className="mx-auto max-w-[1600px] space-y-4 px-6 py-6">
          <AlertBanner />
          <MetricsSummary />

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
            <div className="xl:col-span-2">
              <ZoneGrid />
            </div>
            <ReasoningFeed />
          </div>

          <ComparisonChart />

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
            <div className="xl:col-span-2">
              <DecisionLog />
            </div>
            <NearMissLedger />
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <div className="lg:col-span-2">
              <CommandBar />
            </div>
            <FaultInjection />
          </div>

          <ConfigPanel />

          <footer className="pt-4 pb-8 text-center text-[10px] uppercase tracking-widest text-muted-foreground">
            AEGIS · Demo build · Mock telemetry · Safety layer visible at all times
          </footer>
        </main>
      </div>
    </div>
  );
}
