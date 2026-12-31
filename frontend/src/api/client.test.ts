import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, errorMessage, query, setCsrfToken, UNAUTHENTICATED_EVENT } from "./client";

const respond = (status: number, body?: unknown) => new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); setCsrfToken(null); });

describe("api client", () => {
  it("sends the CSRF token on state-changing calls only, and never cross-origin credentials", async () => {
    const f = vi.spyOn(globalThis, "fetch").mockImplementation(async () => respond(200, {}));
    setCsrfToken("tok-1");
    await api("/incidents");
    await api("/incidents", { method: "POST", body: { title: "x" } });
    const get = f.mock.calls[0]![1]!, post = f.mock.calls[1]![1]!;
    expect((get.headers as Record<string, string>)["X-CSRF-Token"]).toBeUndefined();
    expect((post.headers as Record<string, string>)["X-CSRF-Token"]).toBe("tok-1");
    expect(post.credentials).toBe("same-origin");
    expect(f.mock.calls[1]![0]).toBe("/api/v1/incidents");
  });

  it("turns the API error shape into ApiError with code and correlation id", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(respond(409, { error: { code: "version_conflict", message: "Changed by someone else", correlation_id: "abcdef1234567890" } }));
    const e = await api("/incidents/1", { method: "PATCH", body: {} }).catch((x: unknown) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect(e).toMatchObject({ status: 409, code: "version_conflict", correlationId: "abcdef1234567890" });
    expect(errorMessage(e)).toBe("Changed by someone else (ref abcdef12)");
  });

  it("announces an expired session on 401 and survives a non-JSON error body", async () => {
    const seen = vi.fn();
    window.addEventListener(UNAUTHENTICATED_EVENT, seen);
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response("<html>bad gateway</html>", { status: 401 }));
    await expect(api("/incidents")).rejects.toMatchObject({ status: 401, code: "http_error" });
    expect(seen).toHaveBeenCalledTimes(1);
    await expect(api("/auth/me")).rejects.toMatchObject({ status: 401 });      // the sign-in check itself stays quiet
    expect(seen).toHaveBeenCalledTimes(1);
    window.removeEventListener(UNAUTHENTICATED_EVENT, seen);
  });

  it("reports an unreachable server without leaking the low-level error", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("fetch failed: ECONNREFUSED 10.0.0.1"));
    await expect(api("/health")).rejects.toMatchObject({ status: 0, code: "network_error", message: "The server could not be reached" });
  });

  it("returns undefined for 204 and builds query strings without empty values", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(respond(204));
    await expect(api("/views/1", { method: "DELETE" })).resolves.toBeUndefined();
    expect(query({ a: "1", b: "", c: null, d: undefined, e: ["x", "y"], f: false })).toBe("?a=1&e=x&e=y&f=false");
    expect(query({ q: "a&b=c" })).toBe("?q=a%26b%3Dc");
  });
});
