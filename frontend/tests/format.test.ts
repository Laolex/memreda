import { describe, expect, it } from "vitest";

import {
  formatBytes,
  formatDecimal,
  formatInstant,
  formatKobo,
  isoToMicros,
  localInputToUtcIso,
  microsToIso,
  percent,
  shiftMicros,
  shortHash,
  visibleWhitespace,
} from "../src/lib/format";

describe("money is exact", () => {
  it("formats kobo as naira without floating point", () => {
    expect(formatKobo(0)).toBe("₦0.00");
    expect(formatKobo(5)).toBe("₦0.05");
    expect(formatKobo(120050)).toBe("₦1,200.50");
    expect(formatKobo(-120050)).toBe("-₦1,200.50");
  });

  it("is exact at the bigint limit, where JS numbers lose digits", () => {
    expect(formatKobo("9223372036854775807")).toBe("₦92,233,720,368,547,758.07");
    expect(formatKobo(9223372036854775807n)).toBe("₦92,233,720,368,547,758.07");
    // Number("9223372036854775807") would silently become 9223372036854775808.
  });
});

describe("decimals stay strings", () => {
  it("adds separators without touching the digits", () => {
    expect(formatDecimal("1234567.123456")).toBe("1,234,567.123456");
    expect(formatDecimal("999999999999999999.999999")).toBe("999,999,999,999,999,999.999999");
    expect(formatDecimal("-0.5")).toBe("-0.5");
    expect(formatDecimal("0")).toBe("0");
  });

  it("returns unexpected text unchanged rather than inventing a number", () => {
    expect(formatDecimal("1e5")).toBe("1e5");
    expect(formatDecimal("")).toBe("");
  });
});

describe("instants keep microseconds", () => {
  it("round-trips an ISO instant exactly", () => {
    const iso = "2026-11-18T09:43:45.896648Z";
    expect(microsToIso(isoToMicros(iso))).toBe(iso);
  });

  it("shifts by one microsecond, which Date cannot do", () => {
    expect(shiftMicros("2026-11-18T09:43:45.896648Z", -1)).toBe("2026-11-18T09:43:45.896647Z");
    expect(shiftMicros("2026-11-18T09:43:46.000000Z", -1)).toBe("2026-11-18T09:43:45.999999Z");
    expect(shiftMicros("2026-11-18T09:43:45.5Z", 1)).toBe("2026-11-18T09:43:45.500001Z");
  });

  it("understands offsets", () => {
    expect(isoToMicros("2026-11-18T10:43:45.000001+01:00")).toBe(
      isoToMicros("2026-11-18T09:43:45.000001Z"),
    );
  });

  it("rejects text that is not an instant", () => {
    expect(() => isoToMicros("yesterday")).toThrow();
    expect(() => isoToMicros("2026-11-18")).toThrow();
  });

  it("displays UTC from the text, not the browser's time zone", () => {
    expect(formatInstant("2026-11-18T23:59:59.999999Z")).toBe("2026-11-18 23:59:59 UTC");
    expect(formatInstant(null)).toBe("—");
  });

  it("reads a datetime-local value as UTC", () => {
    expect(localInputToUtcIso("2026-02-01T08:30")).toBe("2026-02-01T08:30:00.000000Z");
    expect(localInputToUtcIso("2026-02-01T08:30:15")).toBe("2026-02-01T08:30:15.000000Z");
    expect(localInputToUtcIso("")).toBeUndefined();
  });
});

describe("small helpers", () => {
  it("never shows NaN for an empty denominator", () => {
    expect(percent(0, 0)).toBe("—");
    expect(percent(1, 3)).toBe("33%");
  });

  it("makes whitespace in raw cells visible", () => {
    expect(visibleWhitespace("  M400 ")).toBe("··M400·");
    expect(visibleWhitespace("a\tb\r\nc")).toBe("a→b␍␊c");
  });

  it("shortens hashes and sizes", () => {
    expect(shortHash("a".repeat(64))).toBe("aaaaaaaaaaaa…aaaaaa");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KiB");
    expect(formatBytes(10 * 1024 * 1024)).toBe("10.0 MiB");
  });
});
