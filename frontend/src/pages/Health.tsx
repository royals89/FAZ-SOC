import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { api, ApiError } from "../api/client";
import type { HealthDetails, MetricState, PipelineHealth, PlatformMetric, PlatformMetrics } from "../api/types";
import { HealthBadge } from "../components/domain";
import { Badge, Button, Card, EmptyState, ErrorState, Mono, PageHeader, Spinner } from "../components/ui";
import { ago, dateTime, duration, metricValue, num, title } from "../lib/format";

function Component({ name, badge, children }: { name: string; badge: ReactNode; children: ReactNode }) {
  return (
    <div className="rounded-xl border border-line bg-surface p-4 shadow-card">
      <div className="flex items-start justify-between gap-2"><h2 className="text-sm font-semibold">{name}</h2>{badge}</div>
      <div className="mt-1.5 text-xs text-ink-2">{children}</div>
    </div>
  );
}
const Counts = ({ data, empty }: { data: Record<string, number>; empty: string }) =>
  Object.keys(data).length === 0 ? <p className="text-sm text-ink-2">{empty}</p> : (
    <ul className="flex flex-col gap-1.5 text-sm">{Object.entries(data).sort((a, b) => b[1] - a[1]).map(([k, n]) => <li key={k} className="flex justify-between gap-3"><span className="min-w-0 truncate text-ink-2">{title(k.replace(":", ": "))}</span><span className="tnum font-medium">{num(n)}</span></li>)}</ul>
  );

// Infrastructure metrics come from CloudWatch through the API. Until the API is given the resource
// names (SOC_MONITORED_RESOURCES) the page names the groups instead of showing a status it cannot know.
const NOT_CONNECTED = [
  ["Collector", "Events published, time since last publish, spool use"], ["Kinesis", "Incoming records, throttling, consumer lag"],
  ["S3 archive", "Firehose delivery success and delay"], ["Queues", "AI and report queue depth and age"],
  ["Host", "EC2 CPU, memory and volume use"], ["Database", "RDS CPU, storage and connections"],
  ["Search", "OpenSearch status and storage"], ["Application", "API and web interface reachability, sign-in failures"],
];
const STATE: Record<MetricState, { tone: "good" | "warning" | "critical" | "neutral"; label: string }> = {
  ok: { tone: "good", label: "OK" }, info: { tone: "neutral", label: "Reported" }, warning: { tone: "warning", label: "Warning" },
  critical: { tone: "critical", label: "Critical" }, no_data: { tone: "neutral", label: "No data" }, not_configured: { tone: "neutral", label: "Not configured" },
};
const limit = (m: PlatformMetric) => {
  const parts = [m.warn !== null && `warning ${m.lower_is_worse ? "below" : "at"} ${metricValue(m.warn, m.unit)}`, m.crit !== null && m.crit !== m.warn && `critical ${m.lower_is_worse ? "below" : "at"} ${metricValue(m.crit, m.unit)}`].filter(Boolean);
  return parts.length ? parts.join(", ") : "no threshold";
};

