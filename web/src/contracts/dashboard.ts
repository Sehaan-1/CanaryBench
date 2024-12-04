import { z } from "zod";

const MAX_OBSERVATIONS = 1_000_000;
const MAX_COHORTS = 128;
const MAX_MEMBERSHIPS = 50_000;
const UINT32_MAX = 4_294_967_295;

export const ringSchema = z.enum(["canary", "beta", "release"]);
export const verdictSchema = z.enum(["PASS", "WARN", "BLOCK"]);
const buildSchema = z.string().regex(/^[0-9]{1,10}(?:\.[0-9]{1,10}){0,3}$/);
function isValidLabel(value: string): boolean {
  const characters = Array.from(value);
  const whitespace = /^\p{White_Space}$/u;
  return (
    !whitespace.test(characters[0] ?? "") &&
    !whitespace.test(characters[characters.length - 1] ?? "") &&
    !characters.some((character) => {
      const codePoint = character.codePointAt(0);
      return codePoint !== undefined && (codePoint <= 0x1f || codePoint === 0x7f);
    })
  );
}

const labelSchema = z.string().min(1).max(128).refine(isValidLabel, "invalid label");
const timestampSchema = z
  .string()
  .regex(
    /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])$/,
  )
  .refine((value) => Number.isFinite(Date.parse(value)), "expected a real RFC 3339 instant");
const countSchema = z.number().int().min(0).max(Number.MAX_SAFE_INTEGER);
const sampleCountSchema = z.number().int().min(0).max(MAX_OBSERVATIONS);
const measurementSchema = z.number().finite().min(0).max(UINT32_MAX);
const probabilitySchema = z.number().finite().min(0).max(1);

const dashboardHoursSchema = z.union([z.literal(1), z.literal(6), z.literal(24), z.literal(168)]);

const windowSchema = z
  .strictObject({
    start: timestampSchema,
    end: timestampSchema,
    hours: dashboardHoursSchema,
  })
  .superRefine((window, context) => {
    if (Date.parse(window.end) - Date.parse(window.start) !== window.hours * 60 * 60 * 1000) {
      context.addIssue({ code: "custom", path: ["hours"], message: "window duration mismatch" });
    }
  });

const totalsSchema = z.strictObject({
  observations: sampleCountSchema,
  devices: sampleCountSchema,
  latest_sample_at: timestampSchema.nullable(),
});

const buildSummarySchema = z
  .strictObject({
    os_build: buildSchema,
    observations: z.number().int().min(1).max(MAX_OBSERVATIONS),
    devices: z.number().int().min(1).max(MAX_OBSERVATIONS),
    latest_sample_at: timestampSchema,
  })
  .refine((build) => build.devices <= build.observations, "devices cannot exceed observations");

const cohortSchema = z
  .strictObject({
    os_build: buildSchema,
    oem_model: labelSchema,
    gpu_driver_version: labelSchema.nullable(),
    observations: z.number().int().min(1).max(MAX_OBSERVATIONS),
    devices: z.number().int().min(1).max(MAX_OBSERVATIONS),
    boot_samples: sampleCountSchema,
    boot_p95_ms: measurementSchema.nullable(),
    battery_samples: sampleCountSchema,
    battery_p95_mwh: measurementSchema.nullable(),
    hang_events: countSchema,
    crash_events: countSchema,
    idle_cpu_p05_pct: z.number().finite().min(0).max(100),
    working_set_mean_mb: measurementSchema,
  })
  .superRefine((cohort, context) => {
    if (cohort.devices > cohort.observations) {
      context.addIssue({ code: "custom", path: ["devices"], message: "invalid count" });
    }
    for (const [count, value, field] of [
      [cohort.boot_samples, cohort.boot_p95_ms, "boot_p95_ms"],
      [cohort.battery_samples, cohort.battery_p95_mwh, "battery_p95_mwh"],
    ] as const) {
      if (count > cohort.observations || (count === 0) !== (value === null)) {
        context.addIssue({
          code: "custom",
          path: [field],
          message: "invalid measurement coverage",
        });
      }
    }
  });

const triageMetricSchema = z.enum([
  "boot_duration_ms",
  "battery_drain_mw_hr",
  "app_hang_count",
  "app_crash_count",
]);
const metricStatusSchema = z.enum(["PASS", "WARN", "BLOCK", "SKIP"]);
const metricReasonSchema = z.enum([
  "battery_unobserved",
  "insufficient_devices",
  "no_adverse_shift",
  "below_threshold",
  "not_significant",
  "warn_threshold",
  "block_threshold",
]);

