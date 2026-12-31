import { BarChart3, Table as TableIcon } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Card, cx, IconButton } from "../ui";

export interface TableView { columns: string[]; rows: (string | number)[][] }

/** Every chart has a table twin: the same numbers, readable without colour or hover. */
export function ChartCard({ title, subtitle, table, children, className, fetching }: { title: string; subtitle?: ReactNode; table: TableView; children: ReactNode; className?: string; fetching?: boolean }) {
  const [asTable, setAsTable] = useState(false);
  return (
    <Card title={title} subtitle={subtitle} className={className}
      actions={<IconButton label={asTable ? `Show ${title} as chart` : `Show ${title} as table`} onClick={() => setAsTable((v) => !v)}>
        {asTable ? <BarChart3 className="size-4" /> : <TableIcon className="size-4" />}
      </IconButton>}>
      <div className={cx("transition-opacity", fetching && "opacity-60")}>
        {asTable ? (
          <div className="scroll-thin max-h-72 overflow-auto">
            <table className="w-full text-sm">
              <thead><tr className="border-b border-line">{table.columns.map((c, i) => <th key={c} scope="col" className={cx("px-2 py-1.5 text-xs font-medium text-ink-2", i === 0 ? "text-left" : "text-right")}>{c}</th>)}</tr></thead>
              <tbody>{table.rows.map((r, i) => (
                <tr key={i} className="border-b border-line last:border-0">{r.map((v, j) => <td key={j} className={cx("px-2 py-1.5", j === 0 ? "text-left" : "tnum text-right")}>{typeof v === "number" ? v.toLocaleString("en-US") : v}</td>)}</tr>
              ))}</tbody>
            </table>
          </div>
        ) : children}
      </div>
    </Card>
  );
}
