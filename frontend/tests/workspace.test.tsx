import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { workspaceFor } from "../src/components/Shell";
import { readBenchmark, skillVerdict } from "../src/lib/benchmark";

describe("workspaces", () => {
  it.each([
    ["/", "Overview"],
    ["/import", "Data Workspace"],
    ["/import/abc", "Data Workspace"],
    ["/quality", "Data Workspace"],
    ["/catalog", "Data Workspace"],
    ["/oracle", "ORACLE Forecast Explorer"],
    ["/evaluation", "Evaluation Laboratory"],
    ["/history", "Evidence & History"],
    ["/history/abc", "Evidence & History"],
    ["/runs/abc", "Evidence & History"],
    ["/importer", "Overview"],
  ])("%s is in %s", (path, workspace) => {
    expect(workspaceFor(path)).toBe(workspace);
  });
});

describe("the synthetic benchmark", () => {
  it("is a byte-for-byte copy of the generated report", () => {
    const docs = readFileSync(resolve(__dirname, "../../docs/reports/oracle-benchmark-synthetic.json"));
    const copy = readFileSync(resolve(__dirname, "../src/data/oracle-benchmark-synthetic.json"));
    expect(copy.equals(docs)).toBe(true);
  });

  it("reads every regime and keeps unscored models visible", () => {
    const { meta, regimes } = readBenchmark();
    expect(meta.data).toMatch(/^SYNTHETIC/);
    expect(regimes).toHaveLength(10);
    const closed = regimes.find((r) => r.regime === "closed_sundays");
    const negbin = closed?.models.find((m) => m.modelId === "negbin");
    expect(negbin).toMatchObject({ foldsScored: 0, lossVsOracle: null, skill: null, skillNullReason: "no_common_targets" });
    expect(negbin?.mainUnavailable).toEqual({ reason: "failed:degenerate_level", count: 320 });
  });

  it("calls a skill better or worse only when its interval excludes zero", () => {
    expect(skillVerdict({ value: 0.1, interval: [0.05, 0.2] })).toBe("better");
    expect(skillVerdict({ value: -0.1, interval: [-0.2, -0.01] })).toBe("worse");
    expect(skillVerdict({ value: 0.01, interval: [-0.015, 0.031] })).toBe("no evidence");
    expect(skillVerdict({ value: 0.01, interval: null })).toBeNull();
    expect(skillVerdict(null)).toBeNull();
  });
});
