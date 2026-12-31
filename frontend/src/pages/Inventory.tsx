import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { api } from "../api/client";
import { useInventory } from "../api/hooks";
import type { Faz, Firewall, Site, Summary } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { StatTile } from "../components/charts/StatTile";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar, SavedViews, SearchInput } from "../components/filters";
import { useToast } from "../components/toast";
import { Badge, Button, Card, Dialog, EmptyState, ErrorState, Field, Input, Mono, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { ago, dateTime, num } from "../lib/format";
import { useFilters } from "../lib/useFilters";
import { useQuery } from "@tanstack/react-query";

const KEYS = ["tab", "q", "site_id", "seen"] as const;
type Tab = "firewalls" | "sites" | "fazs";
const DAY = 86400000;

/** Health comes from the time of the last event the pipeline recorded for the device. Nothing is assumed. */
function Seen({ at, active }: { at: string | null; active: boolean }) {
  if (!active) return <Badge tone="neutral">Inactive</Badge>;
  if (!at) return <Badge tone="neutral" title="No event has been recorded for this device">Never seen</Badge>;
  const age = Date.now() - new Date(at).getTime();
  return <Badge tone={age < 3600000 ? "good" : age < DAY ? "warning" : "critical"} title={dateTime(at)}>{age < 3600000 ? "Receiving" : age < DAY ? "Quiet" : "Silent"} · {ago(at)}</Badge>;
}

type Editing =
  | { kind: "site"; item?: Site } | { kind: "firewall"; item?: Firewall } | { kind: "faz"; item?: Faz };

function Editor({ editing, onClose }: { editing: Editing | null; onClose: () => void }) {
  const inv = useInventory();
  const toast = useToast();
  const qc = useQueryClient();
  const [form, setForm] = useState<Record<string, string | boolean>>({});
  const [key, setKey] = useState("");
  const current = editing ? `${editing.kind}:${editing.item?.id ?? "new"}` : "";
  if (current !== key) { setKey(current); setForm(editing?.item ? { ...(editing.item as unknown as Record<string, string | boolean>) } : { is_active: true }); }
  const set = (k: string) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const str = (k: string) => (typeof form[k] === "string" ? (form[k] as string) : "");
  const val = (k: string) => str(k).trim() || null;

  const m = useMutation({
    mutationFn: () => {
      if (!editing) throw new Error("nothing to save");
      const id = editing.item?.id;
      if (editing.kind === "site")
        return id ? api(`/sites/${id}`, { method: "PATCH", body: { name: val("name"), country: val("country"), timezone: val("timezone"), is_active: form.is_active } })
          : api("/sites", { method: "POST", body: { code: val("code"), name: val("name"), country: val("country"), timezone: val("timezone") } });
      if (editing.kind === "firewall")
        return id ? api(`/firewalls/${id}`, { method: "PATCH", body: { name: val("name"), site_id: val("site_id"), fortianalyzer_id: val("fortianalyzer_id"), is_active: form.is_active } })
          : api("/firewalls", { method: "POST", body: { devid: val("devid"), name: val("name"), site_id: val("site_id"), fortianalyzer_id: val("fortianalyzer_id") } });
      return id ? api(`/admin/fortianalyzers/${id}`, { method: "PATCH", body: { name: val("name"), site_id: val("site_id"), source_cidr: val("source_cidr"), firmware_version: val("firmware_version"), is_active: form.is_active } })
        : api("/admin/fortianalyzers", { method: "POST", body: { faz_id: val("faz_id"), name: val("name"), site_id: val("site_id"), source_cidr: val("source_cidr"), firmware_version: val("firmware_version") } });
    },
    onSuccess: () => { toast.success("Inventory updated"); void qc.invalidateQueries({ queryKey: ["inventory"] }); onClose(); },
    onError: (e) => toast.error("Not saved", e),
  });
  if (!editing) return <Dialog open={false} onClose={onClose} title="Edit">{null}</Dialog>;
  const isNew = !editing.item;
  const label = { site: "site", firewall: "firewall", faz: "FortiAnalyzer" }[editing.kind];
  const sites = <Field label="Site">{(id) => <Select id={id} value={str("site_id")} onChange={set("site_id")}><option value="">No site</option>{(inv.sites.data?.items ?? []).map((s) => <option key={s.id} value={s.id}>{s.code} · {s.name}</option>)}</Select>}</Field>;
  const activeBox = !isNew && (
    <label className="flex items-center gap-2 text-sm sm:col-span-2"><input type="checkbox" checked={form.is_active !== false} onChange={(e) => setForm((f) => ({ ...f, is_active: e.target.checked }))} />Active</label>
  );
  return (
    <Dialog open onClose={onClose} title={`${isNew ? "Register" : "Edit"} ${label}`} wide
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" busy={m.isPending} onClick={() => m.mutate()}>Save</Button></>}>
      <form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
        {editing.kind === "site" && <>
          <Field label="Site code" hint="Short identifier, cannot be changed later">{(id) => <Input id={id} value={str("code")} disabled={!isNew} maxLength={64} onChange={set("code")} />}</Field>
          <Field label="Name">{(id) => <Input id={id} value={str("name")} maxLength={255} onChange={set("name")} />}</Field>
          <Field label="Country" hint="Optional">{(id) => <Input id={id} value={str("country")} maxLength={64} onChange={set("country")} />}</Field>
          <Field label="Time zone" hint="Optional, for example Asia/Kolkata">{(id) => <Input id={id} value={str("timezone")} maxLength={64} onChange={set("timezone")} />}</Field>
        </>}
        {editing.kind === "firewall" && <>
          <Field label="Serial number (devid)" hint="As it appears in the logs">{(id) => <Input id={id} value={str("devid")} disabled={!isNew} maxLength={64} onChange={set("devid")} />}</Field>
          <Field label="Name" hint="Optional">{(id) => <Input id={id} value={str("name")} maxLength={255} onChange={set("name")} />}</Field>
          {sites}
          <Field label="FortiAnalyzer">{(id) => <Select id={id} value={str("fortianalyzer_id")} onChange={set("fortianalyzer_id")}><option value="">Not set</option>{(inv.fazs.data ?? []).map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}</Select>}</Field>
        </>}
        {editing.kind === "faz" && <>
          <Field label="FortiAnalyzer ID" hint="Identifier used by the collector">{(id) => <Input id={id} value={str("faz_id")} disabled={!isNew} maxLength={64} onChange={set("faz_id")} />}</Field>
          <Field label="Name">{(id) => <Input id={id} value={str("name")} maxLength={255} onChange={set("name")} />}</Field>
          {sites}
          <Field label="Source network" hint="CIDR the collector accepts it from">{(id) => <Input id={id} value={str("source_cidr")} placeholder="10.0.0.0/24" maxLength={64} onChange={set("source_cidr")} />}</Field>
          <Field label="Firmware version" hint="For example 7.6.9">{(id) => <Input id={id} value={str("firmware_version")} maxLength={16} onChange={set("firmware_version")} />}</Field>
        </>}
        {activeBox}
      </form>
    </Dialog>
  );
}

export default function Inventory() {
  const f = useFilters(KEYS);
  const v = f.values;
  const tab = (["firewalls", "sites", "fazs"].includes(v.tab) ? v.tab : "firewalls") as Tab;
  const inv = useInventory();
  const { can } = useAuth();
  const manage = can("inventory.manage");
  const [editing, setEditing] = useState<Editing | null>(null);
  const summary = useQuery({ queryKey: ["dashboard", "summary"], enabled: can("dashboard.read"), queryFn: () => api<Summary>("/dashboard/summary") });
  const volume = useMemo(() => new Map((summary.data?.event_metrics?.top_firewalls ?? []).map((t) => [t.devid, t.events])), [summary.data]);
  const unknown = (summary.data?.event_metrics?.top_firewalls ?? []).filter((t) => !t.firewall_id);

  const firewalls = useMemo(() => {
    const needle = v.q.toLowerCase();
    return (inv.firewalls.data?.items ?? []).filter((x) => (!needle || x.devid.toLowerCase().includes(needle) || (x.name ?? "").toLowerCase().includes(needle))
      && (!v.site_id || x.site_id === v.site_id)
      && (!v.seen || (v.seen === "silent" ? !x.last_seen_at || Date.now() - new Date(x.last_seen_at).getTime() > DAY : !!x.last_seen_at && Date.now() - new Date(x.last_seen_at).getTime() <= DAY)));
  }, [inv.firewalls.data, v.q, v.site_id, v.seen]);

  const fwCols = useMemo<Column<Firewall>[]>(() => [
    { id: "name", header: "Firewall", cell: (x) => <div><p className="font-medium">{x.name ?? <span className="text-ink-3">Unnamed</span>}</p><Mono className="text-ink-3">{x.devid}</Mono></div>, sort: (x) => x.name ?? x.devid },
    { id: "site", header: "Site", cell: (x) => inv.siteCode(x.site_id) ?? <span className="text-ink-3">Not assigned</span>, sort: (x) => inv.siteCode(x.site_id) },
    { id: "faz", header: "FortiAnalyzer", hideBelow: "lg", cell: (x) => (x.fortianalyzer_id ? inv.fazById.get(x.fortianalyzer_id)?.name ?? "—" : <span className="text-ink-3">Not set</span>), sort: (x) => (x.fortianalyzer_id ? inv.fazById.get(x.fortianalyzer_id)?.name : null) },
    { id: "health", header: "Health", cell: (x) => <Seen at={x.last_seen_at} active={x.is_active} />, sort: (x) => x.last_seen_at },
    { id: "last", header: "Last event received", hideBelow: "md", cell: (x) => <span className="tnum whitespace-nowrap text-ink-2">{dateTime(x.last_seen_at)}</span>, sort: (x) => x.last_seen_at },
    { id: "vol", header: "Events (24h)", align: "right", hideBelow: "lg", cell: (x) => (volume.has(x.devid) ? num(volume.get(x.devid)!) : <span className="text-ink-3" title="Only the ten busiest firewalls are counted">—</span>), sort: (x) => volume.get(x.devid) ?? null },
    { id: "first", header: "First seen", hideBelow: "xl", cell: (x) => <span className="text-ink-2">{ago(x.first_seen_at)}</span>, sort: (x) => x.first_seen_at },
    ...(manage ? [{ id: "edit", header: "", cell: (x: Firewall) => <Button size="sm" variant="ghost" onClick={(e) => { e.stopPropagation(); setEditing({ kind: "firewall", item: x }); }}>Edit</Button> }] : []),
  ], [inv, volume, manage]);
  const siteCols = useMemo<Column<Site>[]>(() => [
    { id: "code", header: "Site", cell: (s) => <div><p className="font-medium">{s.code}</p><p className="text-xs text-ink-2">{s.name}</p></div>, sort: (s) => s.code },
    { id: "country", header: "Country", hideBelow: "md", cell: (s) => s.country ?? "—", sort: (s) => s.country },
    { id: "tz", header: "Time zone", hideBelow: "lg", cell: (s) => s.timezone ?? "—", sort: (s) => s.timezone },
    { id: "fw", header: "Firewalls", align: "right", cell: (s) => num((inv.firewalls.data?.items ?? []).filter((x) => x.site_id === s.id).length), sort: (s) => (inv.firewalls.data?.items ?? []).filter((x) => x.site_id === s.id).length },
    { id: "state", header: "State", cell: (s) => <Badge tone={s.is_active ? "good" : "neutral"}>{s.is_active ? "Active" : "Inactive"}</Badge>, sort: (s) => String(s.is_active) },
    ...(manage ? [{ id: "edit", header: "", cell: (s: Site) => <Button size="sm" variant="ghost" onClick={() => setEditing({ kind: "site", item: s })}>Edit</Button> }] : []),
  ], [inv, manage]);
  const fazCols = useMemo<Column<Faz>[]>(() => [
    { id: "name", header: "FortiAnalyzer", cell: (z) => <div><p className="font-medium">{z.name}</p><Mono className="text-ink-3">{z.faz_id}</Mono></div>, sort: (z) => z.name },
    { id: "site", header: "Site", cell: (z) => inv.siteCode(z.site_id) ?? "—", sort: (z) => inv.siteCode(z.site_id) },
    { id: "src", header: "Source identity", hideBelow: "md", cell: (z) => (z.source_cidr ? <Mono>{z.source_cidr}</Mono> : <span className="text-ink-3">Not set</span>) },
    { id: "fw", header: "Firmware", hideBelow: "lg", cell: (z) => z.firmware_version ?? <span className="text-ink-3">Not recorded</span>, sort: (z) => z.firmware_version },
    { id: "conn", header: "Connectivity", cell: (z) => <Seen at={z.last_seen_at} active={z.is_active} />, sort: (z) => z.last_seen_at },
    ...(manage ? [{ id: "edit", header: "", cell: (z: Faz) => <Button size="sm" variant="ghost" onClick={() => setEditing({ kind: "faz", item: z })}>Edit</Button> }] : []),
  ], [inv, manage]);

  const s = summary.data;
  const q = tab === "firewalls" ? inv.firewalls : tab === "sites" ? inv.sites : inv.fazs;
  return (
    <>
      <PageHeader title="Firewall and site inventory" description="Devices registered by an administrator or discovered from the logs. Health is the age of the last event the pipeline recorded."
        actions={manage && <Button variant="primary" onClick={() => setEditing({ kind: tab === "sites" ? "site" : tab === "fazs" ? "faz" : "firewall" })}><Plus className="size-4" />Register {tab === "sites" ? "site" : tab === "fazs" ? "FortiAnalyzer" : "firewall"}</Button>} />
      <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile label="Firewalls registered" value={s?.firewalls_total} loading={summary.isPending && can("dashboard.read")} detail={s && `${num(s.firewalls_active)} active`} />
        <StatTile label="Seen in the last 24 hours" tone="good" value={s?.firewalls_seen_24h} loading={summary.isPending && can("dashboard.read")} />
        <StatTile label="Sites" value={inv.sites.data?.total} loading={inv.sites.isPending} />
        <StatTile label="FortiAnalyzers" value={inv.fazs.data?.length} loading={inv.fazs.isPending} detail={s && `${num(s.fortianalyzers_active)} active`} />
      </div>
      {unknown.length > 0 && (
        <p className="mb-3 rounded-lg border border-warning bg-warning-wash px-3 py-2 text-sm text-ink">
          {unknown.length} device{unknown.length > 1 ? "s" : ""} sending events {unknown.length > 1 ? "are" : "is"} not in the inventory: {unknown.map((u) => u.devid).join(", ")}.
        </p>
      )}
      <Tabs label="Inventory" value={tab} onChange={(k) => f.replaceAll({ tab: k === "firewalls" ? "" : k })}
        tabs={[{ key: "firewalls", label: "Firewalls", count: inv.firewalls.data?.total }, { key: "sites", label: "Sites", count: inv.sites.data?.total }, { key: "fazs", label: "FortiAnalyzer instances", count: inv.fazs.data?.length }]} />
      {tab === "firewalls" && (
        <FilterBar active={[v.q, v.site_id, v.seen].filter(Boolean).length} onReset={() => f.replaceAll({})}>
          <SearchInput label="Search firewalls" placeholder="Search name or serial…" value={v.q} onChange={(x) => f.set({ q: x })} />
          <Select aria-label="Site" className="w-44" value={v.site_id} onChange={(e) => f.set({ site_id: e.target.value })}><option value="">Any site</option>{(inv.sites.data?.items ?? []).map((x) => <option key={x.id} value={x.id}>{x.code}</option>)}</Select>
          <Select aria-label="Health" className="w-48" value={v.seen} onChange={(e) => f.set({ seen: e.target.value })}><option value="">Any health</option><option value="recent">Seen in 24 hours</option><option value="silent">Silent or never seen</option></Select>
          <div className="ml-auto"><SavedViews page="inventory" current={v} onApply={f.replaceAll} /></div>
        </FilterBar>
      )}
      <Card pad={false}>
        {q.isPending ? <Spinner label="Loading inventory" /> : q.isError ? <ErrorState error={q.error} retry={() => void q.refetch()} />
          : tab === "firewalls" ? <DataTable caption="Firewalls" columns={fwCols} rows={firewalls} rowKey={(x) => x.id} empty={<EmptyState title={inv.firewalls.data?.total ? "No firewalls match" : "No firewalls registered"}>{inv.firewalls.data?.total ? "Remove a filter." : "Firewalls are added by an administrator or when their first log arrives. None are assumed."}</EmptyState>} />
          : tab === "sites" ? <DataTable caption="Sites" columns={siteCols} rows={inv.sites.data?.items} rowKey={(x) => x.id} empty={<EmptyState title="No sites registered" />} />
          : <DataTable caption="FortiAnalyzer instances" columns={fazCols} rows={inv.fazs.data} rowKey={(x) => x.id} empty={<EmptyState title="No FortiAnalyzer registered" />} />}
        {tab === "firewalls" && inv.partial && <p className="border-t border-line px-3 py-2 text-xs text-ink-2">Showing the first {num(inv.firewalls.data?.items.length)} of {num(inv.firewalls.data?.total)} firewalls.</p>}
      </Card>
      <Editor editing={editing} onClose={() => setEditing(null)} />
    </>
  );
}
