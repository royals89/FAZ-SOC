import {
  createSortedRowModel, rowSortingFeature, sortFn_alphanumeric, sortFn_basic, sortFn_datetime, sortFn_text,
  tableFeatures, useTable, type SortingState,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, ChevronsUpDown } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { num } from "../lib/format";
import { Button, cx, EmptyState } from "./ui";

export interface Column<T> {
  // T is a row object from the API.
  id: string;
  header: string;
  cell: (row: T) => ReactNode;
  /** Value used for sorting. Columns without one are not sortable. */
  sort?: (row: T) => string | number | null | undefined;
  align?: "left" | "right";
  className?: string;
  /** Hide below this breakpoint to keep the table usable on narrow screens. */
  hideBelow?: "sm" | "md" | "lg" | "xl";
}

const features = tableFeatures({
  rowSortingFeature,
  sortedRowModel: createSortedRowModel(),
  sortFns: { alphanumeric: sortFn_alphanumeric, basic: sortFn_basic, text: sortFn_text, datetime: sortFn_datetime },
});

const HIDE = { sm: "hidden sm:table-cell", md: "hidden md:table-cell", lg: "hidden lg:table-cell", xl: "hidden xl:table-cell" } as const;
const EMPTY: never[] = [];

interface Props<T> {
  columns: Column<T>[];
  rows: T[] | undefined;
  rowKey: (row: T) => string;
  onRowClick?: (row: T) => void;
  empty?: ReactNode;
  caption: string;
  /** Sorting applies to the rows currently loaded (the page or the rows fetched so far). */
  initialSort?: { id: string; desc: boolean };
  dense?: boolean;
  fetching?: boolean;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function DataTable<T extends Record<string, any>>({ columns, rows, rowKey, onRowClick, empty, caption, initialSort, dense, fetching }: Props<T>) {
  const [sorting, setSorting] = useState<SortingState>(initialSort ? [initialSort] : []);
  const defs = useMemo(
    () => columns.map((c) => ({
      id: c.id,
      header: c.header,
      accessorFn: (row: T) => (c.sort ? (c.sort(row) ?? null) : null),
      enableSorting: !!c.sort,
      sortUndefined: "last" as const,
    })),
    [columns],
  );
  const byId = useMemo(() => new Map(columns.map((c) => [c.id, c])), [columns]);
  const table = useTable({
    features,
    columns: defs,
    data: rows ?? (EMPTY as T[]),
    getRowId: rowKey,
    state: { sorting },
    onSortingChange: setSorting,
  });
  const pad = dense ? "px-3 py-1.5" : "px-3 py-2.5";

  return (
    <div className={cx("scroll-thin overflow-x-auto transition-opacity", fetching && "opacity-60")}>
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          {table.getHeaderGroups().map((g) => (
            <tr key={g.id} className="border-b border-line">
              {g.headers.map((h) => {
                const c = byId.get(h.column.id)!;
                const dir = h.column.getIsSorted();
                return (
                  <th key={h.id} scope="col"
                    aria-sort={dir === "asc" ? "ascending" : dir === "desc" ? "descending" : undefined}
                    className={cx("whitespace-nowrap px-3 py-2 text-xs font-medium text-ink-2", c.align === "right" ? "text-right" : "text-left", c.hideBelow && HIDE[c.hideBelow])}>
                    {c.sort ? (
                      <button type="button" onClick={h.column.getToggleSortingHandler()}
                        className={cx("inline-flex items-center gap-1 rounded hover:text-ink", dir && "text-ink")}>
                        {c.header}
                        {dir === "asc" ? <ArrowUp className="size-3" aria-hidden /> : dir === "desc" ? <ArrowDown className="size-3" aria-hidden /> : <ChevronsUpDown className="size-3 opacity-50" aria-hidden />}
                      </button>
                    ) : c.header}
                  </th>
                );
              })}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((r) => (
            <tr key={r.id}
              tabIndex={onRowClick ? 0 : undefined}
              onClick={onRowClick ? () => onRowClick(r.original) : undefined}
              onKeyDown={onRowClick ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onRowClick(r.original); } } : undefined}
              className={cx("border-b border-line last:border-0", onRowClick && "cursor-pointer hover:bg-sunken focus-visible:bg-sunken")}>
              {columns.map((c) => (
                <td key={c.id} className={cx(pad, "whitespace-nowrap align-middle text-ink", c.align === "right" && "tnum text-right", c.hideBelow && HIDE[c.hideBelow], c.className)}>
                  {c.cell(r.original)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows && rows.length === 0 && (empty ?? <EmptyState title="Nothing matches" />)}
    </div>
  );
}

export function Pagination({ total, limit, offset, onChange }: { total: number; limit: number; offset: number; onChange: (offset: number) => void }) {
  if (total <= limit && offset === 0) return <p className="px-3 py-2 text-xs text-ink-2">{num(total)} {total === 1 ? "row" : "rows"}</p>;
  const from = total === 0 ? 0 : offset + 1, to = Math.min(offset + limit, total);
  return (
    <nav aria-label="Pagination" className="flex items-center justify-between gap-3 px-3 py-2">
      <p className="tnum text-xs text-ink-2">{num(from)}–{num(to)} of {num(total)}</p>
      <div className="flex gap-1">
        <Button size="sm" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}><ChevronLeft className="size-3.5" />Previous</Button>
        <Button size="sm" disabled={to >= total} onClick={() => onChange(offset + limit)}>Next<ChevronRight className="size-3.5" /></Button>
      </div>
    </nav>
  );
}