const gateMetricDeltaSchema = z
  .strictObject({
    metric: triageMetricSchema,
    statistic: z.enum(["p05", "p95", "mean"]),
    baseline_value: measurementSchema.nullable(),
    candidate_value: measurementSchema.nullable(),
    delta: z.number().finite().nullable(),
    delta_pct: z.number().finite().nullable(),
    status: metricStatusSchema,
    reason: metricReasonSchema,
  })
  .superRefine((metric, context) => {
    if ((metric.baseline_value === null) !== (metric.candidate_value === null)) {
      context.addIssue({ code: "custom", path: ["baseline_value"], message: "coverage mismatch" });
    }
    if ((metric.baseline_value === null) !== (metric.delta === null)) {
      context.addIssue({ code: "custom", path: ["delta"], message: "coverage mismatch" });
    }
    if (metric.baseline_value === null && metric.delta_pct !== null) {
      context.addIssue({ code: "custom", path: ["delta_pct"], message: "value required" });
    }
    const expectedStatistic =
      metric.metric === "app_hang_count" || metric.metric === "app_crash_count" ? "mean" : "p95";
    if (metric.statistic !== expectedStatistic) {
      context.addIssue({ code: "custom", path: ["statistic"], message: "unexpected statistic" });
    }
  });

const HEADLINE_METRICS = [
  "boot_duration_ms",
  "battery_drain_mw_hr",
  "app_hang_count",
  "app_crash_count",
] as const;
const gateCohortSummarySchema = z
  .strictObject({
    oem_model: labelSchema,
    gpu_driver_version: labelSchema.nullable(),
    verdict: verdictSchema,
    metrics: z.array(gateMetricDeltaSchema).length(HEADLINE_METRICS.length),
  })
  .superRefine((cohort, context) => {
    if (cohort.metrics.some((metric, index) => metric.metric !== HEADLINE_METRICS[index])) {
      context.addIssue({ code: "custom", path: ["metrics"], message: "headline order mismatch" });
    }
  });

const gateHistorySchema = z
  .strictObject({
    baseline_build: buildSchema,
    candidate_build: buildSchema,
    evaluated_at: timestampSchema,
    verdict: verdictSchema,
    report_available: z.boolean(),
    cohorts: z.array(gateCohortSummarySchema).max(MAX_COHORTS),
  })
  .superRefine((entry, context) => {
    if (entry.baseline_build === entry.candidate_build) {
      context.addIssue({
        code: "custom",
        path: ["candidate_build"],
        message: "builds must differ",
      });
    }
    if (!entry.report_available && entry.cohorts.length > 0) {
      context.addIssue({
        code: "custom",
        path: ["cohorts"],
        message: "legacy verdicts have no report",
      });
    }
    const cohorts = entry.cohorts.map((cohort) =>
      JSON.stringify([cohort.oem_model, cohort.gpu_driver_version]),
    );
    if (new Set(cohorts).size !== cohorts.length) {
      context.addIssue({ code: "custom", path: ["cohorts"], message: "duplicate cohort" });
    }
  });

