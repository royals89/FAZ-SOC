import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { api } from "../api/client";
import { useInventory } from "../api/hooks";
import type { Incident, Page, Severity } from "../api/types";
import { OPEN_STATUSES, SEVERITIES, STATUSES } from "../api/types";
import { Can } from "../auth/AuthContext";
import { DataTable, Pagination, type Column } from "../components/DataTable";
import { SeverityBadge, StatusBadge } from "../components/domain";
import { FilterBar, SavedViews, SearchInput, TimeRange } from "../components/filters";
import { useToast } from "../components/toast";
import { Button, Card, Dialog, EmptyState, ErrorState, Field, Input, Mono, PageHeader, Select, Spinner, Textarea } from "../components/ui";
import { ago, dateShort, num, person, title } from "../lib/format";
import { resolveRange } from "../lib/time";
import { useFilters } from "../lib/useFilters";

const KEYS = ["status", "severity", "assignee", "site_id", "q", "range", "from", "to"] as const;
const LIMIT = 50;

function NewIncident({ open, onClose }: { open: boolean; onClose: () => void }) {
  const inv = useInventory();
  const nav = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();
  const [form, setForm] = useState({ title: "", description: "", severity: "medium" as Severity, category: "", site_id: "", firewall_id: "" });
  const m = useMutation({
    mutationFn: () => api<Incident>("/incidents", { method: "POST", body: { title: form.title.trim(), severity: form.severity, description: form.description.trim() || null, category: form.category.trim() || null, site_id: form.site_id || null, firewall_id: form.firewall_id || null } }),
    onSuccess: (inc) => { toast.success("Incident created", inc.reference); void qc.invalidateQueries({ queryKey: ["incidents"] }); onClose(); void nav(`/incidents/${inc.id}`); },
    onError: (e) => toast.error("Incident not created", e),
  });
  const firewalls = (inv.firewalls.data?.items ?? []).filter((f) => !form.site_id || f.site_id === form.site_id);
  return (
    <Dialog open={open} onClose={onClose} title="New incident" wide
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" busy={m.isPending} disabled={form.title.trim().length < 3} onClick={() => m.mutate()}>Create incident</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Title" className="sm:col-span-2">{(id) => <Input id={id} value={form.title} maxLength={255} autoFocus onChange={(e) => setForm({ ...form, title: e.target.value })} />}</Field>
        <Field label="Severity">{(id) => <Select id={id} value={form.severity} onChange={(e) => setForm({ ...form, severity: e.target.value as Severity })}>{SEVERITIES.map((s) => <option key={s} value={s}>{title(s)}</option>)}</Select>}</Field>
        <Field label="Category" hint="Optional">{(id) => <Input id={id} value={form.category} maxLength={64} onChange={(e) => setForm({ ...form, category: e.target.value })} />}</Field>
        <Field label="Site" hint="Optional">{(id) => <Select id={id} value={form.site_id} onChange={(e) => setForm({ ...form, site_id: e.target.value, firewall_id: "" })}><option value="">No site</option>{(inv.sites.data?.items ?? []).map((s) => <option key={s.id} value={s.id}>{s.code} · {s.name}</option>)}</Select>}</Field>
        <Field label="Firewall" hint="Optional">{(id) => <Select id={id} value={form.firewall_id} onChange={(e) => setForm({ ...form, firewall_id: e.target.value })}><option value="">No firewall</option>{firewalls.map((f) => <option key={f.id} value={f.id}>{f.name ?? f.devid}</option>)}</Select>}</Field>
        <Field label="Description" className="sm:col-span-2" hint="What was observed and why it needs attention">{(id) => <Textarea id={id} rows={4} value={form.description} maxLength={10000} onChange={(e) => setForm({ ...form, description: e.target.value })} />}</Field>
      </div>
    </Dialog>
  );
}

