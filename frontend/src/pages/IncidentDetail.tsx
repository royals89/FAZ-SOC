import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Bot } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { api, ApiError } from "../api/client";
import { useInventory } from "../api/hooks";
import type { Decision, DecisionKind, DetectionResult, EventLink, History, Incident, IncidentStatus, Investigation, Note, Page, Severity, UserRef } from "../api/types";
import { SEVERITIES, STATUSES } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { AiStatusBadge, AssessmentBadge, ReviewBadge, SeverityBadge, StatusBadge } from "../components/domain";
import { InvestigationView } from "../components/InvestigationView";
import { useToast } from "../components/toast";
import { Badge, Button, Card, Code, Drawer, EmptyState, ErrorState, Field, KeyValue, Mono, Select, Spinner, Tabs, Textarea } from "../components/ui";
import { ago, dateTime, num, person, title } from "../lib/format";

type Tab = "timeline" | "evidence" | "ai" | "notes" | "decisions" | "history";
const DECISIONS: { key: DecisionKind; label: string }[] = [
  { key: "true_positive", label: "True positive" }, { key: "false_positive", label: "False positive" },
  { key: "benign_expected", label: "Benign, expected activity" }, { key: "escalated", label: "Escalated" },
];
const ACTION_LABEL: Record<string, string> = {
  "incident.create": "Incident created", "incident.update": "Incident updated", "incident.assign": "Assigned", "incident.unassign": "Assignment removed",
  "incident.note": "Note added", "incident.link_event": "Event linked", "decision.propose": "Verdict proposed", "decision.review": "Verdict reviewed",
};

function useIncidentData(id: string) {
  const { can } = useAuth();
  const notes = useQuery({ queryKey: ["incident", id, "notes"], queryFn: () => api<Page<Note>>(`/incidents/${id}/notes`, { params: { limit: 200 } }) });
  const events = useQuery({ queryKey: ["incident", id, "events"], queryFn: () => api<Page<EventLink>>(`/incidents/${id}/events`, { params: { limit: 200 } }) });
  const decisions = useQuery({ queryKey: ["incident", id, "decisions"], queryFn: () => api<Decision[]>(`/incidents/${id}/decisions`) });
  const history = useQuery({ queryKey: ["incident", id, "history"], queryFn: () => api<History[]>(`/incidents/${id}/history`) });
  const detections = useQuery({ queryKey: ["incident", id, "detections"], enabled: can("detection.read"), queryFn: () => api<Page<DetectionResult>>("/detections/results", { params: { incident_id: id, limit: 50 } }) });
  const investigations = useQuery({
    queryKey: ["investigations", "incident", id], enabled: can("ai.read"),
    queryFn: () => api<Page<Investigation>>("/ai/investigations", { params: { incident_id: id, limit: 20 } }),
    refetchInterval: (q) => (q.state.data?.items.some((i) => i.status === "queued" || i.status === "running") ? 5000 : false),
  });
  return { notes, events, decisions, history, detections, investigations };
}

function Changes({ details }: { details: Record<string, unknown> | null }) {
  if (!details) return null;
  const changes = details.changes as Record<string, { from?: unknown; to?: unknown } | unknown> | undefined;
  if (changes && typeof changes === "object") {
    return (
      <ul className="mt-1 text-xs text-ink-2">
        {Object.entries(changes).map(([k, c]) => {
          const pair = c as { from?: unknown; to?: unknown; old?: unknown; new?: unknown };
          const before = pair?.from ?? pair?.old, after = pair?.to ?? pair?.new;
          return <li key={k}>{title(k)}: {before !== undefined ? <><Mono>{String(before)}</Mono> → </> : null}<Mono>{String(after ?? JSON.stringify(c))}</Mono></li>;
        })}
      </ul>
    );
  }
  const flat = Object.entries(details).filter(([, v]) => v !== null && typeof v !== "object");
  return flat.length ? <p className="mt-1 text-xs text-ink-2">{flat.map(([k, v]) => `${title(k)}: ${String(v)}`).join(" · ")}</p> : null;
}

