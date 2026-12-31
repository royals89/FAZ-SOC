// Shapes returned by the backend (backend/soc_backend/api). Kept by hand; the end-to-end tests
// run against the real API, so a drift shows up there.

export type Severity = "informational" | "low" | "medium" | "high" | "critical";
export type IncidentStatus = "new" | "triaged" | "investigating" | "contained" | "resolved" | "closed";
export const SEVERITIES: Severity[] = ["critical", "high", "medium", "low", "informational"];
export const STATUSES: IncidentStatus[] = ["new", "triaged", "investigating", "contained", "resolved", "closed"];
export const OPEN_STATUSES: IncidentStatus[] = ["new", "triaged", "investigating", "contained"];

export interface Page<T> { items: T[]; total: number; limit: number; offset: number }
export interface UserRef { id: string; display_name: string | null; email: string | null }

export interface Me {
  id: string; email: string | null; display_name: string | null; roles: string[]; permissions: string[];
  csrf_token: string; demo_data?: boolean; session_idle_expires_at: string; session_absolute_expires_at: string;
}

export interface TopFirewall { devid: string; name: string | null; firewall_id: string | null; site_code: string | null; events: number }
export interface EventMetrics {
  window_hours: number; events: number;
  by_event_type: Record<string, number>; by_action: Record<string, number>; per_hour: Record<string, number>;
  by_severity?: Record<string, number>; by_device?: Record<string, number>;
  top_firewalls?: TopFirewall[]; top_sites?: { site_code: string; events: number }[];
}
export interface Summary {
  generated_at: string;
  incidents_by_status: Record<string, number>; open_incidents_by_severity: Record<string, number>;
  open_incidents_unassigned: number; incidents_created_24h: number; incidents_created_7d: number;
  decisions_pending_review: number; detections_24h: number;
  firewalls_total: number; firewalls_active: number; firewalls_seen_24h: number; fortianalyzers_active: number;
  event_metrics: EventMetrics | null; event_metrics_status: string; ai_investigations_24h: Record<string, number>;
}
export interface TrendPoint { day: string; created: number; closed: number }

export interface SocEvent {
  event_id: string; "@timestamp": string; device_id?: string; device_name?: string; vdom?: string; log_id?: string;
  event_type?: string; event_subtype?: string; severity?: string; action?: string; user?: string;
  src_ip?: string; dst_ip?: string; src_port?: number; dst_port?: number; service?: string; application?: string;
  policy_id?: string | number; message?: string; log_description?: string;
  raw?: string; extra?: Record<string, unknown>; [k: string]: unknown;
}
export interface EventSearch { items: SocEvent[]; next_cursor: string | null; timed_out: boolean; backend: string }

export interface Incident {
  id: string; reference: string; title: string; description: string | null; severity: Severity; status: IncidentStatus;
  category: string | null; source: string; site_id: string | null; firewall_id: string | null;
  first_event_at: string | null; last_event_at: string | null; closed_at: string | null; version: number;
  created_at: string; updated_at: string; assignee: UserRef | null; event_count: number;
}
export interface Note { id: string; body: string; author: UserRef; created_at: string }
export interface EventLink { id: string; event_id: string; event_ts: string | null; devid: string | null; summary: Record<string, unknown> | null; created_at: string }
export type DecisionKind = "true_positive" | "false_positive" | "benign_expected" | "escalated";
export interface Decision {
  id: string; decision: DecisionKind; rationale: string; status: "pending" | "approved" | "rejected";
  proposer: UserRef; reviewer: UserRef | null; review_comment: string | null; reviewed_at: string | null; created_at: string;
}
export interface History { id: number; occurred_at: string; actor_label: string; action: string; outcome: string; details: Record<string, unknown> | null }

export interface Rule { id: string; rule_key: string; name: string; category: string; severity: Severity; enabled: boolean; last_run_at: string | null; updated_at: string }
export interface RuleVersion { id: string; version: number; definition: Record<string, unknown>; definition_sha256: string; created_at: string }
export interface RuleDetail extends Rule { versions: RuleVersion[] }
export interface RuleStat {
  rule_id: string; rule_key: string; detections: number; events: number; incidents: number; last_matched_at: string | null;
  true_positives: number; false_positives: number; undecided: number;
}
export interface RuleStats { window_days: number; items: RuleStat[] }
export interface DetectionResult {
  id: string; rule_version_id: string; incident_id: string | null; dedup_key: string; devid: string | null;
  matched_at: string; event_count: number; details: Record<string, unknown> | null;
}

