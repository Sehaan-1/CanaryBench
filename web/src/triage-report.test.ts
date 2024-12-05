import gateReportFixture from "../../schemas/dashboard/v1/examples/gate-report.json";

import { describe, expect, it } from "vitest";

import { gateReportSchema } from "./contracts/dashboard";
import { buildTriageExport, collectFindings, triageReportMarkdown } from "./triage-report";

function reportWithBlocker() {
  const candidate = structuredClone(gateReportFixture);
  const cohort = candidate.cohorts[0];
  const metric = cohort?.metrics.find((item) => item.metric === "boot_duration_ms");
  if (!cohort || !metric?.candidate.distribution || !metric.evidence) {
    throw new Error("gate fixture must contain boot evidence");
  }
  metric.candidate.distribution.p95 = 2_000;
  metric.candidate.distribution.p99 = 2_200;
  metric.evidence.delta = 1_500;
  metric.evidence.delta_pct = 300;
  metric.evidence.cliffs_delta = 0.5;
  metric.evidence.p_value = 0.001;
  metric.evidence.adjusted_p = 0.006;
  metric.status = "BLOCK";
  metric.reason = "block_threshold";
  cohort.verdict = "BLOCK";
  candidate.verdict = "BLOCK";
  candidate.reason = "regression";
  return gateReportSchema.parse(candidate);
}

describe("root-cause triage exports", () => {
  it("serializes a validated saved report and explicit empty root-cause list", () => {
    const report = gateReportSchema.parse(gateReportFixture);
    const generatedAt = new Date("2026-12-12T12:00:00.000Z");
    const triage = buildTriageExport(report, generatedAt);
    expect(triage.report_type).toBe("canarybench.root-cause-triage");
    expect(triage.generated_at).toBe("2026-12-12T12:00:00.000Z");
    expect(triage.root_causes).toEqual([]);
    expect(triage.saved_gate_report).toEqual(report);
    expect(triageReportMarkdown(report, generatedAt)).toContain("No WARN or BLOCK cohort findings");
  });

  it("ranks a blocking cohort first and includes it in JSON and Markdown output", () => {
    const report = reportWithBlocker();
    const findings = collectFindings(report);
    expect(findings[0]).toMatchObject({
      metric: "boot_duration_ms",
      status: "BLOCK",
      delta: 1_500,
      oem_model: "Acme Devices",
    });

    const triage = buildTriageExport(report, new Date("2026-12-12T12:00:00.000Z"));
    expect(triage.root_causes).toHaveLength(1);
    expect(JSON.parse(JSON.stringify(triage)).root_causes[0].status).toBe("BLOCK");

    const markdown = triageReportMarkdown(report, new Date("2026-12-12T12:00:00.000Z"));
    expect(markdown).toContain("# Root-cause triage · 22621.1");
    expect(markdown).toContain(
      "| BLOCK | 22621.1 | Acme Devices / 31.0.15 | Boot duration (p95) |",
    );
    expect(markdown).toContain("+1,500 ms");
  });
});
