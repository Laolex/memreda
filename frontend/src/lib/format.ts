/** Formatting that must stay faithful to the data.
 *
 * Quantities and money arrive as exact decimal STRINGS and are never converted to JS
 * numbers for display, so no digit can be rounded. Timestamps are shown from their
 * ISO text (microseconds kept), not through `Date`. */

const NAIRA_KOBO = 100n;

/** Whole kobo (integer) to "₦1,234.56". Uses BigInt: exact for the full bigint range. */
export function formatKobo(kobo: number | string | bigint): string {
  const value = typeof kobo === "bigint" ? kobo : BigInt(kobo);
  const negative = value < 0n;
  const abs = negative ? -value : value;
  const naira = (abs / NAIRA_KOBO).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const fraction = (abs % NAIRA_KOBO).toString().padStart(2, "0");
  return `${negative ? "-" : ""}₦${naira}.${fraction}`;
}

/** Digits of an exact decimal string with thousands separators in the integer part. */
export function formatDecimal(value: string): string {
  const match = /^(-?)(\d+)(\.\d+)?$/.exec(value);
  if (!match) return value;
  const [, sign = "", integer = "", fraction = ""] = match;
  return `${sign}${integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}${fraction}`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

/** "2026-11-18T09:43:45.896648Z" -> "2026-11-18 09:43:45 UTC". */
export function formatInstant(iso: string | null | undefined): string {
  if (!iso) return "—";
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/.exec(iso);
  return match ? `${match[1] ?? ""} ${match[2] ?? ""} UTC` : iso;
}

const MICRO = 1_000_000n;

/** Parse an ISO instant (with `Z` or an offset) to integer microseconds since the epoch. */
export function isoToMicros(iso: string): bigint {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$/.exec(
    iso,
  );
  if (!match) throw new Error(`not an ISO instant: ${iso}`);
  const [, y, mo, d, h, mi, s, frac = "", zone = "Z"] = match;
  const base = Date.UTC(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(s));
  let micros = BigInt(base) * 1000n + BigInt(frac.padEnd(6, "0"));
  if (zone !== "Z") {
    const sign = zone.startsWith("-") ? -1n : 1n;
    const [zh = "0", zm = "0"] = zone.slice(1).split(":");
    micros -= sign * (BigInt(zh) * 60n + BigInt(zm)) * 60n * MICRO;
  }
  return micros;
}

export function microsToIso(micros: bigint): string {
  const seconds = micros / MICRO;
  const frac = (micros % MICRO).toString().padStart(6, "0");
  const base = new Date(Number(seconds) * 1000).toISOString().slice(0, 19);
  return `${base}.${frac}Z`;
}

/** Shift an instant by whole microseconds without losing precision (JS `Date` is only ms).
 * Used for "as of just before this event". */
export function shiftMicros(iso: string, delta: number): string {
  return microsToIso(isoToMicros(iso) + BigInt(delta));
}

/** Percent as an integer string, never "NaN%" for an empty denominator. */
export function percent(part: number, whole: number): string {
  if (whole <= 0) return "—";
  return `${Math.round((part * 100) / whole)}%`;
}

/** A `datetime-local` value ("2026-11-18T09:43") read as UTC, to ISO with seconds. */
export function localInputToUtcIso(value: string): string | undefined {
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::(\d{2}))?$/.exec(value);
  if (!match) return undefined;
  return `${match[1] ?? ""}T${match[2] ?? ""}:${match[3] ?? "00"}.000000Z`;
}

export function shortHash(hash: string): string {
  return `${hash.slice(0, 12)}…${hash.slice(-6)}`;
}

/** Make whitespace in a raw cell visible, because trimming is part of what we explain. */
export function visibleWhitespace(text: string): string {
  return text.replace(/ /g, "·").replace(/\t/g, "→").replace(/\r/g, "␍").replace(/\n/g, "␊");
}
