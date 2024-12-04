import dashboardFixture from "../../../schemas/dashboard/v1/examples/dashboard-snapshot.json";
import emptySnapshotFixture from "../../../schemas/dashboard/v1/examples/dashboard-snapshot-empty.json";
import gateReportFixture from "../../../schemas/dashboard/v1/examples/gate-report.json";

import { describe, expect, it } from "vitest";

import { dashboardSnapshotSchema, gateReportSchema } from "./dashboard";

describe("browser contracts", () => {
  it("accepts the shared Python-generated dashboard and gate fixtures", () => {
    expect(dashboardSnapshotSchema.parse(dashboardFixture).totals.observations).toBe(5);
    expect(dashboardSnapshotSchema.parse(emptySnapshotFixture).selected_build).toBeNull();
    expect(gateReportSchema.parse(gateReportFixture).cohorts[0]?.metrics).toHaveLength(6);
  });

  it("rejects unknown fields and impossible dashboard coverage relationships", () => {
    const withExtra = structuredClone(dashboardFixture) as Record<string, unknown>;
    withExtra.unrecognized = true;
    expect(dashboardSnapshotSchema.safeParse(withExtra).success).toBe(false);

    const badCoverage = structuredClone(dashboardFixture);
    const cohort = badCoverage.cohorts[0];
    if (cohort === undefined) throw new Error("expected a cohort fixture");
    cohort.battery_samples = 1;
    expect(dashboardSnapshotSchema.safeParse(badCoverage).success).toBe(false);
  });

  it("accepts telemetry cohorts across visible builds and rejects unknown builds", () => {
    const multiBuild = structuredClone(dashboardFixture);
    const cohort = multiBuild.cohorts[0];
    if (cohort === undefined) throw new Error("expected a cohort fixture");
    multiBuild.cohorts.push({ ...cohort, os_build: "22621.0" });
    expect(dashboardSnapshotSchema.parse(multiBuild).cohorts).toHaveLength(2);

    multiBuild.cohorts[1] = { ...cohort, os_build: "22621.9" };
    expect(dashboardSnapshotSchema.safeParse(multiBuild).success).toBe(false);
  });

  it("rejects a window whose duration does not match its declared range", () => {
    const badWindow = structuredClone(dashboardFixture);
    badWindow.window.hours = 6;
    expect(dashboardSnapshotSchema.safeParse(badWindow).success).toBe(false);
  });

  it("rechecks the immutable gate's metric family, adjustment, and verdict", () => {
    const wrongAdjustment = structuredClone(gateReportFixture);
    const metric = wrongAdjustment.cohorts[0]?.metrics[0];
    if (metric?.evidence == null) throw new Error("expected metric evidence in the fixture");
    metric.evidence.adjusted_p = 0.9;
    expect(gateReportSchema.safeParse(wrongAdjustment).success).toBe(false);

    const wrongVerdict = structuredClone(gateReportFixture);
    wrongVerdict.verdict = "BLOCK";
    expect(gateReportSchema.safeParse(wrongVerdict).success).toBe(false);
  });
});