function Infrastructure() {
  const q = useQuery({ queryKey: ["health", "metrics"], queryFn: () => api<PlatformMetrics>("/health/metrics"), refetchInterval: 60_000, retry: false });
  const notConfigured = q.error instanceof ApiError && q.error.code === "metrics_not_configured";
  if (q.isPending) return <Card title="Infrastructure metrics" className="mt-3"><Spinner /></Card>;
  if (notConfigured) return (
    <Card title="Infrastructure metrics are not connected" subtitle="The API has not been given the AWS resource names to read from CloudWatch, so no status is shown for these." className="mt-3">
      <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">{NOT_CONNECTED.map(([name, what]) => (
        <li key={name} className="rounded-lg border border-dashed border-line-strong bg-sunken px-3 py-2"><p className="flex items-center justify-between gap-2 text-sm font-medium">{name}<Badge tone="neutral">No data</Badge></p><p className="text-xs text-ink-2">{what}</p></li>))}</ul>
    </Card>);
  if (q.isError) return <Card title="Infrastructure metrics" className="mt-3"><ErrorState error={q.error} retry={() => void q.refetch()} /></Card>;
  const groups = new Map<string, PlatformMetric[]>();
  for (const m of q.data.metrics) groups.set(m.group, [...(groups.get(m.group) ?? []), m]);
  return (
    <Card title="Infrastructure metrics" subtitle={`From Amazon CloudWatch, ${q.data.period_seconds / 60}-minute values, read ${ago(q.data.generated_at)}. A metric with no recent data point is shown as "No data", never as its last value.`} className="mt-3" pad={false}>
      <div className="scroll-thin overflow-x-auto"><table className="w-full text-sm">
        <caption className="sr-only">Infrastructure metrics by component</caption>
        <thead><tr className="border-b border-line text-left text-xs text-ink-2"><th className="px-4 py-2 font-medium">Component</th><th className="px-3 py-2 font-medium">Metric</th><th className="px-3 py-2 text-right font-medium">Value</th><th className="px-3 py-2 font-medium">State</th><th className="px-4 py-2 font-medium">Thresholds</th></tr></thead>
        <tbody>{[...groups.entries()].flatMap(([group, items]) => items.map((m, i) => (
          <tr key={m.key} className="border-b border-line last:border-0">
            <td className="whitespace-nowrap px-4 py-2 font-medium">{i === 0 ? group : <span className="sr-only">{group}</span>}</td>
            <td className="px-3 py-2 text-ink-2">{m.label}</td>
            <td className="tnum whitespace-nowrap px-3 py-2 text-right font-medium" title={m.at ? dateTime(m.at) : undefined}>{metricValue(m.value, m.unit)}</td>
            <td className="px-3 py-2"><Badge tone={STATE[m.state].tone}>{STATE[m.state].label}</Badge></td>
            <td className="whitespace-nowrap px-4 py-2 text-xs text-ink-3">{m.state === "not_configured" ? "resource name not set" : limit(m)}</td>
          </tr>)))}</tbody>
      </table></div>
    </Card>);
}

