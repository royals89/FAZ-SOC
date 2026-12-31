import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bookmark, CalendarClock, Check, ChevronDown, Search, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "../api/client";
import type { SavedView } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { PRESETS, resolveRange, toLocalInput, type Range } from "../lib/time";
import { useToast } from "./toast";
import { Button, cx, Input } from "./ui";

function usePopover() {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  return { open, setOpen, ref };
}
const panel = "animate-in absolute z-30 mt-1 min-w-60 rounded-lg border border-line bg-raised p-1 shadow-card";

/** One row of filters above the content it scopes. */
export function FilterBar({ children, onReset, active }: { children: ReactNode; onReset?: () => void; active?: number }) {
  return (
    <div className="mb-3 flex flex-wrap items-end gap-2">
      {children}
      {onReset && !!active && <Button variant="ghost" onClick={onReset}><X className="size-3.5" />Clear filters</Button>}
    </div>
  );
}

export function SearchInput({ value, onChange, placeholder, label, className }: { value: string; onChange: (v: string) => void; placeholder: string; label: string; className?: string }) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  return (
    <form role="search" className={cx("relative", className ?? "w-64")} onSubmit={(e) => { e.preventDefault(); onChange(draft.trim()); }}>
      <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-ink-3" aria-hidden />
      <Input aria-label={label} value={draft} placeholder={placeholder} className="pl-8"
        onChange={(e) => setDraft(e.target.value)} onBlur={() => draft.trim() !== value && onChange(draft.trim())} />
    </form>
  );
}

export function TimeRange({ value, onChange, fallback, maxDays, presets = PRESETS.map((p) => p.key) }: { value: Range; onChange: (r: Range) => void; fallback: string; maxDays?: number; presets?: string[] }) {
  const { open, setOpen, ref } = usePopover();
  const resolved = resolveRange(value, fallback);
  const custom = !!(value.from && value.to);
  const [from, setFrom] = useState(toLocalInput(resolved.start));
  const [to, setTo] = useState(toLocalInput(resolved.end));
  const span = (new Date(to).getTime() - new Date(from).getTime()) / 86400000;
  const invalid = !(span > 0) ? "End must be after start" : maxDays && span > maxDays ? `At most ${maxDays} days` : null;
  return (
    <div ref={ref} className="relative">
      <Button aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(!open)}>
        <CalendarClock className="size-4 text-ink-2" />{resolved.label}<ChevronDown className="size-3.5 text-ink-3" />
      </Button>
      {open && (
        <div role="dialog" aria-label="Time range" className={cx(panel, "w-64")}>
          {PRESETS.filter((p) => presets.includes(p.key)).map((p) => {
            const selected = !custom && (value.preset ?? fallback) === p.key;
            return (
              <button key={p.key} type="button" onClick={() => { onChange({ preset: p.key }); setOpen(false); }}
                className="flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-sm text-ink hover:bg-sunken">
                {p.label}{selected && <Check className="size-4" strokeWidth={3} aria-label="selected" />}
              </button>
            );
          })}
          <div className="mt-1 border-t border-line p-2">
            <p className="mb-1.5 flex items-center justify-between text-xs font-medium text-ink-2">Custom range{custom && <Check className="size-4 text-ink" strokeWidth={3} aria-label="selected" />}</p>
            <label className="mb-1 block text-xs text-ink-3">From<Input type="datetime-local" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
            <label className="block text-xs text-ink-3">To<Input type="datetime-local" value={to} onChange={(e) => setTo(e.target.value)} /></label>
            {invalid && <p className="mt-1 text-xs text-critical">{invalid}</p>}
            <Button size="sm" variant="primary" className="mt-2 w-full" disabled={!!invalid}
              onClick={() => { onChange({ from: new Date(from).toISOString(), to: new Date(to).toISOString() }); setOpen(false); }}>Apply</Button>
          </div>
        </div>
      )}
    </div>
  );
}

/** Named filter sets, private to the signed-in user and stored by the API. */
export function SavedViews({ page, current, onApply }: { page: string; current: Record<string, string>; onApply: (params: SavedView["params"]) => void }) {
  const { open, setOpen, ref } = usePopover();
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const allowed = can("view.save");      // read-only roles cannot store views, so they have none to open
  const views = useQuery({ queryKey: ["views", page], queryFn: () => api<SavedView[]>("/views", { params: { page } }), enabled: allowed });
  const params = Object.fromEntries(Object.entries(current).filter(([, v]) => v !== ""));
  const save = useMutation({
    mutationFn: () => api<SavedView>("/views", { method: "POST", body: { page, name: name.trim(), params } }),
    onSuccess: (v) => { setName(""); toast.success("View saved", v.name); void qc.invalidateQueries({ queryKey: ["views", page] }); },
    onError: (e) => toast.error("View not saved", e),
  });
  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/views/${id}`, { method: "DELETE" }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["views", page] }); },
    onError: (e) => toast.error("View not deleted", e),
  });
  const list = views.data ?? [];
  if (!allowed) return null;
  return (
    <div ref={ref} className="relative">
      <Button aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Bookmark className="size-4 text-ink-2" />Saved views{list.length > 0 && <span className="tnum rounded-full bg-sunken px-1.5 text-xs text-ink-2">{list.length}</span>}
      </Button>
      {open && (
        <div role="dialog" aria-label="Saved views" className={cx(panel, "right-0 w-72")}>
          {list.length === 0 && <p className="px-2.5 py-2 text-xs text-ink-2">No saved views on this page yet.</p>}
          {list.map((v) => (
            <div key={v.id} className="flex items-center gap-1 rounded-md hover:bg-sunken">
              <button type="button" className="min-w-0 flex-1 truncate px-2.5 py-1.5 text-left text-sm text-ink" onClick={() => { onApply(v.params); setOpen(false); }}>{v.name}</button>
              {can("view.save") && <button type="button" aria-label={`Delete view ${v.name}`} className="rounded p-1.5 text-ink-3 hover:text-critical" onClick={() => remove.mutate(v.id)}><Trash2 className="size-3.5" /></button>}
            </div>
          ))}
          {can("view.save") && (
            <form className="mt-1 flex gap-1.5 border-t border-line p-2" onSubmit={(e) => { e.preventDefault(); if (name.trim()) save.mutate(); }}>
              <Input aria-label="Name for the current filters" placeholder="Save current filters as…" value={name} maxLength={80} onChange={(e) => setName(e.target.value)} />
              <Button type="submit" variant="primary" busy={save.isPending} disabled={!name.trim()}>Save</Button>
            </form>
          )}
        </div>
      )}
    </div>
  );
}