export const dashboardSnapshotSchema = z
  .strictObject({
    schema_version: z.literal("dashboard.v1"),
    generated_at: timestampSchema,
    ring: ringSchema,
    window: windowSchema,
    totals: totalsSchema,
    builds: z.array(buildSummarySchema).max(12),
    builds_truncated: z.boolean(),
    selected_build: buildSchema.nullable(),
    cohorts: z.array(cohortSchema).max(MAX_COHORTS),
    gates: z.array(gateHistorySchema).max(12),
  })
  .superRefine((snapshot, context) => {
    if (snapshot.window.end !== snapshot.generated_at) {
      context.addIssue({ code: "custom", path: ["window", "end"], message: "window end mismatch" });
    }
    if (snapshot.totals.devices > snapshot.totals.observations) {
      context.addIssue({ code: "custom", path: ["totals", "devices"], message: "invalid count" });
    }
    if ((snapshot.totals.observations === 0) !== (snapshot.totals.latest_sample_at === null)) {
      context.addIssue({
        code: "custom",
        path: ["totals", "latest_sample_at"],
        message: "invalid coverage",
      });
    }
    const builds = new Set(snapshot.builds.map((row) => row.os_build));
    if (builds.size !== snapshot.builds.length) {
      context.addIssue({ code: "custom", path: ["builds"], message: "duplicate build" });
    }
    const cohorts = new Set(
      snapshot.cohorts.map((row) =>
        JSON.stringify([row.os_build, row.oem_model, row.gpu_driver_version]),
      ),
    );
    if (cohorts.size !== snapshot.cohorts.length) {
      context.addIssue({ code: "custom", path: ["cohorts"], message: "duplicate cohort" });
    }
    const gates = new Set(
      snapshot.gates.map((row) =>
        JSON.stringify([row.baseline_build, row.candidate_build, row.evaluated_at]),
      ),
    );
    if (gates.size !== snapshot.gates.length) {
      context.addIssue({ code: "custom", path: ["gates"], message: "duplicate decision" });
    }
    if (snapshot.selected_build === null) {
      if (snapshot.builds.length > 0 || snapshot.cohorts.length > 0) {
        context.addIssue({
          code: "custom",
          path: ["selected_build"],
          message: "invalid empty selection",
        });
      }
    } else {
      if (!builds.has(snapshot.selected_build)) {
        context.addIssue({ code: "custom", path: ["selected_build"], message: "unknown build" });
      }
      if (snapshot.cohorts.some((row) => !builds.has(row.os_build))) {
        context.addIssue({ code: "custom", path: ["cohorts"], message: "cohort build mismatch" });
      }
    }
  });

const limitsSchema = z.strictObject({
  warn_absolute: z.number().finite().positive().max(UINT32_MAX),
  block_absolute: z.number().finite().positive().max(UINT32_MAX),
  warn_pct: z.number().finite().min(0).max(10_000),
  block_pct: z.number().finite().min(0).max(10_000),
});

const gatePolicySchema = z
  .strictObject({
    min_devices: z.number().int().min(30).max(25_000),
    alpha: z.number().finite().positive().max(0.05),
    require_battery: z.boolean(),
    boot_duration_ms: limitsSchema,
    battery_drain_mw_hr: limitsSchema,
    app_hang_count: limitsSchema,
    app_crash_count: limitsSchema,
    idle_cpu_pct: limitsSchema,
    working_set_mb: limitsSchema,
  })
  .superRefine((policy, context) => {
    const policies = [
      ["boot_duration_ms", policy.boot_duration_ms],
      ["battery_drain_mw_hr", policy.battery_drain_mw_hr],
      ["app_hang_count", policy.app_hang_count],
      ["app_crash_count", policy.app_crash_count],
      ["idle_cpu_pct", policy.idle_cpu_pct],
      ["working_set_mb", policy.working_set_mb],
    ] as const;
    for (const [metric, limits] of policies) {
      if (limits.warn_absolute >= limits.block_absolute || limits.warn_pct > limits.block_pct) {
        context.addIssue({
          code: "custom",
          path: [metric],
          message: "blocking limits must follow warning limits",
        });
      }
    }
  });

const distributionSchema = z.strictObject({
  mean: measurementSchema,
  p05: measurementSchema,
  p50: measurementSchema,
  p95: measurementSchema,
  p99: measurementSchema,
});

const sideSummarySchema = z
  .strictObject({
    devices: z.number().int().min(0).max(MAX_MEMBERSHIPS),
    observations: z.number().int().min(0).max(MAX_OBSERVATIONS),
    distribution: distributionSchema.nullable(),
  })
  .superRefine((summary, context) => {
    if ((summary.devices === 0) !== (summary.distribution === null)) {
      context.addIssue({
        code: "custom",
        path: ["distribution"],
        message: "invalid empty distribution",
      });
    }
    if (
      summary.observations < summary.devices ||
      (summary.devices === 0 && summary.observations !== 0)
    ) {
      context.addIssue({
        code: "custom",
        path: ["observations"],
        message: "invalid population count",
      });
    }
  });

const metricEvidenceSchema = z.strictObject({
  method: z.enum(["mann_whitney_u", "fisher_exact", "constant"]),
  u_statistic: z.number().finite().min(0),
  cliffs_delta: z.number().finite().min(-1).max(1),
  p_value: probabilitySchema,
  adjusted_p: probabilitySchema,
  delta: z.number().finite(),
  delta_pct: z.number().finite().nullable(),
  warn_at: z.number().finite().positive(),
  block_at: z.number().finite().positive(),
});

