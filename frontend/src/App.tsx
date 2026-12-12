import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { CreateExperimentPage } from "./pages/CreateExperimentPage";
import { ExperimentDetailPage } from "./pages/ExperimentDetailPage";
import { ExperimentsPage } from "./pages/ExperimentsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { ReconciliationPage } from "./pages/ReconciliationPage";
import { RunInspectionPage } from "./pages/RunInspectionPage";
import { RunsPage } from "./pages/RunsPage";
import { SimulatorPage } from "./pages/SimulatorPage";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 5000,
      refetchOnWindowFocus: false,
    },
  },
});

function DeferredSection({
  title,
  description,
}: {
  title: string;
  description: string;
}) {
  return (
    <div className="border border-[#1b2029] bg-[#0e1116] rounded p-5 space-y-2">
      <h1 className="text-base font-semibold text-slate-100">{title}</h1>
      <p className="text-xs text-slate-400">{description}</p>
      <p className="text-[11px] font-mono text-slate-500">
        Scheduled for the next frontend productization milestone.
      </p>
    </div>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route element={<Layout />}>
            <Route path="/" element={<OverviewPage />} />
            <Route path="/experiments" element={<ExperimentsPage />} />
            <Route path="/experiments/new" element={<CreateExperimentPage />} />
            <Route
              path="/experiments/:experimentId"
              element={<ExperimentDetailPage />}
            />
            <Route path="/runs" element={<RunsPage />} />
            <Route path="/runs/:runId" element={<RunInspectionPage />} />
            <Route path="/reconciliation" element={<ReconciliationPage />} />
            <Route
              path="/decisions"
              element={
                <DeferredSection
                  title="Operator Decisions"
                  description="Open any run in the Run Inspector to view, create, or revoke operator decisions for its effects."
                />
              }
            />
            <Route path="/simulator" element={<SimulatorPage />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
