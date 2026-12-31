import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { api } from "../api/client";
import type { DetectionResult, Page, Rule, RuleDetail, RuleStat, RuleStats } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { StatTile } from "../components/charts/StatTile";
import { DataTable, type Column } from "../components/DataTable";
import { SeverityBadge } from "../components/domain";
import { FilterBar, SavedViews, SearchInput } from "../components/filters";
import { useToast } from "../components/toast";
import { Badge, Card, Code, Confirm, Drawer, EmptyState, ErrorState, KeyValue, Mono, PageHeader, Select, Spinner, Tabs } from "../components/ui";
import { ago, dateTime, num, title } from "../lib/format";
import { useFilters } from "../lib/useFilters";

const KEYS = ["q", "category", "enabled", "days"] as const;
const SEV_ORDER = ["critical", "high", "medium", "low", "informational"];
type Row = Rule & { stat: RuleStat | undefined };

/** Share of reviewed incidents that analysts confirmed. Undefined until at least one was reviewed. */
const precision = (s: RuleStat | undefined) => (s && s.true_positives + s.false_positives > 0 ? s.true_positives / (s.true_positives + s.false_positives) : null);

function Toggle({ rule, onChanged }: { rule: Rule; onChanged: () => void }) {
  const { can } = useAuth();
  const toast = useToast();
  const [ask, setAsk] = useState(false);
  const m = useMutation({
    mutationFn: () => api<Rule>(`/detections/rules/${rule.id}`, { method: "PATCH", body: { enabled: !rule.enabled } }),
    onSuccess: (r) => { setAsk(false); toast.success(`Rule ${r.enabled ? "enabled" : "disabled"}`, r.name); onChanged(); },
    onError: (e) => toast.error("Rule not changed", e),
  });
  if (!can("detection.manage")) return <Badge tone={rule.enabled ? "good" : "neutral"}>{rule.enabled ? "Enabled" : "Disabled"}</Badge>;
  return (
    <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <button type="button" role="switch" aria-checked={rule.enabled} aria-label={`${rule.name} enabled`} onClick={() => setAsk(true)}
        className={`relative inline-flex h-5 w-9 items-center rounded-full transition ${rule.enabled ? "bg-good" : "bg-line-strong"}`}>
        <span className={`inline-block size-4 rounded-full bg-white shadow transition ${rule.enabled ? "translate-x-4.5" : "translate-x-0.5"}`} />
      </button>
      <Confirm open={ask} onClose={() => setAsk(false)} onConfirm={() => m.mutate()} busy={m.isPending} danger={rule.enabled}
        title={rule.enabled ? "Disable this rule?" : "Enable this rule?"} confirmLabel={rule.enabled ? "Disable rule" : "Enable rule"}>
        <p><strong className="text-ink">{rule.name}</strong> {rule.enabled ? "will stop creating detections and incidents" : "will start evaluating events"} when the detection worker next reloads its rules.</p>
        <p className="mt-2">The change is recorded in the audit trail with your name.</p>
      </Confirm>
    </span>
  );
}