export type AiStatus = "queued" | "running" | "completed" | "failed" | "timed_out";
export interface Investigation {
  id: string; incident_id: string; trigger: string; status: AiStatus; model_id: string | null; prompt_version: string | null;
  summary: string | null; error: string | null; suggested_severity: string | null; assessment: string | null;
  confidence: string | null; review_status: "pending" | "accepted" | "rejected"; reviewed_at: string | null;
  started_at: string | null; completed_at: string | null; created_at: string;
}
export interface AiSubmission {
  summary?: string; assessment?: string; suggested_severity?: string; confidence?: string;
  affected_sites?: string[]; affected_firewalls?: string[];
  timeline?: { ts: string; description: string }[];
  findings?: { title: string; detail: string; event_ids?: string[] }[];
  alternative_explanations?: string[]; missing_evidence?: string[];
  recommended_actions?: { action: string; rationale: string; kind?: string }[];
}
export interface InvestigationDetail extends Investigation {
  output: { submission?: AiSubmission | null; validation?: Record<string, unknown>; stop_reason?: string | null } | null;
  input_tokens: number | null; output_tokens: number | null; review_note: string | null;
  evidence: { event_id: string; claim: string; validated: boolean }[];
  tool_calls: { sequence: number; tool_name: string; arguments: Record<string, unknown>; result_summary: string | null; status: string; duration_ms: number | null }[];
}

export interface Site { id: string; code: string; name: string; country: string | null; timezone: string | null; is_active: boolean; created_at: string; updated_at: string }
export interface Firewall {
  id: string; devid: string; name: string | null; site_id: string | null; fortianalyzer_id: string | null; is_active: boolean;
  first_seen_at: string | null; last_seen_at: string | null; created_at: string; updated_at: string; metadata?: Record<string, string>;
}
export interface Faz {
  id: string; faz_id: string; name: string; site_id: string | null; source_cidr: string | null; firmware_version: string | null;
  is_active: boolean; last_seen_at: string | null; created_at: string; updated_at: string;
}

export interface Report { id: string; report_type: string; format: string; status: string; parameters: Record<string, unknown>; schedule_id: string | null; error: string | null; completed_at: string | null; created_at: string; attempts: number; period_start: string | null; period_end: string | null; scheduled_for: string | null; size_bytes: number | null; sha256: string | null; downloadable: boolean }
export interface Schedule { id: string; name: string; report_type: string; format: string; cron_expression: string; timezone: string; parameters: Record<string, unknown>; enabled: boolean; last_run_at: string | null; updated_at: string }

export interface AuditEvent {
  id: number; occurred_at: string; actor_user_id: string | null; actor_label: string; action: string;
  resource_type: string | null; resource_id: string | null; outcome: string; ip: string | null;
  correlation_id: string | null; details: Record<string, unknown> | null;
}
export interface AuditPage { items: AuditEvent[]; next_before_id: number | null }

export interface HealthDetails {
  version: string;
  database: { ok: boolean; schema_revision?: string | null; expected_schema_revision?: string; detail?: string };
  identity_provider: { configured: boolean };
  event_store: { ok: boolean; detail: string };
  ai_investigation: { ok: boolean; detail: string; queued?: number; running?: number; oldest_queued_seconds?: number | null; last_completed_at?: string | null };
  report_worker: { ok: boolean; detail: string; heartbeat_age_seconds?: number; queued?: number; failed_24h?: number; last_completed_at?: string | null };
  stream_clients: number;
}
export type MetricState = "ok" | "info" | "warning" | "critical" | "no_data" | "not_configured";
export interface PlatformMetric { key: string; group: string; label: string; unit: string; value: number | null; at: string | null; state: MetricState; warn: number | null; crit: number | null; lower_is_worse: boolean; series: { t: string; v: number }[] }
export interface PlatformMetrics { generated_at: string; period_seconds: number; metrics: PlatformMetric[] }
export interface ConsumerHealth { consumer: string; stream: string; shards: number; shards_ended: number; last_progress_at: string | null; oldest_event_arrival_at: string | null; lag_seconds: number | null }
export interface Failure { at: string; component: string; reason: string; detail: string | null }
export interface PipelineHealth {
  generated_at: string; consumers: ConsumerHealth[]; dead_letters_24h: Record<string, number>;
  notifications_24h: Record<string, number>; ai_investigations_24h: Record<string, number>; recent_failures: Failure[];
}

export interface Role { name: string; description: string; permissions: string[] }
export interface AdminUser { id: string; email: string | null; display_name: string | null; oidc_subject: string; is_active: boolean; last_login_at: string | null; created_at: string; roles: { role: string; source: string }[] }
export interface ConfigItem { key: string; value: unknown; description: string | null; version: number; updated_at: string }
export interface EffectiveSettings {
  environment: string; public_base_url: string;
  identity_provider: { configured: boolean; issuer: string | null; groups_claim: string | null; group_role_map: Record<string, string> };
  event_search: { configured: boolean; retention_days: number }; archive: { retention_days: number };
  ai: { enabled: boolean; daily_limit: number }; session: { idle_minutes: number; absolute_hours: number };
  managed_elsewhere: Record<string, string>;
}
export interface SavedView { id: string; page: string; name: string; params: Record<string, string | number | boolean | null>; created_at: string }