const metricResultSchema = z.strictObject({
  metric: z.enum([
    "boot_duration_ms",
    "battery_drain_mw_hr",
    "app_hang_count",
    "app_crash_count",
    "idle_cpu_pct",
    "working_set_mb",
  ]),
  statistic: z.enum(["p05", "p95", "mean"]),
  worse_when: z.enum(["higher", "lower"]),
  baseline: sideSummarySchema,
  candidate: sideSummarySchema,
  evidence: metricEvidenceSchema.nullable(),
  status: z.enum(["PASS", "WARN", "BLOCK", "SKIP"]),
  reason: z.enum([
    "battery_unobserved",
    "insufficient_devices",
    "no_adverse_shift",
    "below_threshold",
    "not_significant",
    "warn_threshold",
    "block_threshold",
  ]),
});

const METRIC_DEFINITIONS = [
  ["boot_duration_ms", "p95", "higher"],
  ["battery_drain_mw_hr", "p95", "higher"],
  ["app_hang_count", "mean", "higher"],
  ["app_crash_count", "mean", "higher"],
  ["idle_cpu_pct", "p05", "lower"],
  ["working_set_mb", "p95", "higher"],
] as const;

type MetricResult = z.infer<typeof metricResultSchema>;
type GatePolicy = z.infer<typeof gatePolicySchema>;

type MetricOutcome = { status: MetricResult["status"]; reason: MetricResult["reason"] };

function expectedMetricOutcome(
  metric: MetricResult,
  policy: GatePolicy,
): MetricOutcome | undefined {
  const evidence = metric.evidence;
  const counts = [metric.baseline.devices, metric.candidate.devices];
  const insufficient = Math.min(...counts) < policy.min_devices;
  if ((evidence === null) !== insufficient) return undefined;
  if (evidence === null) {
    if (
      metric.metric === "battery_drain_mw_hr" &&
      !policy.require_battery &&
      counts.every((count) => count === 0)
    ) {
      return { status: "SKIP", reason: "battery_unobserved" };
    }
    return { status: "WARN", reason: "insufficient_devices" };
  }
  const harm = metric.worse_when === "higher" ? evidence.delta : -evidence.delta;
  if (harm <= 0 || evidence.cliffs_delta <= 0)
    return { status: "PASS", reason: "no_adverse_shift" };
  if (harm < evidence.warn_at) return { status: "PASS", reason: "below_threshold" };
  if (evidence.adjusted_p > policy.alpha) return { status: "PASS", reason: "not_significant" };
  if (harm >= evidence.block_at) return { status: "BLOCK", reason: "block_threshold" };
  return { status: "WARN", reason: "warn_threshold" };
}

function worstVerdict(
  statuses: readonly MetricResult["status"][],
  incomplete = false,
): z.infer<typeof verdictSchema> {
  if (statuses.includes("BLOCK")) return "BLOCK";
  if (incomplete || statuses.includes("WARN")) return "WARN";
  return "PASS";
}

const cohortResultSchema = z
  .strictObject({
    oem_model: labelSchema,
    gpu_driver_version: labelSchema.nullable(),
    baseline_excluded: z.number().int().min(0).max(MAX_MEMBERSHIPS),
    candidate_excluded: z.number().int().min(0).max(MAX_MEMBERSHIPS),
    metrics: z.array(metricResultSchema).length(6),
    verdict: verdictSchema,
  })
  .superRefine((cohort, context) => {
    if (
      cohort.metrics.some((metric, index) => {
        const definition = METRIC_DEFINITIONS[index];
        if (definition === undefined) return true;
        const [name, statistic, worseWhen] = definition;
        return (
          metric.metric !== name ||
          metric.statistic !== statistic ||
          metric.worse_when !== worseWhen
        );
      })
    ) {
      context.addIssue({
        code: "custom",
        path: ["metrics"],
        message: "metric definitions are inconsistent",
      });
    }
    const expectedVerdict = worstVerdict(
      cohort.metrics.map((metric) => metric.status),
      cohort.baseline_excluded + cohort.candidate_excluded > 0,
    );
    if (cohort.verdict !== expectedVerdict) {
      context.addIssue({
        code: "custom",
        path: ["verdict"],
        message: "cohort verdict does not match outcomes",
      });
    }
  });

