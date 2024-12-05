import type { GateReport } from "../contracts/dashboard";
import {
  formatCount,
  formatMetric,
  formatPValue,
  formatSigned,
  metricTitle,
  metricUnit,
} from "../format";
import { StatusBadge } from "./StatusBadge";

function CoverageCallout({ report }: { report: GateReport }) {
  if (report.reason === "clear") return null;
  const details = {
    no_observations: {
      title: "No matching observations",
      body: "This verdict was recorded without enough matching samples to compare the selected builds.",
    },
    incomplete_coverage: {
      title: "Coverage is incomplete",
      body: "The saved verdict includes only the cohorts present in the evaluated window. Missing cohorts were not inferred.",
    },
    regression: {
      title: "Regression criteria were met",
      body: "At least one adequately sampled cohort crossed the configured warning or blocking thresholds.",
    },
    clear: { title: "Comparison clear", body: "" },
  }[report.reason];
  return (
    <div className={`evidence-callout evidence-callout--${report.reason}`}>
      <span className="evidence-callout__dot" aria-hidden="true" />
      <div>
        <strong>{details.title}</strong>
        <p>{details.body}</p>
      </div>
    </div>
  );
}

function metricInterpretation(
  metric: GateReport["cohorts"][number]["metrics"][number],
  policy: GateReport["policy"],
): string {
  if (metric.status === "SKIP") {
    return metric.reason === "battery_unobserved"
      ? policy.require_battery
        ? "Battery data is required by policy but was not collected."
        : "Optional battery data was not collected; this metric was not evaluated."
      : `At least one side has fewer than ${formatCount(policy.min_devices)} devices; no statistical test was run.`;
  }
  if (metric.status === "PASS")
    return "No significant adverse movement beyond the configured threshold.";
  if (metric.reason === "not_significant")
    return "The measured shift did not meet the configured significance level.";
  if (metric.reason === "below_threshold")
    return "The shift is below the configured warning threshold.";
  if (metric.reason === "warn_threshold") return "The shift crossed the warning threshold.";
  if (metric.reason === "block_threshold") return "The shift crossed the blocking threshold.";
  return "No adverse shift was detected.";
}

function MetricEvidence({
  metric,
  policy,
}: {
  metric: GateReport["cohorts"][number]["metrics"][number];
  policy: GateReport["policy"];
}) {
  const alpha = policy.alpha;
  const evidence = metric.evidence;
  const baseline = metric.baseline.distribution;
  const candidate = metric.candidate.distribution;
  const statistic = metric.statistic;
  const unit = metricUnit(metric.metric);
  const baseValue = baseline?.[statistic];
  const candidateValue = candidate?.[statistic];

  return (
    <article className={`metric-card metric-card--${metric.status.toLowerCase()}`}>
      <div className="metric-card__heading">
        <h5>{metricTitle(metric.metric)}</h5>
        <span className={`metric-state metric-state--${metric.status.toLowerCase()}`}>
          {metric.status}
        </span>
      </div>
      <p className="metric-card__statistic">
        {statistic} · {metric.worse_when === "higher" ? "higher is worse" : "lower is worse"}
      </p>
      <div className="metric-values">
        <div>
          <span>Baseline</span>
          <strong>{formatMetric(baseValue ?? null, unit)}</strong>
        </div>
        <span className="metric-values__arrow" aria-hidden="true">
          →
        </span>
        <div>
          <span>Candidate</span>
          <strong>{formatMetric(candidateValue ?? null, unit)}</strong>
        </div>
      </div>
      <p className="metric-card__interpretation">{metricInterpretation(metric, policy)}</p>
      {evidence ? (
        <dl className="metric-evidence">
          <div>
            <dt>Difference</dt>
            <dd>{formatSigned(evidence.delta, unit)}</dd>
          </div>
          <div>
            <dt>Relative shift</dt>
            <dd>
              {evidence.delta_pct === null
                ? "Baseline is zero"
                : `${formatSigned(evidence.delta_pct, "%")}`}
            </dd>
          </div>
          <div>
            <dt>p value</dt>
            <dd>{formatPValue(evidence.adjusted_p)}</dd>
          </div>
          <div>
            <dt>Cliff's delta</dt>
            <dd>{formatMetric(evidence.cliffs_delta, "", 2)}</dd>
          </div>
          <div>
            <dt>Samples</dt>
            <dd>
              {formatCount(metric.baseline.observations)} /{" "}
              {formatCount(metric.candidate.observations)}
            </dd>
          </div>
          <div>
            <dt>Significance level</dt>
            <dd>α = {formatMetric(alpha, "", 2)}</dd>
          </div>
        </dl>
      ) : (
        <p className="metric-card__reason">
          {metric.reason === "battery_unobserved"
            ? "No battery measurements available."
            : "Insufficient devices for a reliable comparison."}
        </p>
      )}
    </article>
  );
}

export function GateEvidence({ report }: { report: GateReport }) {
  return (
    <section className="evidence-panel" id="gate-evidence-panel" aria-label="Saved gate evidence">
      <div className="evidence-panel__header">
        <div>
          <p className="eyebrow">Immutable saved report</p>
          <h3>
            {report.request.candidate_build} <span>compared with</span>{" "}
            {report.request.baseline_build}
          </h3>
          <p>
            {new Date(report.request.evaluated_at).toLocaleString()} · {report.request.ring} ←{" "}
            {report.request.source_ring}
          </p>
        </div>
        <StatusBadge verdict={report.verdict} />
      </div>
      <CoverageCallout report={report} />
      <div className="policy-strip">
        <span>
          <strong>{formatCount(report.policy.min_devices)}</strong> min devices
        </span>
        <span>
          <strong>α {report.policy.alpha}</strong> significance
        </span>
        <span>
          <strong>{report.policy.require_battery ? "Required" : "Optional"}</strong> battery
        </span>
        <span>
          <strong>{formatCount(report.family_size)}</strong> metrics in correction family
        </span>
      </div>
      {report.cohorts.length === 0 ? (
        <div className="empty-state empty-state--compact">
          <span className="empty-state__mark" aria-hidden="true">
            ∅
          </span>
          <h3>No matching hardware cohorts</h3>
          <p>
            This report contains no cohort comparisons. The verdict and reason above were saved with
            the evaluation.
          </p>
        </div>
      ) : (
        <div className="evidence-cohorts">
          {report.cohorts.map((cohort) => (
            <article
              className="evidence-cohort"
              key={JSON.stringify([cohort.oem_model, cohort.gpu_driver_version])}
            >
              <header className="evidence-cohort__header">
                <div>
                  <h4>{cohort.oem_model}</h4>
                  <p>{cohort.gpu_driver_version ?? "Driver unreported"}</p>
                </div>
                <StatusBadge verdict={cohort.verdict} />
              </header>
              <p className="exclusion-note">
                Excluded records — baseline {formatCount(cohort.baseline_excluded)} · candidate{" "}
                {formatCount(cohort.candidate_excluded)}
              </p>
              <div className="metric-grid">
                {cohort.metrics.map((metric) => (
                  <MetricEvidence key={metric.metric} metric={metric} policy={report.policy} />
                ))}
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
