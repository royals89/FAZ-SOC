import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Pause, Play, RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";
import { api, ApiError } from "../api/client";
import { useInventory } from "../api/hooks";
import type { EventSearch, SocEvent } from "../api/types";
import { DataTable, type Column } from "../components/DataTable";
import { ActionBadge, SeverityBadge } from "../components/domain";
import { FilterBar, SavedViews, SearchInput, TimeRange } from "../components/filters";
import { Button, Card, Code, Drawer, EmptyState, ErrorState, Field, Input, KeyValue, Mono, NotAvailable, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { dateTime, num } from "../lib/format";
import { resolveRange } from "../lib/time";
import { useFilters } from "../lib/useFilters";

const KEYS = ["range", "from", "to", "text", "devid", "srcip", "dstip", "action", "severity", "event_type"] as const;
const LEVELS = ["emergency", "alert", "critical", "error", "warning", "notice", "information", "debug"];
const TYPES = ["traffic", "utm", "event"];
const PAGE = 100;

function EventDetail({ id, onClose }: { id: string | null; onClose: () => void }) {
  const [tab, setTab] = useState<"normalized" | "raw">("normalized");
  const q = useQuery({ queryKey: ["event", id], enabled: !!id, queryFn: () => api<SocEvent>(`/events/${id}`) });
  const e = q.data;
  const fields = e ? Object.entries(e).filter(([k, v]) => !["raw", "extra"].includes(k) && v !== null && v !== "" && typeof v !== "object") : [];
  const nested = e ? Object.entries(e).filter(([k, v]) => k !== "extra" && v !== null && typeof v === "object") : [];
  return (
    <Drawer open={!!id} onClose={onClose} title="Event detail" subtitle={id && <Mono>{id}</Mono>}>
      {q.isPending ? <Spinner /> : q.isError ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : e && (
        <>
          <Tabs label="Event views" value={tab} onChange={setTab} tabs={[{ key: "normalized", label: "Normalized event" }, { key: "raw", label: "Raw original log" }]} />
          {tab === "normalized" ? (
            <div className="flex flex-col gap-5">
              <KeyValue items={fields.map(([k, v]) => [k, k === "@timestamp" ? dateTime(String(v)) : <Mono>{String(v)}</Mono>])} />
              {nested.map(([k, v]) => (
                <div key={k}><h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-3">{k}</h3>
                  <KeyValue items={Object.entries(v as Record<string, unknown>).filter(([, x]) => x !== null && x !== "").map(([a, b]) => [a, <Mono key={a}>{String(b)}</Mono>])} /></div>
              ))}
              {e.extra && Object.keys(e.extra).length > 0 && (
                <div><h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-3">Other fields from the log</h3><Code>{JSON.stringify(e.extra, null, 2)}</Code></div>
              )}
            </div>
          ) : e.raw ? <Code>{e.raw}</Code> : <EmptyState title="No original log stored for this event" />}
        </>
      )}
    </Drawer>
  );
}

export default function Events() {
  const f = useFilters(KEYS);
  const v = f.values;
  const inv = useInventory();
  const [live, setLive] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const fixed = !!(v.from && v.to);
  const filters = { devid: v.devid, srcip: v.srcip, dstip: v.dstip, action: v.action, text: v.text, severity: v.severity, event_type: v.event_type };

  const q = useInfiniteQuery<EventSearch, ApiError>({
    queryKey: ["events", v],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      // A relative range is resolved at request time, so a refresh moves the window forward.
      const r = resolveRange({ preset: v.range, from: v.from, to: v.to }, "1h");
      return api<EventSearch>("/events/search", { signal, params: { ...filters, start: r.start.toISOString(), end: r.end.toISOString(), limit: PAGE, cursor: pageParam as string | null } });
    },
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: live && !fixed ? 5000 : false,
    // Live mode follows the newest page only; older pages would be refetched on every tick.
    maxPages: live ? 1 : undefined,
    retry: false,
  });
  const rows = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const notConfigured = q.error?.code === "event_store_not_configured";

  const columns = useMemo<Column<SocEvent>[]>(() => [
    { id: "ts", header: "Timestamp", cell: (e) => <span className="tnum whitespace-nowrap">{dateTime(e["@timestamp"])}</span>, sort: (e) => e["@timestamp"] },
    { id: "fw", header: "Firewall", cell: (e) => <span className="whitespace-nowrap">{e.device_name ?? inv.fwByDevid.get(e.device_id ?? "")?.name ?? <Mono>{e.device_id ?? "—"}</Mono>}</span>, sort: (e) => e.device_name ?? e.device_id },
    { id: "site", header: "Site", hideBelow: "lg", cell: (e) => inv.siteOfDevice(e.device_id) ?? <span className="text-ink-3">—</span>, sort: (e) => inv.siteOfDevice(e.device_id) },
    { id: "cat", header: "Category", cell: (e) => <span className="whitespace-nowrap">{e.event_type ?? "—"}{e.event_subtype && <span className="text-ink-3"> / {e.event_subtype}</span>}</span>, sort: (e) => `${e.event_type}/${e.event_subtype}` },
    { id: "src", header: "Source IP", cell: (e) => <Mono>{e.src_ip ?? "—"}</Mono>, sort: (e) => e.src_ip },
    { id: "dst", header: "Destination IP", cell: (e) => <Mono>{e.dst_ip ?? "—"}{e.dst_port ? `:${e.dst_port}` : ""}</Mono>, sort: (e) => e.dst_ip },
    { id: "action", header: "Action", cell: (e) => <ActionBadge value={e.action} />, sort: (e) => e.action },
    { id: "sev", header: "Severity", hideBelow: "md", cell: (e) => <SeverityBadge value={e.severity} />, sort: (e) => LEVELS.indexOf(e.severity ?? "") },
    { id: "id", header: "Event ID", hideBelow: "xl", cell: (e) => <Mono className="text-ink-2">{e.event_id}</Mono> },
  ], [inv]);

  return (
    <>
      <PageHeader title="Live security events" description="Events indexed for search, newest first. The searchable window is the last 7 days; older events stay in the archive."
        actions={<>
          <Button variant={live ? "primary" : "secondary"} disabled={fixed} aria-pressed={live} title={fixed ? "Live updates need a relative time range" : undefined} onClick={() => setLive(!live)}>
            {live ? <Pause className="size-4" /> : <Play className="size-4" />}{live ? "Pause live feed" : "Start live feed"}
          </Button>
          <Button onClick={() => void q.refetch()} busy={q.isRefetching && !live}><RefreshCw className="size-4" />Refresh</Button>
        </>} />

      <FilterBar active={f.active} onReset={() => f.replaceAll({})}>
        <TimeRange value={{ preset: v.range, from: v.from, to: v.to }} fallback="1h" maxDays={7} presets={["15m", "1h", "6h", "24h", "3d", "7d"]}
          onChange={(r) => f.set({ range: r.preset ?? "", from: r.from ?? "", to: r.to ?? "" })} />
        <SearchInput label="Search in event messages" placeholder="Search messages…" value={v.text} onChange={(text) => f.set({ text })} />
        <Select aria-label="Severity" className="w-36" value={v.severity} onChange={(e) => f.set({ severity: e.target.value })}>
          <option value="">Any severity</option>{LEVELS.map((l) => <option key={l} value={l}>{l}</option>)}
        </Select>
        <Select aria-label="Category" className="w-36" value={v.event_type} onChange={(e) => f.set({ event_type: e.target.value })}>
          <option value="">Any category</option>{TYPES.map((l) => <option key={l} value={l}>{l}</option>)}
        </Select>
        <Button variant="ghost" aria-expanded={more} onClick={() => setMore(!more)}>{more ? "Fewer filters" : "Advanced filters"}</Button>
        <div className="ml-auto"><SavedViews page="events" current={v} onApply={f.replaceAll} /></div>
      </FilterBar>
      {(more || v.devid || v.srcip || v.dstip || v.action) && (
        <div className="mb-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Firewall serial number">{(id) => <Input id={id} defaultValue={v.devid} key={v.devid} placeholder="FG…" onBlur={(e) => f.set({ devid: e.target.value.trim() })} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()} />}</Field>
          <Field label="Source IP">{(id) => <Input id={id} defaultValue={v.srcip} key={v.srcip} placeholder="203.0.113.10" onBlur={(e) => f.set({ srcip: e.target.value.trim() })} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()} />}</Field>
          <Field label="Destination IP">{(id) => <Input id={id} defaultValue={v.dstip} key={v.dstip} placeholder="198.51.100.20" onBlur={(e) => f.set({ dstip: e.target.value.trim() })} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()} />}</Field>
          <Field label="Action">{(id) => <Input id={id} defaultValue={v.action} key={v.action} placeholder="deny" onBlur={(e) => f.set({ action: e.target.value.trim() })} onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()} />}</Field>
        </div>
      )}

      <Card pad={false}>
        {notConfigured ? (
          <div className="p-4"><NotAvailable title="Event search is not connected">The API has no OpenSearch endpoint configured. Events appear here once the search domain is deployed.</NotAvailable></div>
        ) : q.isPending ? <Spinner label="Searching events" /> : q.isError ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : (
          <>
            <DataTable caption="Security events" columns={columns} rows={rows} rowKey={(e) => e.event_id} onRowClick={(e) => setSelected(e.event_id)} dense
              fetching={q.isFetching && !q.isFetchingNextPage && !live}
              empty={<EmptyState title="No events match">Widen the time range or remove a filter.</EmptyState>} />
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-3 py-2 text-xs text-ink-2">
              <span>{num(rows.length)} events loaded{live && " · refreshing every 5 seconds"}{q.data?.pages.some((p) => p.timed_out) && " · the search timed out, results may be incomplete"}</span>
              {q.hasNextPage && !live && <Button size="sm" busy={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>Load older events</Button>}
            </div>
          </>
        )}
      </Card>
      <EventDetail id={selected} onClose={() => setSelected(null)} />
    </>
  );
}
