import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BadgeCheck, CircleHelp } from "lucide-react";
import { useState } from "react";
import { api } from "../api/client";
import type { InvestigationDetail } from "../api/types";
import { Can } from "../auth/AuthContext";
import { dateTime, duration, num, title } from "../lib/format";
import { AiStatusBadge, AssessmentBadge, ReviewBadge, SeverityBadge } from "./domain";
import { useToast } from "./toast";
import { Badge, Button, Code, EmptyState, ErrorState, KeyValue, Mono, Spinner, Textarea } from "./ui";

function Section({ heading, children }: { heading: string; children: React.ReactNode }) {
  return <section className="mt-5"><h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-3">{heading}</h3>{children}</section>;
}
const seconds = (a: string | null, b: string | null) => (a && b ? Math.max(0, (new Date(b).getTime() - new Date(a).getTime()) / 1000) : null);

/** One AI investigation: explanation, findings with their evidence, tool calls, and the analyst's verdict on it. */
export function InvestigationView({ id }: { id: string }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const q = useQuery({
    queryKey: ["investigation", id],
    queryFn: () => api<InvestigationDetail>(`/ai/investigations/${id}`),
    refetchInterval: (query) => (["queued", "running"].includes(query.state.data?.status ?? "") ? 5000 : false),
  });
  const review = useMutation({
    mutationFn: (decision: "accepted" | "rejected") => api<InvestigationDetail>(`/ai/investigations/${id}/review`, { method: "POST", body: { decision, note: note.trim() || null } }),
    onSuccess: (r) => { toast.success(`Investigation ${r.review_status}`); void qc.invalidateQueries({ queryKey: ["investigation"] }); void qc.invalidateQueries({ queryKey: ["investigations"] }); },
    onError: (e) => toast.error("Review not saved", e),
  });
  if (q.isPending) return <Spinner label="Loading investigation" />;
  if (q.isError) return <ErrorState error={q.error} retry={() => void q.refetch()} />;
  const inv = q.data;
  const sub = inv.output?.submission ?? null;
  const validated = new Set(inv.evidence.filter((e) => e.validated).map((e) => e.event_id));

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <AiStatusBadge value={inv.status} />
        {inv.status === "completed" && <ReviewBadge value={inv.review_status} />}
        <Badge tone="neutral">{inv.trigger === "auto" ? "Started automatically" : "Requested by an analyst"}</Badge>
      </div>
      <KeyValue items={[
        ["Model used", inv.model_id ? <Mono>{inv.model_id}</Mono> : "—"],
        ["Prompt version", inv.prompt_version ?? "—"],
        ["Requested", dateTime(inv.created_at)],
        ["Execution duration", inv.status === "queued" ? "Waiting in the queue" : inv.status === "running" ? "Running" : duration(seconds(inv.started_at, inv.completed_at))],
        ["Tokens", inv.input_tokens !== null ? `${num(inv.input_tokens)} in, ${num(inv.output_tokens)} out` : "—"],
      ]} />

      {inv.status === "queued" || inv.status === "running" ? (
        <p className="mt-4 rounded-lg bg-sunken px-3 py-2 text-sm text-ink-2">The investigation is {inv.status}. This panel refreshes by itself.</p>
      ) : inv.status !== "completed" ? (
        <p role="alert" className="mt-4 rounded-lg bg-critical-wash px-3 py-2 text-sm text-ink">The investigation did not finish: {inv.error ?? title(inv.status)}.</p>
      ) : (
        <>
          <Section heading="AI explanation">
            <div className="mb-2 flex flex-wrap items-center gap-2 text-sm">
              <AssessmentBadge value={inv.assessment} />
              <span className="text-ink-2">Confidence</span><Badge tone="neutral">{title(inv.confidence ?? "unknown")}</Badge>
              <span className="text-ink-2">Suggested severity</span><SeverityBadge value={inv.suggested_severity} />
            </div>
            <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink">{inv.summary ?? sub?.summary ?? "No summary was returned."}</p>
            <p className="mt-2 text-xs text-ink-3">This is the model's assessment. It does not change the incident: severity and verdict are decided by analysts.</p>
          </Section>

          {!!sub?.findings?.length && (
            <Section heading="Findings">
              <ul className="flex flex-col gap-2">
                {sub.findings.map((f, i) => (
                  <li key={i} className="rounded-lg border border-line p-3">
                    <p className="text-sm font-medium text-ink">{f.title}</p>
                    <p className="mt-0.5 whitespace-pre-wrap text-sm text-ink-2">{f.detail}</p>
                    {!!f.event_ids?.length && (
                      <p className="mt-1.5 flex flex-wrap gap-1.5">
                        {f.event_ids.map((e) => (
                          <span key={e} title={validated.has(e) ? "A tool returned this event during the investigation" : "Not returned by any tool: treat as unsupported"}
                            className="inline-flex items-center gap-1 rounded bg-sunken px-1.5 py-0.5 font-mono text-[11px] text-ink-2">
                            {validated.has(e) ? <BadgeCheck className="size-3 text-good" aria-label="validated" /> : <CircleHelp className="size-3 text-critical" aria-label="not validated" />}{e}
                          </span>
                        ))}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            </Section>
          )}

          <Section heading={`Evidence (${inv.evidence.length})`}>
            {inv.evidence.length === 0 ? <EmptyState title="The model cited no events" /> : (
              <ul className="flex flex-col divide-y divide-line rounded-lg border border-line">
                {inv.evidence.map((e, i) => (
                  <li key={i} className="flex items-start gap-2 px-3 py-2 text-sm">
                    {e.validated ? <BadgeCheck className="mt-0.5 size-4 shrink-0 text-good" aria-hidden /> : <CircleHelp className="mt-0.5 size-4 shrink-0 text-critical" aria-hidden />}
                    <div className="min-w-0"><p className="text-ink">{e.claim}</p>
                      <p className="text-xs text-ink-3"><Mono>{e.event_id}</Mono> · {e.validated ? "validated against tool output" : "not validated"}</p></div>
                  </li>
                ))}
              </ul>
            )}
          </Section>

          {!!sub?.timeline?.length && <Section heading="Timeline from the evidence"><ol className="flex flex-col gap-1.5 border-l border-line pl-4 text-sm">{sub.timeline.map((t, i) => <li key={i}><span className="tnum text-ink-2">{dateTime(t.ts)}</span> — {t.description}</li>)}</ol></Section>}
          {!!sub?.recommended_actions?.length && <Section heading="Recommended actions"><ul className="flex flex-col gap-2">{sub.recommended_actions.map((a, i) => <li key={i} className="text-sm"><Badge tone="accent">{title(a.kind ?? "investigate")}</Badge> <span className="font-medium">{a.action}</span><p className="text-ink-2">{a.rationale}</p></li>)}</ul></Section>}
          {!!sub?.alternative_explanations?.length && <Section heading="Alternative explanations"><ul className="list-disc pl-5 text-sm text-ink-2">{sub.alternative_explanations.map((a, i) => <li key={i}>{a}</li>)}</ul></Section>}
          {!!sub?.missing_evidence?.length && <Section heading="Missing evidence"><ul className="list-disc pl-5 text-sm text-ink-2">{sub.missing_evidence.map((a, i) => <li key={i}>{a}</li>)}</ul></Section>}

          <Section heading="Analyst review">
            {inv.review_status !== "pending" ? (
              <p className="text-sm text-ink">{title(inv.review_status)} on {dateTime(inv.reviewed_at)}{inv.review_note && <span className="text-ink-2"> — “{inv.review_note}”</span>}</p>
            ) : (
              <Can permission="ai.review" fallback={<p className="text-sm text-ink-2">Awaiting review by an analyst or lead.</p>}>
                <Textarea aria-label="Review note" placeholder="Optional note: what was right or wrong in this analysis" rows={2} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
                <div className="mt-2 flex gap-2">
                  <Button variant="primary" busy={review.isPending && review.variables === "accepted"} onClick={() => review.mutate("accepted")}>Accept analysis</Button>
                  <Button busy={review.isPending && review.variables === "rejected"} onClick={() => review.mutate("rejected")}>Reject analysis</Button>
                </div>
              </Can>
            )}
          </Section>
        </>
      )}

      {inv.tool_calls.length > 0 && (
        <Section heading={`Tool calls (${inv.tool_calls.length})`}>
          <ul className="flex flex-col divide-y divide-line rounded-lg border border-line">
            {inv.tool_calls.map((t) => (
              <li key={t.sequence} className="px-3 py-2 text-sm">
                <details>
                  <summary className="flex cursor-pointer flex-wrap items-center gap-2">
                    <span className="tnum text-ink-3">{t.sequence}.</span><Mono>{t.tool_name}</Mono>
                    <Badge tone={t.status === "ok" ? "good" : "critical"}>{t.status}</Badge>
                    <span className="tnum ml-auto text-xs text-ink-3">{t.duration_ms !== null ? `${num(t.duration_ms)} ms` : ""}</span>
                  </summary>
                  <div className="mt-2 flex flex-col gap-2"><Code>{JSON.stringify(t.arguments, null, 2)}</Code>{t.result_summary && <p className="text-xs text-ink-2">{t.result_summary}</p>}</div>
                </details>
              </li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  );
}