export default function Health() {
  const details = useQuery({ queryKey: ["health", "details"], queryFn: () => api<HealthDetails>("/health/details"), refetchInterval: 15_000 });
  const pipeline = useQuery({ queryKey: ["health", "pipeline"], queryFn: () => api<PipelineHealth>("/health/pipeline"), refetchInterval: 15_000 });
  if (details.isPending) return <Spinner label="Checking components" />;
  if (details.isError) return <ErrorState error={details.error} retry={() => void details.refetch()} />;
  const h = details.data, p = pipeline.data, ai = h.ai_investigation;

  return (
    <>
      <PageHeader title="Platform health" description="What the API can verify itself, refreshed every 15 seconds. Components it cannot see are listed separately, not assumed healthy."
        actions={<Button busy={details.isRefetching} onClick={() => { void details.refetch(); void pipeline.refetch(); }}><RefreshCw className="size-4" />Refresh</Button>} />
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        <Component name="API" badge={<HealthBadge ok />}>Version <Mono>{h.version}</Mono> · {num(h.stream_clients)} live browser connection{h.stream_clients === 1 ? "" : "s"}</Component>
        <Component name="RDS PostgreSQL" badge={<HealthBadge ok={h.database.ok} badLabel="Problem" />}>
          {h.database.ok ? <>Schema revision <Mono>{h.database.schema_revision}</Mono>, as expected</> : <>{h.database.detail ?? "Schema revision mismatch"}: found <Mono>{String(h.database.schema_revision)}</Mono>, expected <Mono>{h.database.expected_schema_revision}</Mono></>}
        </Component>
        <Component name="Identity provider" badge={<HealthBadge ok={h.identity_provider.configured} okLabel="Configured" badLabel="Not configured" />}>Single sign-on through OpenID Connect</Component>
        <Component name="OpenSearch" badge={<HealthBadge ok={h.event_store.ok} okLabel="Available" badLabel="Unavailable" />}>{h.event_store.ok ? "Event search answers" : h.event_store.detail}</Component>
        <Component name="AI runtime" badge={ai.queued === undefined && !ai.ok ? <Badge tone="neutral">Not enabled</Badge> : <HealthBadge ok={ai.ok} okLabel="Enabled" badLabel="Not running" />}>
          {ai.detail}{ai.queued !== undefined && <> · {num(ai.queued)} queued, {num(ai.running ?? 0)} running{ai.oldest_queued_seconds ? `, oldest waiting ${duration(ai.oldest_queued_seconds)}` : ""}</>}
          {ai.last_completed_at && <> · last completed {ago(ai.last_completed_at)}</>}
        </Component>
        <Component name="Report worker" badge={h.report_worker.heartbeat_age_seconds === undefined && !h.report_worker.ok ? <Badge tone="neutral">Not running</Badge> : <HealthBadge ok={h.report_worker.ok} okLabel="Running" badLabel="Not running" />}>
          {h.report_worker.detail}{h.report_worker.queued !== undefined && <> · {num(h.report_worker.queued)} waiting, {num(h.report_worker.failed_24h ?? 0)} failed in 24h</>}
          {h.report_worker.last_completed_at && <> · last report {ago(h.report_worker.last_completed_at)}</>}
        </Component>
      </div>

      <div className="mt-3 grid gap-3 lg:grid-cols-3">
        <Card title="Stream workers" subtitle="Progress each consumer recorded on the Kinesis stream" className="lg:col-span-2" pad={false}>
          {pipeline.isPending ? <Spinner /> : pipeline.isError ? <ErrorState error={pipeline.error} retry={() => void pipeline.refetch()} /> : p!.consumers.length === 0 ? (
            <EmptyState title="No worker has reported yet">The detection and indexing workers write a checkpoint when they read their first record.</EmptyState>
          ) : (
            <div className="scroll-thin overflow-x-auto"><table className="w-full text-sm">
              <thead><tr className="border-b border-line text-left text-xs text-ink-2"><th className="px-4 py-2 font-medium">Consumer</th><th className="px-3 py-2 font-medium">State</th><th className="px-3 py-2 text-right font-medium">Lag</th><th className="px-3 py-2 text-right font-medium">Shards</th><th className="px-4 py-2 font-medium">Last progress</th></tr></thead>
              <tbody>{p!.consumers.map((c) => (
                <tr key={c.consumer + c.stream} className="border-b border-line last:border-0">
                  <td className="px-4 py-2.5"><p className="font-medium">{title(c.consumer)}</p><Mono className="text-ink-3">{c.stream}</Mono></td>
                  <td className="px-3 py-2.5"><HealthBadge ok={c.lag_seconds === null ? null : c.lag_seconds < 300} okLabel="Keeping up" badLabel="Behind" unknown="Nothing read yet" /></td>
                  <td className="tnum px-3 py-2.5 text-right">{duration(c.lag_seconds)}</td>
                  <td className="tnum px-3 py-2.5 text-right">{num(c.shards - c.shards_ended)}{c.shards_ended > 0 && <span className="text-ink-3"> (+{c.shards_ended} closed)</span>}</td>
                  <td className="px-4 py-2.5 text-ink-2" title={dateTime(c.last_progress_at)}>{ago(c.last_progress_at)}</td>
                </tr>))}</tbody>
            </table></div>
          )}
        </Card>
        <div className="flex flex-col gap-3">
          <Card title="Dead letters (24h)" subtitle="Records a worker could not process">{p ? <Counts data={p.dead_letters_24h} empty="None" /> : <Spinner />}</Card>
          <Card title="Alert delivery (24h)" subtitle="Notifications by state">{p ? <Counts data={p.notifications_24h} empty="No notifications" /> : <Spinner />}</Card>
        </div>
      </div>

      <Card title="Recent failures" subtitle="Dead letters, failed alerts and failed AI investigations, newest first" className="mt-3" pad={false}>
        {!p ? <Spinner /> : p.recent_failures.length === 0 ? <EmptyState title="No failures recorded" /> : (
          <ul className="divide-y divide-line">{p.recent_failures.map((x, i) => (
            <li key={i} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 px-4 py-2.5 text-sm">
              <span className="tnum w-44 shrink-0 whitespace-nowrap text-ink-2">{dateTime(x.at)}</span>
              <span className="font-medium">{title(x.component).replace(/^Ai /, "AI ")}</span><Badge tone="critical">{title(x.reason)}</Badge>
              {x.detail && <span className="min-w-0 basis-full break-words font-mono text-xs text-ink-2 sm:pl-[11.75rem]">{x.detail}</span>}
            </li>))}</ul>
        )}
      </Card>

      <Infrastructure />
    </>
  );
}
