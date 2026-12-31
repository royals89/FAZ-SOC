import { useInfiniteQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../api/client";
import type { AuditEvent, AuditPage } from "../api/types";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar, SavedViews, SearchInput, TimeRange } from "../components/filters";
import { Badge, Button, Card, Code, Drawer, EmptyState, ErrorState, KeyValue, Mono, PageHeader, Select, Spinner } from "../components/ui";
import { dateTime, num } from "../lib/format";
import { resolveRange } from "../lib/time";
import { useFilters } from "../lib/useFilters";

const KEYS = ["action", "resource_type", "resource_id", "outcome", "actor_user_id", "range", "from", "to"] as const;
const RESOURCES = ["incident", "detection_rule", "ai_investigation", "site", "firewall", "fortianalyzer", "user", "config", "report_schedule", "session"];

function Detail({ e, onClose }: { e: AuditEvent | null; onClose: () => void }) {
  const d = e?.details ?? null;
  const changes = d && typeof d.changes === "object" && d.changes !== null ? (d.changes as Record<string, { from?: unknown; to?: unknown }>) : null;
  return (
    <Drawer open={!!e} onClose={onClose} title={e?.action ?? "Audit entry"} subtitle={e && dateTime(e.occurred_at)}>
      {e && (
        <>
          <KeyValue items={[
            ["User", e.actor_label], ["User ID", e.actor_user_id ? <Mono>{e.actor_user_id}</Mono> : "—"], ["Action", <Mono key="a">{e.action}</Mono>],
            ["Resource", e.resource_type ? <>{e.resource_type} {e.resource_id && <Mono>{e.resource_id}</Mono>}</> : "—"],
            ["Result", <Badge key="r" tone={e.outcome === "success" ? "good" : "critical"}>{e.outcome}</Badge>],
            ["IP address", e.ip ? <Mono>{e.ip}</Mono> : "—"], ["Request", e.correlation_id ? <Mono>{e.correlation_id}</Mono> : "—"], ["Entry", `#${e.id}`],
          ]} />
          {changes && (
            <section className="mt-5">
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-3">Previous and new state</h3>
              <table className="w-full text-sm"><thead><tr className="border-b border-line text-left text-xs text-ink-2"><th className="py-1.5 pr-3 font-medium">Field</th><th className="py-1.5 pr-3 font-medium">Previous</th><th className="py-1.5 font-medium">New</th></tr></thead>
                <tbody>{Object.entries(changes).map(([k, c]) => (
                  <tr key={k} className="border-b border-line last:border-0"><td className="py-1.5 pr-3 text-ink-2">{k}</td><td className="py-1.5 pr-3"><Mono>{c?.from === undefined ? "—" : String(c.from)}</Mono></td><td className="py-1.5"><Mono>{c?.to === undefined ? JSON.stringify(c) : String(c.to)}</Mono></td></tr>))}</tbody></table>
            </section>
          )}
          <section className="mt-5"><h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-3">Recorded details</h3>{d ? <Code>{JSON.stringify(d, null, 2)}</Code> : <p className="text-sm text-ink-2">No details were recorded for this action.</p>}</section>
        </>
      )}
    </Drawer>
  );
}

