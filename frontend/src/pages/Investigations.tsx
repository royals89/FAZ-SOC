import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { api } from "../api/client";
import type { AiStatus, HealthDetails, Investigation, Page } from "../api/types";
import { StatTile } from "../components/charts/StatTile";
import { DataTable, Pagination, type Column } from "../components/DataTable";
import { AiStatusBadge, AssessmentBadge, ReviewBadge } from "../components/domain";
import { FilterBar, SavedViews } from "../components/filters";
import { InvestigationView } from "../components/InvestigationView";
import { Card, Drawer, EmptyState, ErrorState, Mono, NotAvailable, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { ago, dateShort, duration, title } from "../lib/format";
import { useFilters } from "../lib/useFilters";

const KEYS = ["status", "review_status"] as const;
const LIMIT = 50;
type Bucket = "" | "queued" | "running" | "completed" | "failed";
const STATUS_OF: Record<Exclude<Bucket, "">, AiStatus[]> = { queued: ["queued"], running: ["running"], completed: ["completed"], failed: ["failed", "timed_out"] };
const took = (i: Investigation) => (i.started_at && i.completed_at ? (new Date(i.completed_at).getTime() - new Date(i.started_at).getTime()) / 1000 : null);

export default function Investigations() {
  const f = useFilters(KEYS);
  const v = f.values;
  const [sp, setSp] = useSearchParams();
  const offset = Math.max(0, Number(sp.get("offset")) || 0);
  const [open, setOpen] = useState<Investigation | null>(null);
  const bucket = (v.status in STATUS_OF ? v.status : "") as Bucket;
  const active = (q: { state: { data?: Page<Investigation> } }) => (q.state.data?.items.some((i) => i.status === "queued" || i.status === "running") ? 5000 : 30_000);

  const health = useQuery({ queryKey: ["health", "details"], queryFn: () => api<HealthDetails>("/health/details"), refetchInterval: 15_000 });
  const q = useQuery({
    queryKey: ["investigations", "list", v, offset], placeholderData: (p) => p, refetchInterval: active,
    queryFn: () => api<Page<Investigation>>("/ai/investigations", { params: { status: bucket ? STATUS_OF[bucket] : undefined, review_status: v.review_status, limit: LIMIT, offset } }),
  });
  const ai = health.data?.ai_investigation;

  const columns = useMemo<Column<Investigation>[]>(() => [
    { id: "created", header: "Requested", cell: (i) => <span className="tnum whitespace-nowrap">{dateShort(i.created_at)}</span>, sort: (i) => i.created_at },
    { id: "status", header: "Status", cell: (i) => <AiStatusBadge value={i.status} />, sort: (i) => i.status },
    { id: "assessment", header: "Assessment", cell: (i) => <AssessmentBadge value={i.assessment} />, sort: (i) => i.assessment },
    { id: "confidence", header: "Confidence", hideBelow: "md", cell: (i) => (i.confidence ? title(i.confidence) : <span className="text-ink-3">—</span>), sort: (i) => i.confidence },
    { id: "summary", header: "Finding", className: "max-w-md", cell: (i) => <p className="line-clamp-2 text-ink-2">{i.summary ?? i.error ?? "—"}</p> },
    { id: "model", header: "Model", hideBelow: "xl", cell: (i) => (i.model_id ? <Mono className="text-ink-2">{i.model_id}</Mono> : <span className="text-ink-3">—</span>), sort: (i) => i.model_id },
    { id: "took", header: "Duration", align: "right", hideBelow: "lg", cell: (i) => duration(took(i)), sort: (i) => took(i) },
    { id: "review", header: "Analyst review", hideBelow: "md", cell: (i) => (i.status === "completed" ? <ReviewBadge value={i.review_status} /> : <span className="text-ink-3">—</span>), sort: (i) => i.review_status },
    { id: "incident", header: "Incident", cell: (i) => <Link to={`/incidents/${i.incident_id}`} onClick={(e) => e.stopPropagation()} className="font-medium text-accent-ink hover:underline">Open</Link> },
  ], []);

  return (
    <>
      <PageHeader title="AI investigation center" description="Investigations run by the agent on Bedrock AgentCore with read-only tools. Each result is an assessment for an analyst to accept or reject." />
      {ai && !ai.ok && <div className="mb-3"><NotAvailable title="AI investigation is not running">{ai.detail}. Earlier results stay readable; new requests are refused until the agent runtime and worker are deployed.</NotAvailable></div>}
      <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile label="In the queue" value={ai?.queued ?? (ai ? 0 : undefined)} loading={health.isPending} detail={ai?.oldest_queued_seconds ? `Oldest waiting ${duration(ai.oldest_queued_seconds)}` : "Nothing waiting"} />
        <StatTile label="Running now" value={ai?.running ?? (ai ? 0 : undefined)} loading={health.isPending} />
        <StatTile label="Last completed" text={ai?.last_completed_at ? ago(ai.last_completed_at) : "Never"} loading={health.isPending} />
        <StatTile label="Matching this view" value={q.data?.total} loading={q.isPending} />
      </div>
      <Tabs label="Investigation status" value={bucket} onChange={(k) => f.set({ status: k })}
        tabs={[{ key: "", label: "All" }, { key: "queued", label: "Queue" }, { key: "running", label: "Running" }, { key: "completed", label: "Completed" }, { key: "failed", label: "Failed" }]} />
      <FilterBar active={v.review_status ? 1 : 0} onReset={() => f.set({ review_status: "" })}>
        <Select aria-label="Analyst review" className="w-48" value={v.review_status} onChange={(e) => f.set({ review_status: e.target.value })}>
          <option value="">Any review state</option><option value="pending">Awaiting review</option><option value="accepted">Accepted</option><option value="rejected">Rejected</option>
        </Select>
        <div className="ml-auto"><SavedViews page="investigations" current={v} onApply={f.replaceAll} /></div>
      </FilterBar>
      <Card pad={false}>
        {q.isPending ? <Spinner label="Loading investigations" /> : q.isError ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : (
          <>
            <DataTable caption="AI investigations" columns={columns} rows={q.data.items} rowKey={(i) => i.id} onRowClick={setOpen} fetching={q.isPlaceholderData}
              empty={<EmptyState title="No investigations in this view">Investigations start automatically for severe incidents when enabled, or when an analyst requests one from an incident.</EmptyState>} />
            <div className="border-t border-line"><Pagination total={q.data.total} limit={LIMIT} offset={offset} onChange={(o) => setSp((p) => { const n = new URLSearchParams(p); if (o) n.set("offset", String(o)); else n.delete("offset"); return n; })} /></div>
          </>
        )}
      </Card>
      <Drawer open={!!open} onClose={() => setOpen(null)} title="AI investigation" subtitle={open && <Link className="text-accent-ink hover:underline" to={`/incidents/${open.incident_id}`}>Open the incident</Link>}>
        {open && <InvestigationView id={open.id} />}
      </Drawer>
    </>
  );
}
