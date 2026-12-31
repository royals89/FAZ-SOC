import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Plus, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { API, api, ApiError } from "../api/client";
import type { HealthDetails, Page, Report, Schedule } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { DataTable, type Column } from "../components/DataTable";
import { useToast } from "../components/toast";
import { Badge, Button, Card, Confirm, Dialog, EmptyState, ErrorState, Field, Input, Mono, NotAvailable, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { bytes, dateShort, dateTime, title } from "../lib/format";

const TYPES = [
  ["daily_soc", "Daily SOC report"], ["weekly_soc", "Weekly SOC report"], ["monthly_soc", "Monthly SOC report"],
  ["critical_incident", "Critical incident report"], ["threat_trend", "Threat trend report"], ["site_level", "Site-level report"],
  ["firewall_level", "Firewall-level report"], ["ai_investigation", "AI investigation report"],
] as const;
const FORMATS = [["pdf", "PDF"], ["csv", "CSV"], ["xlsx", "Excel"]] as const;
const typeLabel = (t: string) => TYPES.find(([k]) => k === t)?.[1] ?? title(t);
const TONE = { queued: "neutral", running: "accent", completed: "good", failed: "critical" } as const;

function ScheduleDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [form, setForm] = useState({ name: "", report_type: "daily_soc", format: "pdf", cron_expression: "30 2 * * *", timezone: "Asia/Kolkata" });
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const m = useMutation({
    mutationFn: () => api<Schedule>("/reports/schedules", { method: "POST", body: { ...form, name: form.name.trim(), parameters: {}, enabled: true } }),
    onSuccess: (s) => { toast.success("Schedule saved", s.name); void qc.invalidateQueries({ queryKey: ["reports", "schedules"] }); onClose(); },
    onError: (e) => toast.error("Schedule not saved", e),
  });
  return (
    <Dialog open={open} onClose={onClose} title="New report schedule" wide
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" busy={m.isPending} disabled={!form.name.trim()} onClick={() => m.mutate()}>Save schedule</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name" className="sm:col-span-2">{(id) => <Input id={id} value={form.name} maxLength={128} onChange={set("name")} />}</Field>
        <Field label="Report">{(id) => <Select id={id} value={form.report_type} onChange={set("report_type")}>{TYPES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
        <Field label="Format">{(id) => <Select id={id} value={form.format} onChange={set("format")}>{FORMATS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
        <Field label="Schedule (cron)" hint="minute hour day month weekday, numeric fields">{(id) => <Input id={id} className="font-mono" value={form.cron_expression} onChange={set("cron_expression")} />}</Field>
        <Field label="Time zone">{(id) => <Input id={id} value={form.timezone} onChange={set("timezone")} />}</Field>
      </div>
      <p className="mt-3 text-xs text-ink-2">Each run covers the period that ended before its scheduled time: the previous day, the previous 7 days or the previous calendar month, depending on the report. If the worker was down, only the latest missed run is produced.</p>
    </Dialog>
  );
}

export default function Reports() {
  const { can } = useAuth();
  const manage = can("report.manage");
  const toast = useToast();
  const qc = useQueryClient();
  const [tab, setTab] = useState<"generated" | "schedules">("generated");
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<Schedule | null>(null);
  const [req, setReq] = useState({ report_type: "daily_soc", format: "pdf", from: "", to: "" });
  const rangeIncomplete = (req.from === "") !== (req.to === "");
  const [workerMissing, setWorkerMissing] = useState(false);
  const reports = useQuery({
    queryKey: ["reports", "list"], queryFn: () => api<Page<Report>>("/reports", { params: { limit: 100 } }),
    // While something is being produced, look again every few seconds.
    refetchInterval: (q) => (q.state.data?.items.some((r) => r.status === "queued" || r.status === "running") ? 3000 : false),
  });
  const health = useQuery({ queryKey: ["health", "details"], queryFn: () => api<HealthDetails>("/health/details"), staleTime: 30_000 });
  const worker = health.data?.report_worker;
  const schedules = useQuery({ queryKey: ["reports", "schedules"], queryFn: () => api<Schedule[]>("/reports/schedules") });

  const request = useMutation({
    mutationFn: () => api<Report>("/reports", { method: "POST", body: { report_type: req.report_type, format: req.format, parameters: req.from && req.to ? { from: req.from, to: req.to } : {} } }),
    onSuccess: () => { toast.success("Report requested"); void qc.invalidateQueries({ queryKey: ["reports", "list"] }); },
    onError: (e) => { if (e instanceof ApiError && e.code === "report_worker_not_configured") setWorkerMissing(true); else toast.error("Report not requested", e); },
  });
  const toggle = useMutation({
    mutationFn: (s: Schedule) => api<Schedule>(`/reports/schedules/${s.id}`, { method: "PATCH", body: { enabled: !s.enabled } }),
    onSuccess: (s) => { toast.success(`Schedule ${s.enabled ? "enabled" : "paused"}`, s.name); void qc.invalidateQueries({ queryKey: ["reports", "schedules"] }); },
    onError: (e) => toast.error("Schedule not changed", e),
  });
  const remove = useMutation({
    mutationFn: (s: Schedule) => api<void>(`/reports/schedules/${s.id}`, { method: "DELETE" }),
    onSuccess: () => { setRemoving(null); toast.success("Schedule deleted"); void qc.invalidateQueries({ queryKey: ["reports", "schedules"] }); },
    onError: (e) => toast.error("Schedule not deleted", e),
  });

  const reportCols = useMemo<Column<Report>[]>(() => [
    { id: "type", header: "Report", cell: (r) => <span className="font-medium">{typeLabel(r.report_type)}</span>, sort: (r) => r.report_type },
    { id: "format", header: "Format", cell: (r) => r.format.toUpperCase(), sort: (r) => r.format },
    { id: "status", header: "Status", cell: (r) => <Badge tone={TONE[r.status as keyof typeof TONE] ?? "neutral"}>{title(r.status)}</Badge>, sort: (r) => r.status },
    { id: "period", header: "Period", hideBelow: "md", cell: (r) => (r.period_start && r.period_end
      ? <span className="tnum whitespace-nowrap text-ink-2">{dateShort(r.period_start)} – {dateShort(new Date(new Date(r.period_end).getTime() - 1000).toISOString())}</span> : <span className="text-ink-3">—</span>) },
    { id: "origin", header: "Origin", hideBelow: "md", cell: (r) => (r.schedule_id ? "Scheduled" : "On demand") },
    { id: "created", header: "Requested", cell: (r) => <span className="tnum whitespace-nowrap text-ink-2">{dateTime(r.created_at)}</span>, sort: (r) => r.created_at },
    { id: "done", header: "Completed", hideBelow: "xl", cell: (r) => <span className="tnum whitespace-nowrap text-ink-2">{dateTime(r.completed_at)}</span>, sort: (r) => r.completed_at },
    { id: "dl", header: "Download", cell: (r) => (r.downloadable
      ? <a className="inline-flex items-center gap-1 font-medium text-accent hover:underline" href={`${API}/reports/${r.id}/download`} download title={`${bytes(r.size_bytes)} · SHA-256 ${r.sha256 ?? "not recorded"}`} aria-label={`Download ${typeLabel(r.report_type)} ${r.format.toUpperCase()}`}><Download className="size-3.5" />{r.format.toUpperCase()}</a>
      : r.status === "failed" ? <span className="text-xs text-critical" title={r.error ?? undefined}>Failed after {r.attempts} attempt{r.attempts === 1 ? "" : "s"}</span>
        : r.error ? <span className="text-xs text-ink-2" title={r.error}>Retrying (attempt {r.attempts} failed)</span> : <span className="text-ink-3">—</span>) },
  ], []);
  const scheduleCols = useMemo<Column<Schedule>[]>(() => [
    { id: "name", header: "Schedule", cell: (s) => <div><p className="font-medium">{s.name}</p><p className="text-xs text-ink-2">{typeLabel(s.report_type)} · {s.format.toUpperCase()}</p></div>, sort: (s) => s.name },
    { id: "cron", header: "Runs", cell: (s) => <><Mono>{s.cron_expression}</Mono> <span className="text-xs text-ink-3">{s.timezone}</span></> },
    { id: "state", header: "State", cell: (s) => <Badge tone={s.enabled ? "good" : "neutral"}>{s.enabled ? "Enabled" : "Paused"}</Badge>, sort: (s) => String(s.enabled) },
    { id: "last", header: "Last run", hideBelow: "md", cell: (s) => <span className="tnum text-ink-2">{s.last_run_at ? dateTime(s.last_run_at) : "Not yet"}</span>, sort: (s) => s.last_run_at },
    ...(manage ? [{ id: "act", header: "", cell: (s: Schedule) => (
      <span className="flex justify-end gap-1"><Button size="sm" variant="ghost" onClick={() => toggle.mutate(s)}>{s.enabled ? "Pause" : "Enable"}</Button>
        <Button size="sm" variant="ghost" aria-label={`Delete schedule ${s.name}`} onClick={() => setRemoving(s)}><Trash2 className="size-3.5" /></Button></span>) }] : []),
  ], [manage, toggle]);

  return (
    <>
      <PageHeader title="Reports" description="SOC, incident, trend, site, firewall and AI investigation reports as PDF, CSV or Excel."
        actions={manage && tab === "schedules" && <Button variant="primary" onClick={() => setAdding(true)}><Plus className="size-4" />New schedule</Button>} />
      {worker && !worker.ok && <div className="mb-3"><NotAvailable title="The report worker is not running">{worker.detail}. Schedules can be prepared, but no report is produced until the worker runs.</NotAvailable></div>}
      {manage && (
        <Card title="Request a report" className="mb-3">
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Report" className="w-64">{(id) => <Select id={id} value={req.report_type} onChange={(e) => setReq({ ...req, report_type: e.target.value })}>{TYPES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
            <Field label="Format" className="w-32">{(id) => <Select id={id} value={req.format} onChange={(e) => setReq({ ...req, format: e.target.value })}>{FORMATS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
            <Field label="From (optional)" className="w-40">{(id) => <Input id={id} type="date" value={req.from} max={req.to || undefined} onChange={(e) => setReq({ ...req, from: e.target.value })} />}</Field>
            <Field label="To (optional)" className="w-40">{(id) => <Input id={id} type="date" value={req.to} min={req.from || undefined} onChange={(e) => setReq({ ...req, to: e.target.value })} />}</Field>
            <Button variant="primary" busy={request.isPending} disabled={rangeIncomplete} onClick={() => { setWorkerMissing(false); request.mutate(); }}>Generate</Button>
          </div>
          <p className="mt-2 text-xs text-ink-2">{rangeIncomplete ? "Give both dates, or neither." : "Without dates the report covers its usual period, ending yesterday. Event counts exist only for days the worker copied from the 7-day search store; a report states which days are missing."}</p>
          {workerMissing && <p role="alert" className="mt-2 text-sm text-ink-2">The API refused the request: report generation is not enabled in this environment. Nothing was queued.</p>}
        </Card>
      )}
      <Tabs label="Reports" value={tab} onChange={setTab} tabs={[{ key: "generated", label: "Generated reports", count: reports.data?.total }, { key: "schedules", label: "Scheduled generation", count: schedules.data?.length }]} />
      <Card pad={false}>
        {tab === "generated" ? (reports.isPending ? <Spinner /> : reports.isError ? <ErrorState error={reports.error} retry={() => void reports.refetch()} />
          : <DataTable caption="Generated reports" columns={reportCols} rows={reports.data.items} rowKey={(r) => r.id} empty={<EmptyState title="No reports have been generated">{manage ? "Request one above, or create a schedule." : "A lead or administrator can request reports."}</EmptyState>} />)
          : (schedules.isPending ? <Spinner /> : schedules.isError ? <ErrorState error={schedules.error} retry={() => void schedules.refetch()} />
            : <DataTable caption="Report schedules" columns={scheduleCols} rows={schedules.data} rowKey={(s) => s.id} empty={<EmptyState title="No schedules">{manage ? "Create one with New schedule." : "A lead or administrator can create schedules."}</EmptyState>} />)}
      </Card>
      <p className="mt-2 text-xs text-ink-3">Every report request, generation, download and schedule change is written to the audit trail.</p>
      <ScheduleDialog open={adding} onClose={() => setAdding(false)} />
      <Confirm open={!!removing} onClose={() => setRemoving(null)} onConfirm={() => removing && remove.mutate(removing)} busy={remove.isPending} danger title="Delete this schedule?" confirmLabel="Delete schedule">
        <strong className="text-ink">{removing?.name}</strong> will stop producing reports. Reports already generated are kept.
      </Confirm>
    </>
  );
}
