import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/client";
import type { PipelineHealth, Summary, TrendPoint } from "../api/types";
import { OPEN_STATUSES, SEVERITIES } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { ChartCard } from "../components/charts/ChartCard";
import { RankedBars } from "../components/charts/RankedBars";
import { StatTile } from "../components/charts/StatTile";
import { TimeSeries } from "../components/charts/TimeSeries";
import { HealthBadge, severityColor, SeverityBadge } from "../components/domain";
import { Card, EmptyState, ErrorState, NotAvailable, PageHeader, Spinner } from "../components/ui";
import { ago, dayLabel, duration, hourMinute, num, title } from "../lib/format";

// FortiGate log levels, most severe first. Events carry the level the firewall logged.
const LEVELS = ["emergency", "alert", "critical", "error", "warning", "notice", "information", "debug"];
const CRITICAL_LEVELS = ["emergency", "alert", "critical"];
const sum = (o: Record<string, number> | undefined, keys?: string[]) =>
  Object.entries(o ?? {}).reduce((n, [k, v]) => (keys && !keys.includes(k) ? n : n + v), 0);

/** 24 hourly points ending at the report time; hours without events are real zeros. */
function hourly(perHour: Record<string, number>, generatedAt: string) {
  const byHour = new Map(Object.entries(perHour).map(([k, v]) => [Math.floor(new Date(k).getTime() / 3600000), v]));
  const end = Math.floor(new Date(generatedAt).getTime() / 3600000);
  return Array.from({ length: 24 }, (_, i) => {
    const h = end - 23 + i;
    return { x: hourMinute(new Date(h * 3600000).toISOString()), events: byHour.get(h) ?? 0 };
  });
}

