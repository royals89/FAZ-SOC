import { Area, AreaChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { short } from "../../lib/format";

export interface Series { key: string; label: string; color: string }
type Point = Record<string, string | number>;

function Readout({ active, payload, label, series }: { active?: boolean; payload?: { dataKey?: unknown; value?: unknown }[]; label?: unknown; series: Series[] }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-line bg-raised px-2.5 py-2 text-xs shadow-card">
      <p className="mb-1 text-ink-2">{String(label)}</p>
      {series.map((s) => {
        const p = payload.find((x) => x.dataKey === s.key);
        return (
          <p key={s.key} className="flex items-center gap-2">
            <span className="h-0.5 w-3 rounded" style={{ background: s.color }} aria-hidden />
            <strong className="tnum font-semibold text-ink">{typeof p?.value === "number" ? p.value.toLocaleString("en-US") : "—"}</strong>
            <span className="text-ink-2">{s.label}</span>
          </p>
        );
      })}
    </div>
  );
}

const axis = { fontSize: 11, fill: "var(--ink-2)" } as const;

/** One or two series over time on a single axis. One series renders as an area, several as lines. */
export function TimeSeries({ data, series, xKey = "x", height = 220, label }: { data: Point[]; series: Series[]; xKey?: string; height?: number; label: string }) {
  const common = {
    data,
    margin: { top: 8, right: 8, bottom: 0, left: 0 },
    accessibilityLayer: true,
  };
  const frame = (
    <>
      <CartesianGrid stroke="var(--grid)" vertical={false} />
      <XAxis dataKey={xKey} tick={axis} tickLine={false} axisLine={{ stroke: "var(--axis)" }} minTickGap={28} />
      <YAxis tick={axis} tickLine={false} axisLine={false} width={44} allowDecimals={false} tickFormatter={(v: number) => short(v)} />
      <Tooltip content={<Readout series={series} />} cursor={{ stroke: "var(--axis)", strokeWidth: 1 }} isAnimationActive={false} />
    </>
  );
  return (
    <figure aria-label={label} className="m-0">
      {series.length > 1 && (
        <figcaption className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2">
          {series.map((s) => (
            <span key={s.key} className="inline-flex items-center gap-1.5"><span className="h-0.5 w-3.5 rounded" style={{ background: s.color }} aria-hidden />{s.label}</span>
          ))}
        </figcaption>
      )}
      <div style={{ height }}>
        <ResponsiveContainer width="100%" height="100%">
          {series.length === 1 ? (
            <AreaChart {...common}>
              {frame}
              <Area type="monotone" dataKey={series[0]!.key} name={series[0]!.label} stroke={series[0]!.color} strokeWidth={2} fill={series[0]!.color} fillOpacity={0.1}
                dot={false} activeDot={{ r: 4, stroke: "var(--surface)", strokeWidth: 2 }} isAnimationActive={false} />
            </AreaChart>
          ) : (
            <LineChart {...common}>
              {frame}
              {series.map((s) => (
                <Line key={s.key} type="monotone" dataKey={s.key} name={s.label} stroke={s.color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round"
                  dot={false} activeDot={{ r: 4, stroke: "var(--surface)", strokeWidth: 2 }} isAnimationActive={false} />
              ))}
            </LineChart>
          )}
        </ResponsiveContainer>
      </div>
    </figure>
  );
}
