// One fetch wrapper for the whole interface: same-origin cookie session, CSRF header on
// state-changing calls, and errors in the API's own shape.

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public correlationId: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export const API = "/api/v1";
export const UNAUTHENTICATED_EVENT = "soc:unauthenticated";

let csrfToken: string | null = null;
export function setCsrfToken(token: string | null) {
  csrfToken = token;
}

export type Params = Record<string, string | number | boolean | null | undefined | string[]>;

export function query(params?: Params): string {
  if (!params) return "";
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === "") continue;
    if (Array.isArray(v)) v.forEach((x) => q.append(k, x));
    else q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

interface Options {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  params?: Params;
  body?: unknown;
  signal?: AbortSignal;
}

export async function api<T>(path: string, { method = "GET", params, body, signal }: Options = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && csrfToken) headers["X-CSRF-Token"] = csrfToken;
  let res: Response;
  try {
    res = await fetch(API + path + query(params), {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError(0, "network_error", "The server could not be reached");
  }
  if (res.status === 204) return undefined as T;
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    /* not JSON: handled below */
  }
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string; correlation_id?: string | null } } | null)?.error;
    // The sign-in check is expected to answer 401 when signed out; only other calls announce a lost session.
    if (res.status === 401 && path !== "/auth/me") window.dispatchEvent(new CustomEvent(UNAUTHENTICATED_EVENT));
    throw new ApiError(res.status, err?.code ?? "http_error", err?.message ?? `Request failed (${res.status})`,
      err?.correlation_id ?? null);
  }
  return data as T;
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.correlationId ? `${e.message} (ref ${e.correlationId.slice(0, 8)})` : e.message;
  return e instanceof Error ? e.message : "Unexpected error";
}
