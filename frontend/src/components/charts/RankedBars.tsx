import type { ReactNode } from "react";
import { num } from "../../lib/format";
import { cx } from "../ui";

export interface BarRow { key: string; label: ReactNode; sub?: string; value: number; href?: string; color?: string }

/** Ranked horizontal bars on one baseline, one hue: the form for comparing parts with each other. */
export function RankedBars({ rows, unit, label, max: maxIn }: { rows: BarRow[]; unit: string; label: string; max?: number }) {
  const max = maxIn ?? Math.max(1, ...rows.map((r) => r.value));
  return (
    <ul aria-label={label} className="m-0 flex list-none flex-col gap-2.5 p-0">
      {rows.map((r) => {
        const pct = Math.max(r.value > 0 ? 1.5 : 0, (r.value / max) * 100);
        return (
          <li key={r.key} title={`${typeof r.label === "string" ? r.label : r.key}: ${num(r.value)} ${unit}`}
            tabIndex={0} className="group grid grid-cols-[minmax(0,1fr)_auto] items-baseline gap-x-3 gap-y-1 rounded outline-offset-4">
            <span className="min-w-0 truncate text-sm text-ink">
              {r.label}{r.sub && <span className="ml-1.5 text-xs text-ink-3">{r.sub}</span>}
            </span>
            <span className="tnum text-sm font-medium text-ink">{num(r.value)}</span>
            <span className="col-span-2 block h-2 rounded-r bg-sunken" aria-hidden>
              <span className={cx("block h-2 rounded-r transition-[width] group-hover:brightness-110")} style={{ width: `${pct}%`, background: r.color ?? "var(--series-1)" }} />
            </span>
          </li>
        );
      })}
    </ul>
  );
}
