// Records the Kiroween demo from the LIVE site (https://memreda.xyz). Every frame is the real
// application on synthetic demonstration data; nothing is mocked. Writes a WebM plus a JSON
// file of scene start times (seconds) used to place captions and cut the sign-in.
// Usage: node video/record.mjs <password-file> <out-dir>
import { chromium } from "@playwright/test";
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const [, , passwordFile, outDir] = process.argv;
const password = readFileSync(passwordFile, "utf8").trim();
const SITE = "https://memreda.xyz";
const W = 1440;
const H = 900;

const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: W, height: H },
  deviceScaleFactor: 1,
  recordVideo: { dir: outDir, size: { width: W, height: H } },
});
const page = await context.newPage();
const t0 = Date.now();
const scenes = [];
const mark = (id) => scenes.push({ id, at: (Date.now() - t0) / 1000 });
const pause = (ms) => page.waitForTimeout(ms);

// A visible pointer, so viewers can follow the clicks (presentation only, not app UI).
await context.addInitScript(() => {
  addEventListener("DOMContentLoaded", () => {
    const dot = document.createElement("div");
    dot.id = "__cursor";
    Object.assign(dot.style, {
      position: "fixed", width: "18px", height: "18px", borderRadius: "50%", zIndex: "99999",
      background: "rgba(13,122,114,0.35)", border: "2px solid #0d7a72", pointerEvents: "none",
      transform: "translate(-50%,-50%)", left: "-40px", top: "-40px", transition: "left .25s, top .25s",
    });
    document.body.appendChild(dot);
    addEventListener("mousemove", (e) => { dot.style.left = `${e.clientX}px`; dot.style.top = `${e.clientY}px`; }, true);
  });
});

async function point(locator) {
  // Presentation only: a pointer move that cannot find its target is skipped, not fatal.
  try {
    const box = await locator.first().boundingBox({ timeout: 5000 });
    if (box) await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 18 });
  } catch {
    /* skipped */
  }
  await pause(350);
}
async function click(locator) {
  await locator.scrollIntoViewIfNeeded();
  await point(locator);
  await locator.click();
}
async function scrollTo(y, steps = 30) {
  const from = await page.evaluate(() => scrollY);
  for (let i = 1; i <= steps; i++) {
    await page.evaluate((v) => scrollTo(0, v), from + ((y - from) * i) / steps);
    await pause(25);
  }
}
async function scrollToLocator(locator, offset = 120) {
  const y = await locator.evaluate((el, off) => el.getBoundingClientRect().top + scrollY - off, offset);
  await scrollTo(Math.max(0, y));
}
const nav = (name) => page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: new RegExp(`^${name}`) });

// ---- sign in (cut from the final video)
await page.goto(SITE);
await page.locator("#demo-password").fill(password);
await page.locator("button[type=submit]").click();
await page.getByTestId("origin-banner").waitFor();
await page.getByLabel("Store").selectOption({ label: "DEMO-LAGOS-02 · Demo Lagos Forecasting Branch (synthetic)" });
await page.getByRole("region", { name: "Forecast coverage (latest stored run)" }).waitFor({ timeout: 30000 });
await pause(1500);

// ---- 1. Overview
mark("overview");
await point(page.getByTestId("origin-banner"));
await pause(1500);
for (const label of ["Products", "Product-days known", "Unknown product-days", "Latest forecast run"]) {
  await point(page.locator(".tile").filter({ has: page.locator(".tile-label", { hasText: new RegExp(`^${label}$`) }) }));
  await pause(700);
}
await scrollToLocator(page.getByRole("region", { name: "Forecast coverage (latest stored run)" }));
await pause(3500);

// ---- 2. Data quality
mark("quality");
await click(nav("Data Workspace"));
await click(page.getByRole("navigation", { name: "Data sections" }).getByRole("link", { name: "Data Quality" }));
await page.locator(".qbar").first().waitFor({ timeout: 30000 });
await pause(1200);
await point(page.locator(".qlegend").first());
await pause(2500);
await scrollTo(700, 45);
await pause(3000);
await scrollTo(0, 20);

