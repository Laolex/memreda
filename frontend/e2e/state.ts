import { readFileSync } from "node:fs";
import { join } from "node:path";

export interface E2eState {
  live: { tenantId: string; tenantName: string; token: string };
  demo: { tenantId: string; token: string };
}

export function readState(): E2eState {
  return JSON.parse(
    readFileSync(join(import.meta.dirname, ".state", "state.json"), "utf8"),
  ) as E2eState;
}
