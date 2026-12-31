import {
  Activity, Bot, FileText, HeartPulse, LayoutDashboard, LogOut, Menu, Moon, Radar, ScrollText, Server, Settings, ShieldCheck, Siren, Sun, X,
} from "lucide-react";
import { useEffect, useState, type ComponentType } from "react";
import { NavLink, Outlet, useLocation } from "react-router";
import { useAuth } from "../auth/AuthContext";
import { person, title } from "../lib/format";
import { useLiveState } from "../lib/live";
import { useToast } from "./toast";
import { cx, DemoBadge, IconButton } from "./ui";

interface Item { to: string; label: string; icon: ComponentType<{ className?: string }>; permission: string[] }
export const NAV: { group: string; items: Item[] }[] = [
  { group: "Monitor", items: [
    { to: "/", label: "SOC overview", icon: LayoutDashboard, permission: ["dashboard.read"] },
    { to: "/events", label: "Live events", icon: Activity, permission: ["event.read"] },
    { to: "/detections", label: "Threat detection", icon: Radar, permission: ["detection.read"] },
  ] },
  { group: "Respond", items: [
    { to: "/incidents", label: "Incidents", icon: Siren, permission: ["incident.read"] },
    { to: "/investigations", label: "AI investigations", icon: Bot, permission: ["ai.read"] },
    { to: "/reports", label: "Reports", icon: FileText, permission: ["report.read"] },
  ] },
  { group: "Platform", items: [
    { to: "/inventory", label: "Firewalls and sites", icon: Server, permission: ["inventory.read"] },
    { to: "/health", label: "Platform health", icon: HeartPulse, permission: ["dashboard.read"] },
    { to: "/audit", label: "Audit trail", icon: ScrollText, permission: ["audit.read"] },
    { to: "/admin", label: "Administration", icon: Settings, permission: ["admin.users", "admin.config"] },
  ] },
];

export function useTheme() {
  const [theme, setTheme] = useState<"light" | "dark">(() => (document.documentElement.dataset.theme === "dark" ? "dark" : "light"));
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("soc.theme", theme); } catch { /* private mode */ }
  }, [theme]);
  return { theme, toggle: () => setTheme((t) => (t === "dark" ? "light" : "dark")) };
}

function LiveDot() {
  const state = useLiveState();
  if (state === "off") return null;
  const live = state === "live";
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-line px-2 py-1 text-xs text-ink-2" title="Incident changes arrive over a live connection">
      <span className={cx("size-1.5 rounded-full", live ? "bg-good" : "pulse bg-warning")} aria-hidden />
      {live ? "Live" : state === "connecting" ? "Connecting" : "Reconnecting"}
    </span>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { can } = useAuth();
  return (
    <nav aria-label="Main" className="scroll-thin flex h-full flex-col overflow-y-auto px-3 py-4">
      <div className="mb-5 flex items-center gap-2.5 px-2">
        <span className="flex size-8 items-center justify-center rounded-lg bg-accent text-on-accent"><ShieldCheck className="size-4.5" aria-hidden /></span>
        <div className="leading-tight">
          <p className="text-sm font-semibold text-ink">FortiAnalyzer SOC</p>
          <p className="text-[11px] text-ink-3">Security operations</p>
        </div>
      </div>
      {NAV.map((g) => {
        const items = g.items.filter((i) => can(...i.permission));
        if (!items.length) return null;
        return (
          <div key={g.group} className="mb-4">
            <p className="mb-1 px-2 text-[11px] font-semibold uppercase tracking-wider text-ink-3">{g.group}</p>
            {items.map((i) => (
              <NavLink key={i.to} to={i.to} end={i.to === "/"} onClick={onNavigate}
                className={({ isActive }) => cx("mb-0.5 flex items-center gap-2.5 rounded-md px-2 py-1.5 text-sm transition",
                  isActive ? "bg-accent-wash font-medium text-ink" : "text-ink-2 hover:bg-sunken hover:text-ink")}>
                <i.icon className="size-4 shrink-0" aria-hidden />{i.label}
              </NavLink>
            ))}
          </div>
        );
      })}
    </nav>
  );
}

export function Shell() {
  const { me, logout } = useAuth();
  const { theme, toggle } = useTheme();
  const toast = useToast();
  const [menu, setMenu] = useState(false);
  const loc = useLocation();
  useEffect(() => setMenu(false), [loc.pathname]);

  return (
    <div className="flex h-full">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">Skip to content</a>
      <aside className="hidden w-60 shrink-0 border-r border-line bg-surface lg:block"><Sidebar /></aside>
      {menu && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <button type="button" aria-label="Close menu" className="absolute inset-0 bg-black/50" onClick={() => setMenu(false)} />
          <aside className="animate-in relative h-full w-64 border-r border-line bg-surface">
            <IconButton label="Close menu" className="absolute right-2 top-3" onClick={() => setMenu(false)}><X className="size-4" /></IconButton>
            <Sidebar onNavigate={() => setMenu(false)} />
          </aside>
        </div>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-line bg-surface px-4">
          <div className="flex items-center gap-2">
            <IconButton label="Open menu" className="lg:hidden" onClick={() => setMenu(true)}><Menu className="size-4" /></IconButton>
            <LiveDot />
            {me?.demo_data && <span title="Synthetic records for development. Not production data."><DemoBadge /></span>}
          </div>
          <div className="flex items-center gap-1.5">
            <IconButton label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"} onClick={toggle}>
              {theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
            </IconButton>
            <div className="hidden text-right leading-tight sm:block">
              <p className="max-w-48 truncate text-sm font-medium text-ink">{person(me)}</p>
              <p className="text-[11px] text-ink-3">{me?.roles.length ? me.roles.map((r) => title(r.replace(/^soc_/, ""))).join(", ") : "No role assigned"}</p>
            </div>
            <IconButton label="Sign out" onClick={() => { logout().catch((e) => toast.error("Sign-out failed", e)); }}><LogOut className="size-4" /></IconButton>
          </div>
        </header>
        <main id="main" tabIndex={-1} className="scroll-thin min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          <div className="mx-auto max-w-[1500px]"><Outlet /></div>
        </main>
      </div>
    </div>
  );
}