// ---- 3. A file with rejected rows
mark("import");
const token = await page.evaluate(() => sessionStorage.getItem("memreda.authorization"));
const batches = await page.evaluate(async (auth) => {
  const r = await fetch("/api/v1/import-batches?limit=50", { headers: { Authorization: auth } });
  return (await r.json()).items;
}, token);
const pending = batches.find((b) => b.original_filename === "demo_daily_day31_pending.csv");
await page.getByLabel("Store").selectOption({ label: "DEMO-LAGOS-01 · Demo Lagos Branch (synthetic)" });
await pause(500);
await page.evaluate((id) => { history.pushState({}, "", `/import/${id}`); dispatchEvent(new PopStateEvent("popstate")); }, pending.id);
await page.locator("table").first().waitFor({ timeout: 30000 });
await pause(1500);
const issues = page.locator("table").filter({ hasText: /invalid|rejected|unknown/i }).first();
await scrollToLocator(issues, 200);
await point(issues);
await pause(5000);

// ---- 4. ORACLE
mark("oracle");
await click(nav("ORACLE"));
await page.getByLabel("Store").selectOption({ label: "DEMO-LAGOS-02 · Demo Lagos Forecasting Branch (synthetic)" });
await pause(600);
const search = page.getByLabel("Find products");
await click(search);
await search.pressSequentially("DEMO-FC", { delay: 90 });
await pause(1200);
for (const sku of ["DEMO-FC-SMOOTH", "DEMO-FC-GAPPY", "DEMO-FC-CENSORED"]) {
  await click(page.getByRole("checkbox", { name: new RegExp(sku) }));
}
const latest = page.getByRole("button", { name: "Use the latest data date" });
if (await latest.count()) await click(latest);
await click(page.getByRole("button", { name: "Compute forecast" }));
await page.getByRole("region", { name: "Forecast result" }).waitFor({ timeout: 90000 });
await pause(1500);
mark("oracle-result");
await point(page.locator(".headline").first());
await pause(3000);
await point(page.locator(".forecast-chart").first());
await pause(3500);
await click(page.getByRole("tab", { name: /DEMO-FC-GAPPY/ }));
await pause(3000);
mark("oracle-refused");
await click(page.getByRole("tab", { name: /DEMO-FC-CENSORED/ }));
await pause(1000);
await point(page.getByText("Unknown demand: no forecast is made.").first());
await pause(3500);
await click(page.getByRole("tab", { name: /DEMO-FC-SMOOTH/ }));
await pause(800);
const evidence = page.locator("details.evidence summary").first();
await click(evidence);
await pause(3000);

// ---- 5. Evidence: the stored run, verified
mark("evidence");
await click(nav("Evidence"));
await page.getByRole("table", { name: "Forecast runs" }).waitFor({ timeout: 30000 });
await pause(1500);
await click(page.getByRole("table", { name: "Forecast runs" }).getByRole("link").first());
await page.getByRole("button", { name: "Verify this run" }).waitFor();
await pause(2000);
await point(page.getByRole("region", { name: "Reproducibility" }));
await pause(2500);
await click(page.getByRole("button", { name: "Verify this run" }));
await page.getByTestId("verify-result").waitFor({ timeout: 90000 });
mark("verified");
await pause(3500);
await scrollToLocator(page.getByRole("region", { name: "Series" }));
await pause(2500);

// ---- 6. Evaluation
mark("evaluation");
await click(nav("Evaluation"));
await click(page.getByRole("button", { name: "Run backtest" }));
await page.getByTestId("backtest-result").waitFor({ timeout: 90000 });
await pause(1200);
await scrollToLocator(page.getByRole("table", { name: "Backtest by model" }), 260);
await pause(5000);
mark("benchmark");
await scrollToLocator(page.getByRole("tablist", { name: "Regime" }), 140);
await pause(2000);
await click(page.getByRole("tab", { name: "closed sundays" }));
await pause(4500);

// ---- 7. How it was built: the Kiro steering and specs, on GitHub
mark("kiro");
await page.goto("https://github.com/Laolex/memreda/blob/main/.kiro/steering/mathematical-invariants.md");
await pause(2500);
await scrollTo(500, 40);
await pause(2500);
await page.goto("https://github.com/Laolex/memreda/blob/main/.kiro/specs/oracle-forecasting/tasks.md");
await pause(2000);
await scrollTo(16000, 60);
await pause(2500);
mark("end");

await context.close();
await browser.close();
const video = await page.video().path();
renameSync(video, join(outDir, "memreda-raw.webm"));
writeFileSync(join(outDir, "scenes.json"), JSON.stringify(scenes, null, 1));
console.log(JSON.stringify(scenes));
