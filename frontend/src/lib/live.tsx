import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { API } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { useToast } from "../components/toast";

export type LiveState = "off" | "connecting" | "live" | "reconnecting";
interface IncidentEvent { id: string; reference: string; status: string; severity: string; title: string; version: number; updated_at: string }

const Ctx = createContext<LiveState>("off");
export const useLiveState = () => useContext(Ctx);

/** Server-sent events from /stream: incident changes refresh the affected queries at once. */
export function LiveProvider({ children }: { children: ReactNode }) {
  const { me, can } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [state, setState] = useState<LiveState>("off");
  const seen = useRef(new Map<string, number>());
  const enabled = !!me && can("incident.read");

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") { setState("off"); return; }
    setState("connecting");
    const es = new EventSource(`${API}/stream`);
    let refresh: number | undefined;
    es.onopen = () => setState("live");
    es.onerror = () => setState(es.readyState === EventSource.CLOSED ? "off" : "reconnecting");
    es.addEventListener("incident", (ev) => {
      let inc: IncidentEvent;
      try { inc = JSON.parse((ev as MessageEvent<string>).data) as IncidentEvent; } catch { return; }
      const before = seen.current.get(inc.id);
      seen.current.set(inc.id, inc.version);
      if (before === undefined && inc.version === 1 && (inc.severity === "critical" || inc.severity === "high"))
        toast.push({ kind: "info", title: `New ${inc.severity} incident ${inc.reference}`, body: inc.title, href: `/incidents/${inc.id}` });
      // Coalesce bursts: one refresh per second at most.
      window.clearTimeout(refresh);
      refresh = window.setTimeout(() => {
        void qc.invalidateQueries({ queryKey: ["incidents"] });
        void qc.invalidateQueries({ queryKey: ["incident", inc.id] });
        void qc.invalidateQueries({ queryKey: ["dashboard"] });
      }, 1000);
    });
    es.addEventListener("session_expired", () => { es.close(); setState("off"); void qc.invalidateQueries({ queryKey: ["me"] }); });
    return () => { window.clearTimeout(refresh); es.close(); };
  }, [enabled, qc, toast]);

  return <Ctx.Provider value={state}>{children}</Ctx.Provider>;
}
