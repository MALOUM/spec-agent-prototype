import { describe, expect, it } from "vitest";

import { formatBytes, formatCost, formatDuration, formatRelative, plural } from "./format";

describe("format", () => {
  const now = Date.parse("2026-12-22T12:00:00Z");

  it("donne un temps relatif en français", () => {
    expect(formatRelative("2026-12-22T11:59:50Z", now)).toBe("à l'instant");
    expect(formatRelative("2026-12-22T11:55:00Z", now)).toBe("il y a 5 minutes");
    expect(formatRelative("2026-12-21T12:00:00Z", now)).toBe("hier");
    expect(formatRelative(null, now)).toBe("");
  });

  it("donne une durée lisible", () => {
    expect(formatDuration("2026-12-22T11:59:30Z", null, now)).toBe("30 s");
    expect(formatDuration("2026-12-22T11:56:17Z", "2026-12-22T12:00:00Z")).toBe("3 min 43");
    expect(formatDuration("2026-12-22T10:00:00Z", "2026-12-22T12:05:00Z")).toBe("2 h 05");
  });

  it("formate tailles, coûts et pluriels", () => {
    expect(formatBytes(512)).toBe("512 o");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 Mo");
    expect(formatCost(0)).toBe("0 $");
    expect(formatCost(1.5)).toBe("1,50 $");
    expect(plural(1, "citation")).toBe("1 citation");
    expect(plural(3, "citation invalide", "citations invalides")).toBe("3 citations invalides");
  });
});
