import { createFileRoute } from "@tanstack/react-router";
import { useStartSimulation } from "@/services/mockData";
import { HeaderBar } from "@/components/aegis/HeaderBar";
import { ZoneGrid } from "@/components/aegis/ZoneGrid";
import { ReasoningFeed } from "@/components/aegis/ReasoningFeed";
import { LiveDecisionFeed } from "@/components/aegis/LiveDecisionFeed";
import { DecisionLog } from "@/components/aegis/DecisionLog";
import { NearMissLedger } from "@/components/aegis/NearMissLedger";
import { ComparisonChart } from "@/components/aegis/ComparisonChart";
import { AlertBanner } from "@/components/aegis/AlertBanner";
import { ChatWidget } from "@/components/aegis/ChatWidget";
import { FaultInjection } from "@/components/aegis/FaultInjection";
import { MetricsSummary } from "@/components/aegis/MetricsSummary";
import { ConfigPanel } from "@/components/aegis/ConfigPanel";
import { DailySavingsTab } from "@/components/aegis/DailySavingsTab";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "AEGIS · Autonomous Energy Governance & Intelligence" },
      {
        name: "description",
        content:
          "AEGIS — AI-powered autonomous building energy management dashboard with multi-agent optimization, live safety validation, and mission-control telemetry.",
      },
      { property: "og:title", content: "AEGIS · Autonomous Building Energy Management" },
      {
        property: "og:description",
        content:
          "Mission control for a self-optimizing building: agents propose, safety validates, AEGIS executes.",
      },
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
        <main className="mx-auto flex max-w-[1100px] flex-col gap-6 px-6 py-8">
          <AlertBanner />

          <Tabs defaultValue="live" className="flex flex-col gap-6">
            <TabsList className="self-start">
              <TabsTrigger value="live">Live</TabsTrigger>
              <TabsTrigger value="savings">Day-wise Savings</TabsTrigger>
            </TabsList>

            <TabsContent value="live" className="mt-0 flex flex-col gap-6">
              <MetricsSummary />
              <ZoneGrid />
              <ReasoningFeed />
              <LiveDecisionFeed />
              <ComparisonChart />
              <DecisionLog />
              <NearMissLedger />
              <FaultInjection />
              <ConfigPanel />
            </TabsContent>

            <TabsContent value="savings" className="mt-0">
              <DailySavingsTab />
            </TabsContent>
          </Tabs>

          <footer className="pt-4 pb-8 text-center text-[10px] uppercase tracking-widest text-muted-foreground">
            AEGIS · Demo build · Mock telemetry · Safety layer visible at all times
          </footer>
        </main>
      </div>
      <ChatWidget />
    </div>
  );
}
