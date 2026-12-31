import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { useAuth } from "../auth/AuthContext";
import { api } from "./client";
import type { Faz, Firewall, Page, Site } from "./types";

/** Sites, FortiAnalyzers and firewalls from the inventory, with lookups for labelling other data. */
export function useInventory() {
  const { can } = useAuth();
  const enabled = can("inventory.read");
  const sites = useQuery({ queryKey: ["inventory", "sites"], enabled, staleTime: 60_000, queryFn: () => api<Page<Site>>("/sites", { params: { limit: 200 } }) });
  const firewalls = useQuery({ queryKey: ["inventory", "firewalls"], enabled, staleTime: 60_000, queryFn: () => api<Page<Firewall>>("/firewalls", { params: { limit: 200 } }) });
  const fazs = useQuery({ queryKey: ["inventory", "fazs"], enabled, staleTime: 60_000, queryFn: () => api<Faz[]>("/admin/fortianalyzers") });
  return useMemo(() => {
    const siteById = new Map((sites.data?.items ?? []).map((s) => [s.id, s]));
    const fwById = new Map((firewalls.data?.items ?? []).map((f) => [f.id, f]));
    const fwByDevid = new Map((firewalls.data?.items ?? []).map((f) => [f.devid, f]));
    const fazById = new Map((fazs.data ?? []).map((f) => [f.id, f]));
    return {
      sites, firewalls, fazs, siteById, fwById, fwByDevid, fazById,
      /** More firewalls exist than one request returns: lookups by serial number may miss. */
      partial: (firewalls.data?.total ?? 0) > (firewalls.data?.items.length ?? 0),
      siteCode: (id: string | null | undefined) => (id ? (siteById.get(id)?.code ?? null) : null),
      firewallLabel: (id: string | null | undefined) => { const f = id ? fwById.get(id) : undefined; return f ? (f.name ?? f.devid) : null; },
      siteOfDevice: (devid: string | null | undefined) => { const f = devid ? fwByDevid.get(devid) : undefined; return f?.site_id ? (siteById.get(f.site_id)?.code ?? null) : null; },
    };
  }, [sites, firewalls, fazs]);
}