export default function Overview() {
  const { can } = useAuth();
  const summary = useQuery({ queryKey: ["dashboard", "summary"], queryFn: () => api<Summary>("/dashboard/summary"), refetchInterval: 30_000 });
  const trend = useQuery({ queryKey: ["dashboard", "trend"], queryFn: () => api<TrendPoint[]>("/dashboard/incident-trend", { params: { days: 14 } }), refetchInterval: 120_000 });
  const pipeline = useQuery({ queryKey: ["health", "pipeline"], queryFn: () => api<PipelineHealth>("/health/pipeline"), refetchInterval: 30_000 });

  if (summary.isPending) return <Spinner label="Loading overview" />;
  if (summary.isError) return <ErrorState error={summary.error} retry={() => void summary.refetch()} />;
  const s = summary.data;
  const m = s.event_metrics;
  const open = sum(s.incidents_by_status, OPEN_STATUSES);
  const ai = sum(s.ai_investigations_24h);
  const series = m ? hourly(m.per_hour, s.generated_at) : [];
  const lastHour = series.at(-2)?.events ?? null;       // the last complete hour
  const levels = m?.by_severity ? [...LEVELS.filter((l) => l in m.by_severity!), ...Object.keys(m.by_severity).filter((l) => !LEVELS.includes(l))] : [];
  const worstLag = pipeline.data?.consumers.reduce<number | null>((w, c) => (c.lag_seconds === null ? w : Math.max(w ?? 0, c.lag_seconds)), null) ?? null;
  const noEvents = <NotAvailable title="Event search is not connected">{s.event_metrics_status}. Event figures appear once OpenSearch is deployed and the API is pointed at it.</NotAvailable>;
  const sevRows = SEVERITIES.map((sev) => ({ key: sev, label: <SeverityBadge value={sev} />, value: s.open_incidents_by_severity[sev] ?? 0, color: severityColor(sev) }));

  return (
    <>
      <PageHeader title="SOC overview" description={`Events from the last 24 hours and the current incident workload. Updated ${ago(s.generated_at)}.`} />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <StatTile label="Total events (24h)" value={m ? m.events : null} to={can("event.read") ? "/events" : undefined} />
        <StatTile label="Critical events" tone="critical" value={m?.by_severity ? sum(m.by_severity, CRITICAL_LEVELS) : null} detail="Level critical or above" to={can("event.read") ? "/events?severity=critical" : undefined} />
        <StatTile label="High-severity events" tone="serious" value={m?.by_severity ? sum(m.by_severity, ["error"]) : null} detail="Level error" to={can("event.read") ? "/events?severity=error" : undefined} />
        <StatTile label="Open incidents" value={open} detail={`${num(s.open_incidents_unassigned)} unassigned`} to="/incidents?status=open" />
        <StatTile label="AI investigations (24h)" value={ai} detail={ai ? `${num(s.ai_investigations_24h.completed ?? 0)} completed` : "None requested"} to={can("ai.read") ? "/investigations" : undefined} />
        <StatTile label="Active firewalls" value={s.firewalls_seen_24h} detail={`of ${num(s.firewalls_active)} registered, seen in 24h`} to="/inventory" />
        <StatTile label="Ingestion volume" value={m ? lastHour : null} detail="Events in the last full hour" />
      </div>

      <div className="mt-3 grid gap-3 lg:grid-cols-3">
        <ChartCard className="lg:col-span-2" title="Event timeline" subtitle="Events per hour, last 24 hours" fetching={summary.isFetching}
          table={{ columns: ["Hour", "Events"], rows: series.map((p) => [p.x, p.events]) }}>
          {m ? <TimeSeries label="Events per hour" data={series} series={[{ key: "events", label: "Events", color: "var(--series-1)" }]} /> : noEvents}
        </ChartCard>

        <Card title="Ingestion health" subtitle="What the pipeline reported to the database">
          <ul className="flex flex-col gap-2.5 text-sm">
            <li className="flex items-center justify-between gap-2"><span className="text-ink-2">Event search</span><HealthBadge ok={!!m} okLabel="Available" badLabel="Not connected" /></li>
            <li className="flex items-center justify-between gap-2"><span className="text-ink-2">Stream workers</span>
              {pipeline.data ? (pipeline.data.consumers.length
                ? <HealthBadge ok={worstLag === null ? null : worstLag < 300} okLabel={`Lag ${duration(worstLag)}`} badLabel={`Lag ${duration(worstLag)}`} unknown="No records read yet" />
                : <HealthBadge ok={null} unknown="No worker has reported" />) : <span className="text-ink-3">…</span>}
            </li>
            <li className="flex items-center justify-between gap-2"><span className="text-ink-2">Dead letters (24h)</span><span className="tnum font-medium">{pipeline.data ? num(sum(pipeline.data.dead_letters_24h)) : "…"}</span></li>
            <li className="flex items-center justify-between gap-2"><span className="text-ink-2">Detections (24h)</span><span className="tnum font-medium">{num(s.detections_24h)}</span></li>
            <li className="flex items-center justify-between gap-2"><span className="text-ink-2">FortiAnalyzers registered</span><span className="tnum font-medium">{num(s.fortianalyzers_active)}</span></li>
          </ul>
          <Link to="/health" className="mt-3 inline-block text-xs font-medium text-accent-ink hover:underline">Open platform health</Link>
        </Card>
      </div>

      <div className="mt-3 grid gap-3 lg:grid-cols-3">
        <ChartCard title="Security trend" subtitle="Incidents created and closed per day, last 14 days (UTC)" className="lg:col-span-2" fetching={trend.isFetching}
          table={{ columns: ["Day", "Created", "Closed"], rows: (trend.data ?? []).map((p) => [p.day, p.created, p.closed]) }}>
          {trend.isError ? <ErrorState error={trend.error} retry={() => void trend.refetch()} /> : trend.data ? (
            <TimeSeries label="Incidents created and closed per day" height={200}
              data={trend.data.map((p) => ({ x: dayLabel(p.day), created: p.created, closed: p.closed }))}
              series={[{ key: "created", label: "Created", color: "var(--series-1)" }, { key: "closed", label: "Closed", color: "var(--series-2)" }]} />
          ) : <Spinner />}
        </ChartCard>

        <ChartCard title="Open incidents by severity" subtitle={`${num(open)} open, ${num(s.decisions_pending_review)} decisions awaiting review`}
          table={{ columns: ["Severity", "Open incidents"], rows: sevRows.map((r) => [title(r.key), r.value]) }}>
          {open === 0 ? <EmptyState title="No open incidents" /> : <RankedBars label="Open incidents by severity" unit="open incidents" rows={sevRows} />}
        </ChartCard>
      </div>

      <div className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        <ChartCard title="Severity distribution" subtitle="Events by log level, 24 hours"
          table={{ columns: ["Level", "Events"], rows: levels.map((l) => [title(l), m!.by_severity![l] ?? 0]) }}>
          {!m ? noEvents : levels.length === 0 ? <EmptyState title="No events in the last 24 hours" />
            : <RankedBars label="Events by log level" unit="events" rows={levels.map((l) => ({ key: l, label: title(l), value: m.by_severity![l] ?? 0 }))} />}
        </ChartCard>

        <ChartCard title="Top affected firewalls" subtitle="Events per firewall, 24 hours"
          table={{ columns: ["Firewall", "Site", "Events"], rows: (m?.top_firewalls ?? []).map((f) => [f.name ?? f.devid, f.site_code ?? "—", f.events]) }}>
          {!m ? noEvents : !m.top_firewalls?.length ? <EmptyState title="No events in the last 24 hours" />
            : <RankedBars label="Events per firewall" unit="events" rows={m.top_firewalls.map((f) => ({ key: f.devid, label: f.name ?? f.devid, sub: f.name ? f.devid : "not in inventory", value: f.events }))} />}
        </ChartCard>

        <ChartCard title="Top affected sites" subtitle="Events from firewalls assigned to a site"
          table={{ columns: ["Site", "Events"], rows: (m?.top_sites ?? []).map((x) => [x.site_code, x.events]) }}>
          {!m ? noEvents : !m.top_sites?.length ? <EmptyState title="No site figures">Assign firewalls to sites in the inventory to see events per site.</EmptyState>
            : <RankedBars label="Events per site" unit="events" rows={m.top_sites.map((x) => ({ key: x.site_code, label: x.site_code, value: x.events }))} />}
        </ChartCard>

        <ChartCard title="Event categories" subtitle="Events by type, 24 hours"
          table={{ columns: ["Type", "Events"], rows: Object.entries(m?.by_event_type ?? {}).map(([k, v]) => [k, v]) }}>
          {!m ? noEvents : Object.keys(m.by_event_type).length === 0 ? <EmptyState title="No events in the last 24 hours" />
            : <RankedBars label="Events by type" unit="events" rows={Object.entries(m.by_event_type).map(([k, v]) => ({ key: k, label: k, value: v }))} />}
        </ChartCard>
      </div>
    </>
  );
}
