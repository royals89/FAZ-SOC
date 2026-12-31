import type { ReactNode } from "react";
import { Link } from "react-router";
import { short } from "../../lib/format";
import { cx, Skeleton } from "../ui";

/** A headline number. `value === null` means the source is not connected: the tile says so. */
export function StatTile({ label, value, text, detail, to, loading, tone }: { label: string; value?: number | null; text?: string; detail?: ReactNode; to?: string; loading?: boolean; tone?: "critical" | "serious" | "warning" | "good" }) {
  const dot = tone && { critical: "bg-critical", serious: "bg-serious", warning: "bg-warning", good: "bg-good" }[tone];
  const body = (
    <>
      <p className="flex items-center gap-1.5 text-xs font-medium text-ink-2">
        {dot && <span className={cx("size-1.5 rounded-full", dot)} aria-hidden />}{label}
      </p>
      {loading ? <Skeleton className="mt-2 h-7 w-20" /> : (
        <p className="mt-1 text-2xl font-semibold tracking-tight text-ink" title={typeof value === "number" ? value.toLocaleString("en-US") : undefined}>
          {text !== undefined ? text : value === null || value === undefined ? <span className="text-base font-medium text-ink-3">Not connected</span> : short(value)}
        </p>
      )}
      {detail && <p className="mt-0.5 text-xs text-ink-2">{detail}</p>}
    </>
  );
  const cls = "block min-w-0 rounded-xl border border-line bg-surface px-4 py-3 shadow-card";
  return to ? <Link to={to} className={cx(cls, "transition hover:border-line-strong")}>{body}</Link> : <div className={cls}>{body}</div>;
}
