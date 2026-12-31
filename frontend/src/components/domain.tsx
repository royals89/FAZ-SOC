// Domain vocabulary rendered one way everywhere: severities, statuses, verdicts.
import type { AiStatus, IncidentStatus } from "../api/types";
import { title } from "../lib/format";
import { Badge, type Tone } from "./ui";

const SEVERITY_TONE: Record<string, Tone> = {
  critical: "critical", high: "serious", medium: "warning", low: "accent", informational: "neutral",
  // FortiGate log levels and UTM severities, as they arrive in events
  emergency: "critical", alert: "critical", error: "serious", warning: "warning", notice: "accent",
  information: "neutral", info: "neutral", debug: "neutral",
};
export const severityTone = (s: string | null | undefined): Tone => SEVERITY_TONE[s ?? ""] ?? "neutral";
export const severityColor = (s: string): string => ({ critical: "var(--critical)", serious: "var(--serious)", warning: "var(--warning)", accent: "var(--accent)", neutral: "var(--neutral)", good: "var(--good)" })[severityTone(s)];

export function SeverityBadge({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="text-ink-3">—</span>;
  return <Badge tone={severityTone(value)}>{title(value)}</Badge>;
}

const STATUS_TONE: Record<IncidentStatus, Tone> = { new: "critical", triaged: "warning", investigating: "accent", contained: "accent", resolved: "good", closed: "neutral" };
export function StatusBadge({ value }: { value: IncidentStatus }) {
  return <Badge tone={STATUS_TONE[value] ?? "neutral"}>{title(value)}</Badge>;
}

const AI_TONE: Record<AiStatus, Tone> = { queued: "neutral", running: "accent", completed: "good", failed: "critical", timed_out: "serious" };
export function AiStatusBadge({ value }: { value: AiStatus }) {
  return <Badge tone={AI_TONE[value] ?? "neutral"}>{title(value)}</Badge>;
}

const ASSESSMENT_TONE: Record<string, Tone> = { likely_malicious: "critical", suspicious: "serious", likely_benign: "good", inconclusive: "neutral" };
export function AssessmentBadge({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="text-ink-3">—</span>;
  return <Badge tone={ASSESSMENT_TONE[value] ?? "neutral"}>{title(value)}</Badge>;
}

const REVIEW_TONE: Record<string, Tone> = { pending: "warning", accepted: "good", approved: "good", rejected: "critical" };
export function ReviewBadge({ value }: { value: string }) {
  return <Badge tone={REVIEW_TONE[value] ?? "neutral"}>{value === "pending" ? "Awaiting review" : title(value)}</Badge>;
}

export function ActionBadge({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="text-ink-3">—</span>;
  const tone: Tone = /deny|block|drop|reset|fail/i.test(value) ? "critical" : /accept|pass|allow|success|close/i.test(value) ? "good" : "neutral";
  return <Badge tone={tone}>{value}</Badge>;
}

export function HealthBadge({ ok, okLabel = "Healthy", badLabel = "Unavailable", unknown }: { ok: boolean | null; okLabel?: string; badLabel?: string; unknown?: string }) {
  if (ok === null) return <Badge tone="neutral">{unknown ?? "Unknown"}</Badge>;
  return <Badge tone={ok ? "good" : "critical"}>{ok ? okLabel : badLabel}</Badge>;
}