export default function IncidentDetail() {
  const { id = "" } = useParams();
  const { me, can } = useAuth();
  const inv = useInventory();
  const toast = useToast();
  const qc = useQueryClient();
  const [tab, setTab] = useState<Tab>("timeline");
  const [note, setNote] = useState("");
  const [verdict, setVerdict] = useState<DecisionKind>("true_positive");
  const [rationale, setRationale] = useState("");
  const [openInv, setOpenInv] = useState<string | null>(null);

  const incident = useQuery({ queryKey: ["incident", id], queryFn: () => api<Incident>(`/incidents/${id}`) });
  const d = useIncidentData(id);
  const assignable = useQuery({ queryKey: ["assignable"], enabled: can("incident.assign"), staleTime: 300_000, queryFn: () => api<UserRef[]>("/users/assignable") });
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["incident", id] }); void qc.invalidateQueries({ queryKey: ["incidents"] }); };
  const failed = (what: string) => (e: unknown) => {
    toast.error(what, e);
    if (e instanceof ApiError && e.code === "version_conflict") refresh();
  };

  const update = useMutation({
    mutationFn: (patch: { status?: IncidentStatus; severity?: Severity }) => api<Incident>(`/incidents/${id}`, { method: "PATCH", body: { version: incident.data!.version, ...patch } }),
    onSuccess: () => { toast.success("Incident updated"); refresh(); }, onError: failed("Incident not updated"),
  });
  const assign = useMutation({
    mutationFn: (assignee: string) => assignee ? api<Incident>(`/incidents/${id}/assign`, { method: "POST", body: { assignee_id: assignee } }) : api<Incident>(`/incidents/${id}/assignment`, { method: "DELETE" }),
    onSuccess: (i) => { toast.success(i.assignee ? `Assigned to ${person(i.assignee)}` : "Assignment removed"); refresh(); }, onError: failed("Assignment not changed"),
  });
  const addNote = useMutation({
    mutationFn: () => api<Note>(`/incidents/${id}/notes`, { method: "POST", body: { body: note.trim() } }),
    onSuccess: () => { setNote(""); toast.success("Note added"); refresh(); }, onError: failed("Note not added"),
  });
  const propose = useMutation({
    mutationFn: () => api<Decision>(`/incidents/${id}/decisions`, { method: "POST", body: { decision: verdict, rationale: rationale.trim() } }),
    onSuccess: () => { setRationale(""); toast.success("Verdict proposed", "A lead reviews it before it counts."); refresh(); }, onError: failed("Verdict not proposed"),
  });
  const reviewDecision = useMutation({
    mutationFn: (v: { decision: string; approve: boolean }) => api<Decision>(`/incidents/${id}/decisions/${v.decision}/review`, { method: "POST", body: { approve: v.approve } }),
    onSuccess: (r) => { toast.success(`Verdict ${r.status}`); refresh(); }, onError: failed("Review not saved"),
  });
  const requestAi = useMutation({
    mutationFn: () => api<Investigation>("/ai/investigations", { method: "POST", body: { incident_id: id } }),
    onSuccess: () => { toast.success("AI investigation requested"); void qc.invalidateQueries({ queryKey: ["investigations"] }); setTab("ai"); },
    onError: (e) => toast.error(e instanceof ApiError && e.code === "ai_not_configured" ? "AI investigation is not deployed" : "Investigation not requested", e),
  });

  if (incident.isPending) return <Spinner label="Loading incident" />;
  if (incident.isError) return <ErrorState error={incident.error} retry={() => void incident.refetch()} />;
  const inc = incident.data;
  const mine = inc.assignee?.id === me?.id;
  const canEdit = can("incident.update_any") || (can("incident.update_assigned") && mine);
  const canPropose = can("decision.propose") && canEdit;
  const busy = update.isPending;

  type Entry = { at: string; who: string; what: string; body?: React.ReactNode; key: string };
  const timeline: Entry[] = [
    ...(d.history.data ?? []).filter((h) => h.action !== "incident.note").map((h) => ({ key: `h${h.id}`, at: h.occurred_at, who: h.actor_label, what: ACTION_LABEL[h.action] ?? title(h.action), body: <Changes details={h.details} /> })),
    ...(d.notes.data?.items ?? []).map((n) => ({ key: `n${n.id}`, at: n.created_at, who: person(n.author), what: "Note", body: <p className="mt-1 whitespace-pre-wrap text-sm text-ink">{n.body}</p> })),
    ...(d.investigations.data?.items ?? []).filter((i) => i.completed_at).map((i) => ({ key: `a${i.id}`, at: i.completed_at!, who: "AI investigation", what: `Investigation ${title(i.status)}`, body: i.summary ? <p className="mt-1 line-clamp-2 text-sm text-ink-2">{i.summary}</p> : undefined })),
  ].sort((a, b) => b.at.localeCompare(a.at));

  return (
    <>
      <Link to="/incidents" className="mb-3 inline-flex items-center gap-1 text-sm text-ink-2 hover:text-ink"><ArrowLeft className="size-3.5" />Incidents</Link>
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-2"><Mono className="text-ink-2">{inc.reference}</Mono><SeverityBadge value={inc.severity} /><StatusBadge value={inc.status} /><Badge tone="neutral">{inc.source === "detection" ? "Opened by detection" : "Opened manually"}</Badge></p>
          <h1 className="mt-1 text-xl font-semibold tracking-tight text-ink">{inc.title}</h1>
        </div>
        {can("ai.request") && <Button busy={requestAi.isPending} onClick={() => requestAi.mutate()}><Bot className="size-4" />Request AI investigation</Button>}
      </div>

      <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="min-w-0">
          <Card>
            <Tabs label="Incident sections" value={tab} onChange={setTab} tabs={[
              { key: "timeline", label: "Timeline" }, { key: "evidence", label: "Evidence", count: inc.event_count },
              { key: "ai", label: "AI analysis", count: d.investigations.data?.total }, { key: "notes", label: "Notes", count: d.notes.data?.total },
              { key: "decisions", label: "Analyst decisions", count: d.decisions.data?.length }, { key: "history", label: "Audit history", count: d.history.data?.length },
            ]} />

            {tab === "timeline" && (d.history.isPending ? <Spinner /> : timeline.length === 0 ? <EmptyState title="Nothing recorded yet" /> : (
              <ol className="flex flex-col gap-4 border-l border-line pl-4">
                {timeline.map((e) => (
                  <li key={e.key} className="relative">
                    <span className="absolute -left-[21px] top-1.5 size-2 rounded-full border-2 border-surface bg-line-strong" aria-hidden />
                    <p className="text-sm"><span className="font-medium text-ink">{e.what}</span> <span className="text-ink-2">by {e.who}</span></p>
                    <p className="tnum text-xs text-ink-3" title={dateTime(e.at)}>{dateTime(e.at)} · {ago(e.at)}</p>
                    {e.body}
                  </li>
                ))}
              </ol>
            ))}

            {tab === "evidence" && (
              <div className="flex flex-col gap-5">
                <section>
                  <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-3">Detections</h3>
                  {!can("detection.read") ? <p className="text-sm text-ink-2">Your role cannot read detection results.</p> : d.detections.isPending ? <Spinner /> : !d.detections.data?.items.length ? <p className="text-sm text-ink-2">No detection is linked to this incident.</p> : (
                    <ul className="flex flex-col gap-2">{d.detections.data.items.map((r) => (
                      <li key={r.id} className="rounded-lg border border-line p-3 text-sm">
                        <p className="flex flex-wrap justify-between gap-2"><span className="tnum">{dateTime(r.matched_at)}</span><span className="text-ink-2">{num(r.event_count)} events{r.devid && <> · <Mono>{r.devid}</Mono></>}</span></p>
                        {r.details && <details className="mt-1.5"><summary className="cursor-pointer text-xs text-ink-2">What matched</summary><div className="mt-1.5"><Code>{JSON.stringify(r.details, null, 2)}</Code></div></details>}
                      </li>))}</ul>
                  )}
                </section>
                <section>
                  <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-3">Related events ({num(inc.event_count)})</h3>
                  {d.events.isPending ? <Spinner /> : d.events.isError ? <ErrorState error={d.events.error} /> : d.events.data.items.length === 0 ? <EmptyState title="No events linked" /> : (
                    <ul className="flex flex-col divide-y divide-line rounded-lg border border-line">{d.events.data.items.map((e) => (
                      <li key={e.id} className="px-3 py-2 text-sm">
                        <p className="flex flex-wrap items-center justify-between gap-2"><Mono>{e.event_id}</Mono><span className="tnum text-xs text-ink-2">{dateTime(e.event_ts)}{e.devid && <> · {e.devid}</>}</span></p>
                        {e.summary && <p className="mt-0.5 break-all text-xs text-ink-2">{Object.entries(e.summary).filter(([, v]) => v !== null && typeof v !== "object").map(([k, v]) => `${k}=${String(v)}`).join("  ")}</p>}
                      </li>))}</ul>
                  )}
                </section>
              </div>
            )}

            {tab === "ai" && (!can("ai.read") ? <EmptyState title="Your role cannot read AI investigations" /> : d.investigations.isPending ? <Spinner /> : d.investigations.isError ? <ErrorState error={d.investigations.error} /> : d.investigations.data.items.length === 0 ? (
              <EmptyState title="No AI investigation for this incident" icon={<Bot className="size-6" />}>{can("ai.request") ? "Request one with the button above. It reads the evidence with read-only tools and returns an assessment for review." : "An analyst can request one."}</EmptyState>
            ) : (
              <ul className="flex flex-col gap-2">{d.investigations.data.items.map((i) => (
                <li key={i.id}><button type="button" onClick={() => setOpenInv(i.id)} className="w-full rounded-lg border border-line p-3 text-left transition hover:border-line-strong hover:bg-sunken">
                  <span className="flex flex-wrap items-center gap-2"><AiStatusBadge value={i.status} />{i.status === "completed" && <><AssessmentBadge value={i.assessment} /><ReviewBadge value={i.review_status} /></>}<span className="ml-auto text-xs text-ink-3">{ago(i.created_at)}</span></span>
                  {i.summary && <span className="mt-1.5 line-clamp-3 block text-sm text-ink-2">{i.summary}</span>}
                  {i.error && <span className="mt-1.5 block text-sm text-critical">{i.error}</span>}
                </button></li>))}</ul>
            ))}

            {tab === "notes" && (
              <div className="flex flex-col gap-3">
                {canEdit ? (
                  <form onSubmit={(e) => { e.preventDefault(); if (note.trim()) addNote.mutate(); }}>
                    <Textarea aria-label="New note" placeholder="Add a note for the team…" rows={3} maxLength={10000} value={note} onChange={(e) => setNote(e.target.value)} />
                    <div className="mt-2 flex justify-end"><Button type="submit" variant="primary" busy={addNote.isPending} disabled={!note.trim()}>Add note</Button></div>
                  </form>
                ) : <p className="rounded-lg bg-sunken px-3 py-2 text-xs text-ink-2">{can("incident.update_assigned") ? "Only the assigned analyst or a lead can add notes to this incident." : "Your role is read-only."}</p>}
                {d.notes.isPending ? <Spinner /> : d.notes.data?.items.length === 0 ? <EmptyState title="No notes yet" /> : (
                  <ul className="flex flex-col gap-2">{d.notes.data?.items.map((n) => (
                    <li key={n.id} className="rounded-lg border border-line p-3"><p className="text-xs text-ink-2"><span className="font-medium text-ink">{person(n.author)}</span> · {dateTime(n.created_at)}</p><p className="mt-1 whitespace-pre-wrap text-sm">{n.body}</p></li>))}</ul>
                )}
              </div>
            )}

            {tab === "decisions" && (
              <div className="flex flex-col gap-3">
                {canPropose && (
                  <form className="rounded-lg border border-line p-3" onSubmit={(e) => { e.preventDefault(); if (rationale.trim()) propose.mutate(); }}>
                    <div className="grid gap-3 sm:grid-cols-[14rem_1fr]">
                      <Field label="Verdict">{(fid) => <Select id={fid} value={verdict} onChange={(e) => setVerdict(e.target.value as DecisionKind)}>{DECISIONS.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}</Select>}</Field>
                      <Field label="Rationale" hint="A lead approves or rejects the verdict. Approved false positives feed the rule statistics.">{(fid) => <Textarea id={fid} rows={2} maxLength={10000} value={rationale} onChange={(e) => setRationale(e.target.value)} />}</Field>
                    </div>
                    <div className="mt-2 flex justify-end"><Button type="submit" variant="primary" busy={propose.isPending} disabled={!rationale.trim()}>Propose verdict</Button></div>
                  </form>
                )}
                {d.decisions.isPending ? <Spinner /> : d.decisions.isError ? <ErrorState error={d.decisions.error} /> : d.decisions.data.length === 0 ? <EmptyState title="No verdict proposed yet" /> : (
                  <ul className="flex flex-col gap-2">{d.decisions.data.map((x) => (
                    <li key={x.id} className="rounded-lg border border-line p-3">
                      <p className="flex flex-wrap items-center gap-2 text-sm"><span className="font-medium">{DECISIONS.find((k) => k.key === x.decision)?.label ?? title(x.decision)}</span><ReviewBadge value={x.status} /><span className="ml-auto text-xs text-ink-3">{person(x.proposer)} · {dateTime(x.created_at)}</span></p>
                      <p className="mt-1 whitespace-pre-wrap text-sm text-ink-2">{x.rationale}</p>
                      {x.reviewer && <p className="mt-1 text-xs text-ink-3">Reviewed by {person(x.reviewer)} on {dateTime(x.reviewed_at)}{x.review_comment && ` — ${x.review_comment}`}</p>}
                      {x.status === "pending" && can("decision.approve") && (
                        <div className="mt-2 flex gap-2">
                          <Button size="sm" variant="primary" disabled={reviewDecision.isPending} onClick={() => reviewDecision.mutate({ decision: x.id, approve: true })}>Approve</Button>
                          <Button size="sm" disabled={reviewDecision.isPending} onClick={() => reviewDecision.mutate({ decision: x.id, approve: false })}>Reject</Button>
                        </div>
                      )}
                    </li>))}</ul>
                )}
              </div>
            )}

            {tab === "history" && (d.history.isPending ? <Spinner /> : d.history.isError ? <ErrorState error={d.history.error} /> : d.history.data.length === 0 ? <EmptyState title="No audit entries" /> : (
              <ul className="flex flex-col divide-y divide-line">{d.history.data.map((h) => (
                <li key={h.id} className="py-2 text-sm"><p className="flex flex-wrap items-center gap-2"><Mono>{h.action}</Mono><Badge tone={h.outcome === "success" ? "good" : "critical"}>{h.outcome}</Badge><span className="ml-auto tnum text-xs text-ink-3">{dateTime(h.occurred_at)}</span></p>
                  <p className="text-xs text-ink-2">{h.actor_label}</p><Changes details={h.details} /></li>))}</ul>
            ))}
          </Card>
        </div>

        <aside className="flex flex-col gap-3">
          <Card title="Workflow">
            <div className="flex flex-col gap-3">
              <Field label="Status" hint={canEdit ? undefined : "Only the assigned analyst or a lead can change this"}>{(fid) => (
                <Select id={fid} value={inc.status} disabled={!canEdit || busy} onChange={(e) => update.mutate({ status: e.target.value as IncidentStatus })}>{STATUSES.map((s) => <option key={s} value={s}>{title(s)}</option>)}</Select>)}</Field>
              <Field label="Severity">{(fid) => (
                <Select id={fid} value={inc.severity} disabled={!canEdit || busy} onChange={(e) => update.mutate({ severity: e.target.value as Severity })}>{SEVERITIES.map((s) => <option key={s} value={s}>{title(s)}</option>)}</Select>)}</Field>
              <Field label="Owner">{(fid) => can("incident.assign") ? (
                <Select id={fid} value={inc.assignee?.id ?? ""} disabled={assign.isPending || assignable.isPending} onChange={(e) => assign.mutate(e.target.value)}>
                  <option value="">Unassigned</option>
                  {inc.assignee && !assignable.data?.some((u) => u.id === inc.assignee!.id) && <option value={inc.assignee.id}>{person(inc.assignee)}</option>}
                  {(assignable.data ?? []).map((u) => <option key={u.id} value={u.id}>{person(u)}</option>)}
                </Select>
              ) : <p id={fid} className="text-sm">{person(inc.assignee)}</p>}</Field>
            </div>
          </Card>
          <Card title="Details">
            <KeyValue items={[
              ["Site", inv.siteCode(inc.site_id) ?? "—"], ["Firewall", inv.firewallLabel(inc.firewall_id) ?? "—"], ["Category", inc.category ? title(inc.category) : "—"],
              ["Created", dateTime(inc.created_at)], ["Last updated", ago(inc.updated_at)], ["First event", dateTime(inc.first_event_at)], ["Last event", dateTime(inc.last_event_at)],
              ["Closed", dateTime(inc.closed_at)], ["Related events", num(inc.event_count)],
            ]} />
            {inc.description && <p className="mt-3 whitespace-pre-wrap border-t border-line pt-3 text-sm text-ink-2">{inc.description}</p>}
          </Card>
        </aside>
      </div>

      <Drawer open={!!openInv} onClose={() => setOpenInv(null)} title="AI investigation" subtitle={inc.reference}>{openInv && <InvestigationView id={openInv} />}</Drawer>
    </>
  );
}
