import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  Database,
  FlaskConical,
  GitCompare,
  LayoutDashboard,
  PlayCircle,
  PlusCircle,
  ShieldCheck,
} from "lucide-react";
import { Link, NavLink, Outlet } from "react-router-dom";
import { api } from "../api/client";

export function Layout() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.getHealth,
    refetchInterval: 15000,
    retry: 1,
  });

  const navClass = ({ isActive }: { isActive: boolean }) =>
    `flex items-center gap-2.5 px-3 py-1.5 text-xs rounded transition-colors ${
      isActive
        ? "bg-blue-500/10 text-blue-400 font-medium border border-blue-500/30"
        : "text-slate-400 hover:text-slate-200 hover:bg-[#14171d] border border-transparent"
    }`;

  return (
    <div className="min-h-screen flex bg-[#090b0f] text-slate-200">
      <aside className="w-56 shrink-0 border-r border-[#1b2029] bg-[#0e1116] flex flex-col">
        <div className="px-4 py-3.5 border-b border-[#1b2029]">
          <Link to="/" className="flex items-center gap-2">
            <Activity className="w-4 h-4 text-blue-400" />
            <span className="font-mono text-sm font-semibold tracking-tight text-slate-100">
              FORGE
            </span>
            <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-[#181d26] text-slate-400 border border-[#252c38]">
              Alpha 2.4
            </span>
          </Link>
          <p className="text-[11px] text-slate-500 mt-1">
            Execution &amp; Side-Effect Reliability
          </p>
        </div>

        <nav className="p-2.5 space-y-1 flex-1">
          <div className="px-2 py-1 text-[10px] font-mono uppercase tracking-wider text-slate-500">
            Workspace
          </div>
          <NavLink to="/" end className={navClass}>
            <LayoutDashboard className="w-3.5 h-3.5" />
            Overview
          </NavLink>
          <NavLink to="/experiments" end className={navClass}>
            <FlaskConical className="w-3.5 h-3.5" />
            Experiments
          </NavLink>
          <NavLink to="/runs" className={navClass}>
            <PlayCircle className="w-3.5 h-3.5" />
            Runs
          </NavLink>
          <NavLink to="/experiments/new" className={navClass}>
            <PlusCircle className="w-3.5 h-3.5" />
            New Experiment
          </NavLink>

          <div className="px-2 pt-3 pb-1 text-[10px] font-mono uppercase tracking-wider text-slate-500">
            Inspection
          </div>
          <NavLink to="/reconciliation" className={navClass}>
            <GitCompare className="w-3.5 h-3.5" />
            Reconciliation
          </NavLink>
          <NavLink to="/decisions" className={navClass}>
            <ShieldCheck className="w-3.5 h-3.5" />
            Operator Decisions
          </NavLink>
          <NavLink to="/simulator" className={navClass}>
            <Database className="w-3.5 h-3.5" />
            Simulator
          </NavLink>
        </nav>

        <div className="p-3 border-t border-[#1b2029] text-xs">
          <div className="flex items-center justify-between">
            <span className="text-slate-500">Backend API</span>
            {health.isLoading ? (
              <span className="font-mono text-slate-400">checking...</span>
            ) : health.isError ? (
              <span className="font-mono text-rose-400">disconnected</span>
            ) : (
              <span className="font-mono text-emerald-400">
                {health.data?.status ?? "ok"}
              </span>
            )}
          </div>
          <div className="text-[11px] text-slate-500 mt-1 font-mono">
            Single-worker Alpha
          </div>
        </div>
      </aside>

      <main className="flex-1 min-w-0">
        <div className="max-w-7xl mx-auto px-6 py-5">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