function RuleDrawer({ id, stat, days, onClose }: { id: string | null; stat: RuleStat | undefined; days: number; onClose: () => void }) {
  const [tab, setTab] = useState<"evidence" | "definition">("evidence");
  const rule = useQuery({ queryKey: ["rule", id], enabled: !!id, queryFn: () => api<RuleDetail>(`/detections/rules/${id}`) });
  const results = useQuery({ queryKey: ["rule", id, "results"], enabled: !!id, queryFn: () => api<Page<DetectionResult>>("/detections/results", { params: { rule_id: id, limit: 50 } }) });
  const r = rule.data;
  const latest = r?.versions.reduce<RuleDetail["versions"][number] | undefined>((a, b) => (!a || b.version > a.version ? b : a), undefined);
  const p = precision(stat);
  return (
    <Drawer open={!!id} onClose={onClose} title={r?.name ?? "Detection rule"} subtitle={r && <Mono>{r.rule_key}</Mono>}>
      {rule.isPending ? <Spinner /> : rule.isError ? <ErrorState error={rule.error} /> : r && (
        <>
          <KeyValue items={[
            ["Severity", <SeverityBadge key="s" value={r.severity} />], ["Category", r.category], ["State", r.enabled ? "Enabled" : "Disabled"],
            ["Current version", latest ? `v${latest.version}, loaded ${dateTime(latest.created_at)}` : "—"],
            [`Detections (${days}d)`, num(stat?.detections ?? 0)], [`Incidents (${days}d)`, num(stat?.incidents ?? 0)],
            ["Analyst verdicts", stat ? `${stat.true_positives} confirmed, ${stat.false_positives} false positive or expected, ${stat.undecided} not reviewed` : "—"],
            ["Precision", p === null ? "No reviewed incidents yet" : `${Math.round(p * 100)}% of reviewed incidents confirmed`],
          ]} />
          <p className="mt-3 rounded-lg bg-sunken px-3 py-2 text-xs text-ink-2">
            False-positive feedback is given on the incident: an analyst proposes a verdict and a lead approves it. Approved verdicts are what this page counts.
          </p>
          <div className="mt-5">
            <Tabs label="Rule details" value={tab} onChange={setTab} tabs={[{ key: "evidence", label: "Recent detections", count: results.data?.total }, { key: "definition", label: "Definition" }]} />
            {tab === "definition" ? (latest ? <><Code>{JSON.stringify(latest.definition, null, 2)}</Code><p className="mt-2 text-xs text-ink-3">SHA-256 <Mono>{latest.definition_sha256}</Mono>. Rules are changed in the repository and loaded by the detection worker; they are not edited here.</p></> : <EmptyState title="No version loaded" />)
              : results.isPending ? <Spinner /> : results.isError ? <ErrorState error={results.error} /> : results.data.items.length === 0 ? <EmptyState title="This rule has not matched yet" /> : (
                <ul className="flex flex-col gap-2">
                  {results.data.items.map((d) => (
                    <li key={d.id} className="rounded-lg border border-line p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                        <span className="tnum">{dateTime(d.matched_at)}</span>
                        <span className="text-ink-2">{num(d.event_count)} events{d.devid && <> · <Mono>{d.devid}</Mono></>}</span>
                        {d.incident_id ? <Link className="font-medium text-accent-ink hover:underline" to={`/incidents/${d.incident_id}`}>Open incident</Link> : <span className="text-xs text-ink-3">No incident (observe only)</span>}
                      </div>
                      {d.details && <details className="mt-2"><summary className="cursor-pointer text-xs text-ink-2">Evidence</summary><div className="mt-1.5"><Code>{JSON.stringify(d.details, null, 2)}</Code></div></details>}
                    </li>
                  ))}
                </ul>
              )}
          </div>
        </>
      )}
    </Drawer>
  );
}

