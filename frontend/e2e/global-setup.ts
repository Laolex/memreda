import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import type { E2eState } from "./state";

const BACKEND = join(import.meta.dirname, "..", "..", "backend");
const ENV = {
  ...process.env,
  MEMREDA_ENV: "test",
  MEMREDA_DEV_AUTH_ENABLED: "true",
  MEMREDA_DB_NAME: "memreda_test",
};

function backend(args: string[]): string {
  return execFileSync("uv", ["run", "--env-file", "../.env", ...args], {
    cwd: BACKEND,
    env: ENV,
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  }).trim();
}

function token(tenant: string, subject: string, roles: string[]): string {
  const out = backend([
    "python",
    "-m",
    "memreda.devtoken",
    "--sub",
    subject,
    "--tenant",
    tenant,
    ...roles.flatMap((r) => ["--role", r]),
    "--ttl-minutes",
    "240",
  ]);
  return out.replace(/^Authorization:\s*/, "");
}

/** Prepares real tenants in the test database: two live (one per test file that writes live
 * data) and one demonstration. */
export default function globalSetup(): void {
  backend(["alembic", "upgrade", "head"]);
  const stamp = new Date().toISOString().replace(/[^0-9]/g, "").slice(0, 14);
  const liveTenant = backend([
    "python",
    "-m",
    "memreda.admin",
    "create-tenant",
    "--name",
    `E2E Synthetic Retailer ${stamp}`,
  ]);
  const forecastTenant = backend([
    "python",
    "-m",
    "memreda.admin",
    "create-tenant",
    "--name",
    `E2E Synthetic Forecast Retailer ${stamp}`,
  ]);
  const seeded = backend(["python", "-m", "memreda.admin", "seed-demo"]);
  const demoTenant = /demonstration tenant ([0-9a-f-]{36})/.exec(seeded)?.[1];
  if (!demoTenant) throw new Error(`could not read the demo tenant id from: ${seeded}`);
  const state: E2eState = {
    live: {
      tenantId: liveTenant,
      tenantName: `E2E Synthetic Retailer ${stamp}`,
      token: token(liveTenant, "e2e.analyst@example.test", ["analyst"]),
    },
    forecastLive: {
      tenantId: forecastTenant,
      token: token(forecastTenant, "e2e.forecaster@example.test", ["analyst"]),
    },
    demo: {
      tenantId: demoTenant,
      token: token(demoTenant, "e2e.demo@example.test", ["analyst"]),
    },
  };
  mkdirSync(join(import.meta.dirname, ".state"), { recursive: true });
  writeFileSync(join(import.meta.dirname, ".state", "state.json"), JSON.stringify(state));
}