const gateRequestSchema = z
  .strictObject({
    ring: ringSchema,
    source_ring: ringSchema,
    baseline_build: buildSchema,
    candidate_build: buildSchema,
    start: timestampSchema,
    end: timestampSchema,
    evaluated_at: timestampSchema,
  })
  .superRefine((request, context) => {
    const start = Date.parse(request.start);
    const end = Date.parse(request.end);
    const evaluated = Date.parse(request.evaluated_at);
    if (request.baseline_build === request.candidate_build) {
      context.addIssue({
        code: "custom",
        path: ["candidate_build"],
        message: "builds must differ",
      });
    }
    if (end <= start || end - start > 7 * 24 * 60 * 60 * 1000 || evaluated < end) {
      context.addIssue({ code: "custom", path: ["end"], message: "invalid evaluation window" });
    }
  });

const gateReasonSchema = z.enum(["no_observations", "incomplete_coverage", "regression", "clear"]);

export const gateReportSchema = z
  .strictObject({
    schema_version: z.literal("gate.v1"),
    request: gateRequestSchema,
    policy: gatePolicySchema,
    family_size: z
      .number()
      .int()
      .min(0)
      .max(MAX_COHORTS * 6),
    cohorts: z.array(cohortResultSchema).max(MAX_COHORTS),
    verdict: verdictSchema,
    reason: gateReasonSchema,
  })
  .superRefine((report, context) => {
    const cohortKeys = report.cohorts.map((cohort) =>
      JSON.stringify([cohort.oem_model, cohort.gpu_driver_version]),
    );
    if (new Set(cohortKeys).size !== cohortKeys.length) {
      context.addIssue({ code: "custom", path: ["cohorts"], message: "duplicate cohort" });
    }
    if (report.family_size !== cohortKeys.length * METRIC_DEFINITIONS.length) {
      context.addIssue({
        code: "custom",
        path: ["family_size"],
        message: "invalid comparison family",
      });
    }
    report.cohorts.forEach((cohort, cohortIndex) => {
      cohort.metrics.forEach((metric, metricIndex) => {
        const evidence = metric.evidence;
        if (
          evidence &&
          evidence.adjusted_p !== Math.min(1, evidence.p_value * report.family_size)
        ) {
          context.addIssue({
            code: "custom",
            path: ["cohorts", cohortIndex, "metrics", metricIndex, "evidence", "adjusted_p"],
            message: "invalid multiplicity adjustment",
          });
        }
        const outcome = expectedMetricOutcome(metric, report.policy);
        if (!outcome || metric.status !== outcome.status || metric.reason !== outcome.reason) {
          context.addIssue({
            code: "custom",
            path: ["cohorts", cohortIndex, "metrics", metricIndex],
            message: "metric outcome is inconsistent with evidence",
          });
        }
      });
    });

    let expectedVerdict: z.infer<typeof verdictSchema>;
    let expectedReason: z.infer<typeof gateReasonSchema>;
    if (report.cohorts.length === 0) {
      expectedVerdict = "WARN";
      expectedReason = "no_observations";
    } else {
      expectedVerdict = worstVerdict(report.cohorts.map((cohort) => cohort.verdict));
      const hasThresholdRegression = report.cohorts.some((cohort) =>
        cohort.metrics.some(
          (metric) => metric.reason === "warn_threshold" || metric.reason === "block_threshold",
        ),
      );
      expectedReason = hasThresholdRegression
        ? "regression"
        : expectedVerdict === "WARN"
          ? "incomplete_coverage"
          : "clear";
    }
    if (report.verdict !== expectedVerdict || report.reason !== expectedReason) {
      context.addIssue({
        code: "custom",
        path: ["verdict"],
        message: "gate verdict does not match outcomes",
      });
    }
  });

export const dashboardProblemSchema = z.strictObject({
  error: z.enum([
    "invalid_query",
    "busy",
    "unavailable",
    "capacity_exceeded",
    "build_not_found",
    "report_not_found",
    "stored_report_invalid",
  ]),
});

export type Ring = z.infer<typeof ringSchema>;
export type Verdict = z.infer<typeof verdictSchema>;
export type DashboardHours = z.infer<typeof dashboardHoursSchema>;
export type DashboardSnapshot = z.infer<typeof dashboardSnapshotSchema>;
export type DashboardCohort = z.infer<typeof cohortSchema>;
export type DashboardQuery = { ring: Ring; hours: DashboardHours; build: string | undefined };
export type GateMetricDelta = z.infer<typeof gateMetricDeltaSchema>;
export type GateCohortSummary = z.infer<typeof gateCohortSummarySchema>;
export type GateHistoryEntry = z.infer<typeof gateHistorySchema>;
export type GateReport = z.infer<typeof gateReportSchema>;