export default function Detections() {
  const f = useFilters(KEYS);
  const v = f.values;
  const days = Number(v.days) || 7;
  const qc = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const rules = useQuery({ queryKey: ["rules"], queryFn: () => api<Page<Rule>>("/detections/rules", { params: { limit: 200 } }) });
  const stats = useQuery({ queryKey: ["rules", "stats", days], queryFn: () => api<RuleStats>("/detections/rule-stats", { params: { days } }), refetchInterval: 60_000 });

  const rows = useMemo<Row[]>(() => {
    const by = new Map((stats.data?.items ?? []).map((s) => [s.rule_id, s]));
    const needle = v.q.toLowerCase();
    return (rules.data?.items ?? []).map((r) => ({ ...r, stat: by.get(r.id) }))
      .filter((r) => (!needle || r.name.toLowerCase().includes(needle) || r.rule_key.toLowerCase().includes(needle))
        && (!v.category || r.category === v.category) && (!v.enabled || String(r.enabled) === v.enabled));
  }, [rules.data, stats.data, v.q, v.category, v.enabled]);
  const categories = useMemo(() => [...new Set((rules.data?.items ?? []).map((r) => r.category))].sort(), [rules.data]);
  const totals = (stats.data?.items ?? []).reduce((a, s) => ({ d: a.d + s.detections, i: a.i + s.incidents, fp: a.fp + s.false_positives }), { d: 0, i: 0, fp: 0 });

  const columns = useMemo<Column<Row>[]>(() => [
    { id: "name", header: "Rule", cell: (r) => <div className="min-w-0"><p className="font-medium">{r.name}</p><Mono className="text-ink-3">{r.rule_key}</Mono></div>, sort: (r) => r.name },
    { id: "sev", header: "Severity", cell: (r) => <SeverityBadge value={r.severity} />, sort: (r) => SEV_ORDER.indexOf(r.severity) },
    { id: "cat", header: "Category", hideBelow: "lg", cell: (r) => title(r.category), sort: (r) => r.category },
    { id: "det", header: "Triggers", align: "right", cell: (r) => num(r.stat?.detections ?? 0), sort: (r) => r.stat?.detections ?? 0 },
    { id: "inc", header: "Incidents", align: "right", hideBelow: "md", cell: (r) => num(r.stat?.incidents ?? 0), sort: (r) => r.stat?.incidents ?? 0 },
    { id: "fp", header: "False positives", align: "right", hideBelow: "md", cell: (r) => num(r.stat?.false_positives ?? 0), sort: (r) => r.stat?.false_positives ?? 0 },
    { id: "prec", header: "Precision", align: "right", hideBelow: "lg", cell: (r) => { const p = precision(r.stat); return p === null ? <span className="text-ink-3">not reviewed</span> : `${Math.round(p * 100)}%`; }, sort: (r) => precision(r.stat) },
    { id: "last", header: "Last triggered", hideBelow: "xl", cell: (r) => <span className="whitespace-nowrap text-ink-2">{ago(r.stat?.last_matched_at)}</span>, sort: (r) => r.stat?.last_matched_at },
    { id: "on", header: "State", cell: (r) => <Toggle rule={r} onChanged={() => void qc.invalidateQueries({ queryKey: ["rules"] })} /> },
  ], [qc]);

  return (
    <>
      <PageHeader title="Threat detection" description="Deterministic rules evaluated on the event stream. Figures count detections, the incidents they opened and the verdicts leads approved." />
      <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile label="Rules enabled" value={rules.data ? rules.data.items.filter((r) => r.enabled).length : undefined} loading={rules.isPending} detail={rules.data && `of ${rules.data.total}`} />
        <StatTile label={`Triggers (${days}d)`} value={totals.d} loading={stats.isPending} />
        <StatTile label={`Incidents opened (${days}d)`} value={totals.i} loading={stats.isPending} />
        <StatTile label={`False positives (${days}d)`} value={totals.fp} loading={stats.isPending} detail="Approved verdicts" />
      </div>
      <FilterBar active={f.active} onReset={() => f.replaceAll({})}>
        <Select aria-label="Statistics window" className="w-40" value={String(days)} onChange={(e) => f.set({ days: e.target.value === "7" ? "" : e.target.value })}>
          <option value="1">Last 24 hours</option><option value="7">Last 7 days</option><option value="30">Last 30 days</option><option value="90">Last 90 days</option>
        </Select>
        <SearchInput label="Search rules" placeholder="Search rules…" value={v.q} onChange={(q) => f.set({ q })} />
        <Select aria-label="Category" className="w-44" value={v.category} onChange={(e) => f.set({ category: e.target.value })}>
          <option value="">Any category</option>{categories.map((c) => <option key={c} value={c}>{title(c)}</option>)}
        </Select>
        <Select aria-label="State" className="w-36" value={v.enabled} onChange={(e) => f.set({ enabled: e.target.value })}>
          <option value="">Any state</option><option value="true">Enabled</option><option value="false">Disabled</option>
        </Select>
        <div className="ml-auto"><SavedViews page="detections" current={v} onApply={f.replaceAll} /></div>
      </FilterBar>
      <Card pad={false}>
        {rules.isPending ? <Spinner label="Loading rules" /> : rules.isError ? <ErrorState error={rules.error} retry={() => void rules.refetch()} /> : (
          <DataTable caption="Detection rules" columns={columns} rows={rows} rowKey={(r) => r.id} onRowClick={(r) => setSelected(r.id)} initialSort={{ id: "det", desc: true }} fetching={stats.isFetching && !stats.isPending}
            empty={<EmptyState title={rules.data.total === 0 ? "No rules loaded" : "No rules match"}>{rules.data.total === 0 ? "The detection worker registers the rule pack when it starts." : "Remove a filter to see more rules."}</EmptyState>} />
        )}
        {stats.isError && <p className="border-t border-line px-3 py-2 text-xs text-critical">Rule statistics could not be loaded; counts show as zero.</p>}
      </Card>
      <RuleDrawer id={selected} stat={stats.data?.items.find((s) => s.rule_id === selected)} days={days} onClose={() => setSelected(null)} />
    </>
  );
}
