import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, type ReactNode } from "react";
import { api, ApiError, setCsrfToken, UNAUTHENTICATED_EVENT } from "../api/client";
import type { Me } from "../api/types";

interface Auth {
  me: Me | null;
  loading: boolean;
  error: ApiError | null;
  can: (...permissions: string[]) => boolean;
  logout: () => Promise<void>;
}

const Ctx = createContext<Auth | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const q = useQuery<Me, ApiError>({
    queryKey: ["me"],
    queryFn: async () => {
      const me = await api<Me>("/auth/me");
      setCsrfToken(me.csrf_token);
      return me;
    },
    retry: (n, e) => e.status !== 401 && e.status !== 403 && n < 2,
    staleTime: 60_000,
    refetchInterval: 5 * 60_000,
  });

  useEffect(() => {
    const onUnauth = () => {
      // Another call found the session gone: show the sign-in page. Do NOT refetch here. The
      // sign-in check itself answers 401 when signed out, and refetching on that would loop.
      setCsrfToken(null);
      qc.setQueryData(["me"], null);
    };
    window.addEventListener(UNAUTHENTICATED_EVENT, onUnauth);
    return () => window.removeEventListener(UNAUTHENTICATED_EVENT, onUnauth);
  }, [qc]);

  const me = q.data ?? null;
  const can = useCallback((...p: string[]) => !!me && p.some((x) => me.permissions.includes(x)), [me]);
  const logout = useCallback(async () => {
    const out = await api<{ identity_provider_logout_url?: string | null }>("/auth/logout", { method: "POST" });
    setCsrfToken(null);
    qc.clear();
    window.location.assign(out.identity_provider_logout_url ?? "/");
  }, [qc]);

  const value = useMemo<Auth>(
    () => ({ me, loading: q.isPending, error: q.error && q.error.status !== 401 ? q.error : null, can, logout }),
    [me, q.isPending, q.error, can, logout],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): Auth {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth outside AuthProvider");
  return v;
}

/** Renders children only for users holding one of the permissions. The API enforces the same rule. */
export function Can({ permission, children, fallback = null }: { permission: string | string[]; children: ReactNode; fallback?: ReactNode }) {
  const { can } = useAuth();
  return <>{can(...(Array.isArray(permission) ? permission : [permission])) ? children : fallback}</>;
}
