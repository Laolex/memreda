import { defineConfig, devices } from "@playwright/test";

// End-to-end tests run the REAL backend against the REAL test database (memreda_test) with
// development authentication. Nothing is mocked. Run `make db-up` first, and do not run
// them at the same time as the backend integration tests (both use memreda_test).
const API_PORT = 8000;
// Override when another dev server already holds 5173 (MEMREDA_E2E_WEB_PORT=5174 make frontend-e2e).
const WEB_PORT = Number(process.env.MEMREDA_E2E_WEB_PORT ?? 5173);

export default defineConfig({
  testDir: "e2e",
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${String(WEB_PORT)}`,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    ...devices["Desktop Chrome"],
  },
  webServer: [
    {
      command: `uv run --env-file ../.env uvicorn memreda.app:create_app --factory --host 127.0.0.1 --port ${String(API_PORT)}`,
      cwd: "../backend",
      url: `http://127.0.0.1:${String(API_PORT)}/healthz`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        MEMREDA_ENV: "test",
        MEMREDA_DEV_AUTH_ENABLED: "true",
        MEMREDA_DB_NAME: "memreda_test",
        MEMREDA_OBJECT_STORE_PATH: "../frontend/test-results/objects",
      },
    },
    {
      command: `pnpm exec vite --host 127.0.0.1 --port ${String(WEB_PORT)}`,
      url: `http://127.0.0.1:${String(WEB_PORT)}`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { MEMREDA_API_PROXY: `http://127.0.0.1:${String(API_PORT)}` },
    },
  ],
});
