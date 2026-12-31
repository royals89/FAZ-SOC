const nf = new Intl.NumberFormat("en-US");
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

export const num = (n: number | null | undefined) => (n === null || n === undefined ? "—" : nf.format(n));
export const short = (n: number | null | undefined) =>
  n === null || n === undefined ? "—" : Math.abs(n) < 10000 ? nf.format(n) : compact.format(n);

const dt = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const dtShort = new Intl.DateTimeFormat(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
const hm = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
const day = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

export const dateTime = (iso: string | null | undefined) => (iso ? dt.format(new Date(iso)) : "—");
export const dateShort = (iso: string | null | undefined) => (iso ? dtShort.format(new Date(iso)) : "—");
export const hourMinute = (iso: string) => hm.format(new Date(iso));
export const dayLabel = (iso: string) => day.format(new Date(iso));

export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  return `${duration(s)} ago`;
}

export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
  return `${Math.floor(seconds / 86400)}d ${Math.floor((seconds % 86400) / 3600)}h`;
}

export const title = (s: string) => s.replace(/[_.]/g, " ").replace(/^\w/, (c) => c.toUpperCase());
export const person = (u: { display_name: string | null; email: string | null } | null | undefined) =>
  u ? (u.display_name ?? u.email ?? "Unknown user") : "Unassigned";

export function bytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${i === 0 ? v : v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`;
}

/** A CloudWatch value with its unit, for the Health page. */
export function metricValue(v: number | null, unit: string): string {
  if (v === null) return "—";
  switch (unit) {
    case "percent": return `${v.toFixed(1)}%`;
    case "ratio": return `${(v * 100).toFixed(1)}%`;
    case "seconds": return v < 0 ? "never" : duration(v);
    case "milliseconds": return duration(v / 1000);
    case "bytes": return bytes(v);
    case "megabytes": return bytes(v * 1024 * 1024);
    case "flag": return v >= 1 ? "Yes" : "No";
    default: return short(v);
  }
}
