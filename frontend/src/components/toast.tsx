import { CircleAlert, CircleCheck, Info, X } from "lucide-react";
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { errorMessage } from "../api/client";

type Kind = "success" | "error" | "info";
interface Toast { id: number; kind: Kind; title: string; body?: string; href?: string }
interface Api {
  push: (t: Omit<Toast, "id">) => void;
  success: (title: string, body?: string) => void;
  error: (title: string, e?: unknown) => void;
}
const Ctx = createContext<Api | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const seq = useRef(0);
  const dismiss = useCallback((id: number) => setItems((x) => x.filter((t) => t.id !== id)), []);
  const push = useCallback((t: Omit<Toast, "id">) => {
    const id = ++seq.current;
    setItems((x) => [...x.slice(-3), { ...t, id }]);
    window.setTimeout(() => dismiss(id), t.kind === "error" ? 9000 : 5000);
  }, [dismiss]);
  const api = useMemo<Api>(() => ({
    push,
    success: (title, body) => push({ kind: "success", title, body }),
    error: (title, e) => push({ kind: "error", title, body: e === undefined ? undefined : errorMessage(e) }),
  }), [push]);
  return (
    <Ctx.Provider value={api}>
      {children}
      <div aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-50 flex w-[min(24rem,calc(100vw-2rem))] flex-col gap-2">
        {items.map((t) => (
          <div key={t.id} role={t.kind === "error" ? "alert" : "status"}
            className="animate-in pointer-events-auto flex items-start gap-2.5 rounded-lg border border-line bg-raised p-3 shadow-card">
            {t.kind === "success" ? <CircleCheck className="mt-0.5 size-4 shrink-0 text-good" aria-hidden />
              : t.kind === "error" ? <CircleAlert className="mt-0.5 size-4 shrink-0 text-critical" aria-hidden />
              : <Info className="mt-0.5 size-4 shrink-0 text-accent" aria-hidden />}
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium text-ink">{t.title}</p>
              {t.body && <p className="mt-0.5 break-words text-xs text-ink-2">{t.body}</p>}
              {t.href && <a href={t.href} className="mt-1 inline-block text-xs font-medium text-accent-ink hover:underline">Open</a>}
            </div>
            <button type="button" aria-label="Dismiss" onClick={() => dismiss(t.id)} className="rounded p-0.5 text-ink-3 hover:text-ink"><X className="size-3.5" /></button>
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}

export function useToast(): Api {
  const v = useContext(Ctx);
  if (!v) throw new Error("useToast outside ToastProvider");
  return v;
}
