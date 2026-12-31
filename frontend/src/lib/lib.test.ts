import { describe, expect, it } from "vitest";
import { ago, duration, num, title } from "./format";
import { resolveRange } from "./time";

describe("time ranges", () => {
  const now = new Date("2026-06-01T12:00:00Z");
  it("resolves a preset relative to now", () => {
    const r = resolveRange({ preset: "1h" }, "24h", now);
    expect(r.end).toEqual(now);
    expect(now.getTime() - r.start.getTime()).toBe(3600_000);
  });
  it("falls back for an unknown preset and for a reversed or invalid custom range", () => {
    expect(now.getTime() - resolveRange({ preset: "bogus" }, "24h", now).start.getTime()).toBe(86_400_000);
    expect(resolveRange({ from: "2026-06-02T00:00:00Z", to: "2026-06-01T00:00:00Z" }, "24h", now).label).not.toBe("Custom range");
    expect(resolveRange({ from: "nonsense", to: "2026-06-01T00:00:00Z" }, "24h", now).label).not.toBe("Custom range");
  });
  it("uses a valid custom range as given", () => {
    const r = resolveRange({ from: "2026-05-01T00:00:00Z", to: "2026-05-02T00:00:00Z" }, "24h", now);
    expect(r.label).toBe("Custom range");
    expect(r.start.toISOString()).toBe("2026-05-01T00:00:00.000Z");
  });
});

describe("formatting", () => {
  it("never prints a number for missing data", () => {
    expect(num(null)).toBe("—");
    expect(num(undefined)).toBe("—");
    expect(duration(null)).toBe("—");
    expect(ago(null)).toBe("never");
    expect(num(0)).toBe("0");
  });
  it("makes identifiers readable", () => expect(title("index_rejected")).toBe("Index rejected"));
});