export default function Audit() {
  const f = useFilters(KEYS);
  const v = f.values;
  const [open, setOpen] = useState<AuditEvent | null>(null);
  const ranged = !!(v.range || (v.from && v.to));
  const q = useInfiniteQuery({
    queryKey: ["audit", v],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam }) => {
      const r = ranged ? resolveRange({ preset: v.range, from: v.from, to: v.to }, "24h") : null;
      return api<AuditPage>("/audit/events", { params: { action: v.action, resource_type: v.resource_type, resource_id: v.resource_id, outcome: v.outcome, actor_user_id: v.actor_user_id,
        occurred_from: r?.start.toISOString(), occurred_to: r?.end.toISOString(), before_id: pageParam, limit: 100 } });
    },
    getNextPageParam: (last) => last.next_before_id,
  });
  const rows = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const columns = useMemo<Column<AuditEvent>[]>(() => [
    { id: "at", header: "Timestamp", cell: (e) => <span className="tnum whitespace-nowrap">{dateTime(e.occurred_at)}</span>, sort: (e) => e.id },
    { id: "user", header: "User", cell: (e) => <span className="whitespace-nowrap">{e.actor_label}</span>, sort: (e) => e.actor_label },
    { id: "action", header: "Action", cell: (e) => <Mono>{e.action}</Mono>, sort: (e) => e.action },
    { id: "res", header: "Resource", hideBelow: "md", cell: (e) => (e.resource_type ? <span className="whitespace-nowrap">{e.resource_type} {e.resource_id && <Mono className="text-ink-3">{e.resource_id.length > 13 ? `${e.resource_id.slice(0, 8)}…` : e.resource_id}</Mono>}</span> : <span className="text-ink-3">—</span>), sort: (e) => e.resource_type },
    { id: "result", header: "Result", cell: (e) => <Badge tone={e.outcome === "success" ? "good" : "critical"}>{e.outcome}</Badge>, sort: (e) => e.outcome },
    { id: "ip", header: "IP address", hideBelow: "lg", cell: (e) => (e.ip ? <Mono>{e.ip}</Mono> : <span className="text-ink-3">—</span>), sort: (e) => e.ip },
    { id: "req", header: "Request", hideBelow: "xl", cell: (e) => (e.correlation_id ? <Mono className="text-ink-3">{e.correlation_id.slice(0, 8)}</Mono> : <span className="text-ink-3">—</span>) },
  ], []);

  return (
    <>
      <PageHeader title="Audit trail" description="Every sign-in, change and refused action, newest first. Entries cannot be edited or deleted through the application." />
      <FilterBar active={f.active} onReset={() => f.replaceAll({})}>
        {ranged ? <TimeRange value={{ preset: v.range, from: v.from, to: v.to }} fallback="24h" onChange={(r) => f.set({ range: r.preset ?? "", from: r.from ?? "", to: r.to ?? "" })} />
          : <Button onClick={() => f.set({ range: "24h" })}>Any time</Button>}
        <SearchInput label="Action" placeholder="Action, e.g. incident.update" value={v.action} onChange={(action) => f.set({ action })} />
        <Select aria-label="Resource" className="w-44" value={v.resource_type} onChange={(e) => f.set({ resource_type: e.target.value })}><option value="">Any resource</option>{RESOURCES.map((r) => <option key={r} value={r}>{r}</option>)}</Select>
        <Select aria-label="Result" className="w-36" value={v.outcome} onChange={(e) => f.set({ outcome: e.target.value })}><option value="">Any result</option><option value="success">Success</option><option value="denied">Denied</option><option value="failure">Failure</option></Select>
        <div className="ml-auto"><SavedViews page="audit" current={v} onApply={f.replaceAll} /></div>
      </FilterBar>
      {(v.actor_user_id || v.resource_id) && <p className="mb-3 text-xs text-ink-2">Filtered to {v.actor_user_id && <>user <Mono>{v.actor_user_id}</Mono> </>}{v.resource_id && <>resource <Mono>{v.resource_id}</Mono></>}</p>}
      <Card pad={false}>
        {q.isPending ? <Spinner label="Loading audit trail" /> : q.isError ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : (
          <>
            <DataTable caption="Audit events" columns={columns} rows={rows} rowKey={(e) => String(e.id)} onRowClick={setOpen} dense fetching={q.isFetching && !q.isFetchingNextPage} empty={<EmptyState title="No audit entries match" />} />
            <div className="flex items-center justify-between border-t border-line px-3 py-2 text-xs text-ink-2">
              <span>{num(rows.length)} entries loaded</span>
              {q.hasNextPage && <Button size="sm" busy={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>Load older entries</Button>}
            </div>
          </>
        )}
      </Card>
      <Detail e={open} onClose={() => setOpen(null)} />
    </>
  );
}
