import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router";

/** Page filters live in the URL, so a view can be bookmarked, shared and saved. */
export function useFilters<K extends string>(keys: readonly K[]) {
  const [sp, setSp] = useSearchParams();
  const values = useMemo(() => {
    const v = {} as Record<K, string>;
    for (const k of keys) v[k] = sp.get(k) ?? "";
    return v;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sp, keys.join(",")]);

  const set = useCallback(
    (patch: Partial<Record<K, string>>) => {
      setSp((prev) => {
        const next = new URLSearchParams(prev);
        for (const [k, v] of Object.entries(patch) as [K, string | undefined][]) {
          if (v) next.set(k, v);
          else next.delete(k);
        }
        next.delete("offset");
        return next;
      }, { replace: true });
    },
    [setSp],
  );

  const replaceAll = useCallback(
    (all: Record<string, string | number | boolean | null>) => {
      const next = new URLSearchParams();
      for (const [k, v] of Object.entries(all)) if (v !== null && v !== "" && (keys as readonly string[]).includes(k)) next.set(k, String(v));
      setSp(next, { replace: true });
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [setSp, keys.join(",")],
  );

  const active = keys.filter((k) => values[k] !== "").length;
  return { values, set, replaceAll, active };
}