export default function Incidents() {
  const f = useFilters(KEYS);
  const v = f.values;
  const inv = useInventory();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const [creating, setCreating] = useState(false);
  const offset = Math.max(0, Number(sp.get("offset")) || 0);
  const ranged = !!(v.range || (v.from && v.to));

  const q = useQuery({
    queryKey: ["incidents", v, offset],
    placeholderData: (prev) => prev,
    refetchInterval: 60_000,
    queryFn: () => {
      const r = ranged ? resolveRange({ preset: v.range, from: v.from, to: v.to }, "7d") : null;
      return api<Page<Incident>>("/incidents", { params: {
        status: v.status === "open" ? OPEN_STATUSES : v.status ? [v.status] : undefined,
        severity: v.severity ? [v.severity] : undefined, assignee: v.assignee, site_id: v.site_id, q: v.q.length >= 2 ? v.q : undefined,
        created_from: r?.start.toISOString(), created_to: r?.end.toISOString(), limit: LIMIT, offset,
      } });
    },
  });

  const columns = useMemo<Column<Incident>[]>(() => [
    { id: "ref", header: "Incident", cell: (i) => <div className="min-w-0"><Mono className="text-ink-2">{i.reference}</Mono><p className="max-w-md truncate font-medium">{i.title}</p></div>, sort: (i) => i.reference },
    { id: "sev", header: "Severity", cell: (i) => <SeverityBadge value={i.severity} />, sort: (i) => SEVERITIES.indexOf(i.severity) },
    { id: "status", header: "Status", cell: (i) => <StatusBadge value={i.status} />, sort: (i) => STATUSES.indexOf(i.status) },
    { id: "site", header: "Site", hideBelow: "lg", cell: (i) => inv.siteCode(i.site_id) ?? <span className="text-ink-3">—</span>, sort: (i) => inv.siteCode(i.site_id) },
    { id: "fw", header: "Firewall", hideBelow: "xl", cell: (i) => inv.firewallLabel(i.firewall_id) ?? <span className="text-ink-3">—</span>, sort: (i) => inv.firewallLabel(i.firewall_id) },
    { id: "owner", header: "Owner", hideBelow: "md", cell: (i) => i.assignee ? person(i.assignee) : <span className="text-ink-3">Unassigned</span>, sort: (i) => (i.assignee ? person(i.assignee) : null) },
    { id: "events", header: "Related events", align: "right", hideBelow: "lg", cell: (i) => num(i.event_count), sort: (i) => i.event_count },
    { id: "created", header: "Created", hideBelow: "md", cell: (i) => <span className="tnum whitespace-nowrap text-ink-2">{dateShort(i.created_at)}</span>, sort: (i) => i.created_at },
    { id: "updated", header: "Last updated", cell: (i) => <span className="whitespace-nowrap text-ink-2">{ago(i.updated_at)}</span>, sort: (i) => i.updated_at },
  ], [inv]);

  return (
    <>
      <PageHeader title="Incident management" description="Incidents opened by detection rules or by analysts. New and changed incidents appear without reloading."
        actions={<Can permission="incident.create"><Button variant="primary" onClick={() => setCreating(true)}><Plus className="size-4" />New incident</Button></Can>} />
      <FilterBar active={f.active} onReset={() => f.replaceAll({})}>
        <SearchInput label="Search incidents" placeholder="Search title or reference…" value={v.q} onChange={(q) => f.set({ q })} />
        <Select aria-label="Status" className="w-40" value={v.status} onChange={(e) => f.set({ status: e.target.value })}>
          <option value="">Any status</option><option value="open">All open</option>{STATUSES.map((s) => <option key={s} value={s}>{title(s)}</option>)}
        </Select>
        <Select aria-label="Severity" className="w-40" value={v.severity} onChange={(e) => f.set({ severity: e.target.value })}>
          <option value="">Any severity</option>{SEVERITIES.map((s) => <option key={s} value={s}>{title(s)}</option>)}
        </Select>
        <Select aria-label="Owner" className="w-40" value={v.assignee} onChange={(e) => f.set({ assignee: e.target.value })}>
          <option value="">Any owner</option><option value="me">Assigned to me</option><option value="none">Unassigned</option>
        </Select>
        <Select aria-label="Site" className="w-40" value={v.site_id} onChange={(e) => f.set({ site_id: e.target.value })}>
          <option value="">Any site</option>{(inv.sites.data?.items ?? []).map((s) => <option key={s.id} value={s.id}>{s.code}</option>)}
        </Select>
        {ranged
          ? <TimeRange value={{ preset: v.range, from: v.from, to: v.to }} fallback="7d" onChange={(r) => f.set({ range: r.preset ?? "", from: r.from ?? "", to: r.to ?? "" })} />
          : <Button onClick={() => f.set({ range: "7d" })}>Any creation date</Button>}
        <div className="ml-auto"><SavedViews page="incidents" current={v} onApply={f.replaceAll} /></div>
      </FilterBar>
      <Card pad={false}>
        {q.isPending ? <Spinner label="Loading incidents" /> : q.isError ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : (
          <>
            <DataTable caption="Incidents" columns={columns} rows={q.data.items} rowKey={(i) => i.id} onRowClick={(i) => void nav(`/incidents/${i.id}`)} fetching={q.isPlaceholderData}
              empty={<EmptyState title={f.active ? "No incidents match these filters" : "No incidents yet"}>{f.active ? "Remove a filter to see more." : "Incidents appear here when a detection rule matches or an analyst opens one."}</EmptyState>} />
            <div className="border-t border-line"><Pagination total={q.data.total} limit={LIMIT} offset={offset}
              onChange={(o) => setSp((p) => { const n = new URLSearchParams(p); if (o) n.set("offset", String(o)); else n.delete("offset"); return n; })} /></div>
          </>
        )}
      </Card>
      <NewIncident open={creating} onClose={() => setCreating(false)} />
    </>
  );
}
