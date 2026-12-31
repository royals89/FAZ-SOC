// Time-range filter shared by every page: a preset relative to now, or a fixed from/to.

export interface Preset { key: string; label: string; seconds: number }
export const PRESETS: Preset[] = [
  { key: "15m", label: "Last 15 minutes", seconds: 900 },
  { key: "1h", label: "Last hour", seconds: 3600 },
  { key: "6h", label: "Last 6 hours", seconds: 21600 },
  { key: "24h", label: "Last 24 hours", seconds: 86400 },
  { key: "3d", label: "Last 3 days", seconds: 259200 },
  { key: "7d", label: "Last 7 days", seconds: 604800 },
  { key: "30d", label: "Last 30 days", seconds: 2592000 },
];

export interface Range { preset?: string; from?: string; to?: string }
export interface Resolved { start: Date; end: Date; label: string }

export function resolveRange(r: Range, fallback: string, now = new Date()): Resolved {
  if (r.from && r.to) {
    const start = new Date(r.from), end = new Date(r.to);
    if (!Number.isNaN(start.getTime()) && !Number.isNaN(end.getTime()) && start < end)
      return { start, end, label: "Custom range" };
  }
  const p = PRESETS.find((x) => x.key === (r.preset ?? fallback)) ?? PRESETS.find((x) => x.key === fallback)!;
  return { start: new Date(now.getTime() - p.seconds * 1000), end: now, label: p.label };
}

/** Value for <input type="datetime-local"> in the viewer's time zone. */
export function toLocalInput(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
