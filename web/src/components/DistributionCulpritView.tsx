import { useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import type { GateReport } from "../contracts/dashboard";
import {
  formatCount,
  formatMetric,
  formatPValue,
  formatSigned,
  metricTitle,
  metricUnit,
} from "../format";
import { collectFindings, downloadTriageReport } from "../triage-report";
import { StatusBadge } from "./StatusBadge";

type Props = { report: GateReport };
type Metric = GateReport["cohorts"][number]["metrics"][number]["metric"];

const METRICS: Metric[] = [
  "boot_duration_ms",
  "battery_drain_mw_hr",
  "app_hang_count",
  "app_crash_count",
  "idle_cpu_pct",
  "working_set_mb",
];
const PERCENTILES = ["p05", "p50", "p95", "p99"] as const;

function cohortKey(cohort: GateReport["cohorts"][number]): string {
  return JSON.stringify([cohort.oem_model, cohort.gpu_driver_version]);
}

export function DistributionCulpritView({ report }: Props) {
  const [metric, setMetric] = useState<Metric>("boot_duration_ms");
  const [selectedCohortKey, setSelectedCohortKey] = useState("");
  const cohorts = report.cohorts;
  const selectedCohort =
    cohorts.find((cohort) => cohortKey(cohort) === selectedCohortKey) ?? cohorts[0];
  const result = selectedCohort?.metrics.find((item) => item.metric === metric);
  const unit = metricUnit(metric);
  const chartData = useMemo(() => {
    const baseline = result?.baseline.distribution;
    const candidate = result?.candidate.distribution;
    return PERCENTILES.map((percentile) => ({
      percentile: percentile.toUpperCase(),
      baseline: baseline?.[percentile] ?? null,
      candidate: candidate?.[percentile] ?? null,
    }));
  }, [result]);
  const findings = useMemo(() => collectFindings(report), [report]);
  const rootCauses = findings.filter(
    (finding) => finding.status === "BLOCK" || finding.status === "WARN",
  );

  const selectCulprit = (oemModel: string, driver: string | null, culpritMetric: Metric): void => {
    setSelectedCohortKey(JSON.stringify([oemModel, driver]));
    setMetric(culpritMetric);
  };

  return (
    <section className="triage-section distribution-view" aria-labelledby="distribution-title">
      <div className="triage-section__heading">
        <div>
          <p className="triage-eyebrow">03 · Distribution &amp; culprit</p>
          <h2 id="distribution-title">Baseline vs candidate</h2>
          <p>
            Per-device distribution for the saved gate comparison; values follow the gate’s metric
            units.
          </p>
        </div>
        <fieldset className="export-actions">
          <legend className="sr-only">Export root-cause triage report</legend>
          <button
            className="button button--secondary"
            onClick={() => downloadTriageReport(report, "md")}
            type="button"
          >
            Export Markdown
          </button>
          <button
            className="button button--primary"
            onClick={() => downloadTriageReport(report, "json")}
            type="button"
          >
            Export JSON
          </button>
        </fieldset>
      </div>

      <div className="distribution-meta">
        <span>
          <strong>{report.request.baseline_build}</strong> →{" "}
          <strong>{report.request.candidate_build}</strong>
        </span>
        <StatusBadge verdict={report.verdict} />
        <span>{report.request.ring}</span>
        <span>Evaluated {new Date(report.request.evaluated_at).toLocaleString()}</span>
      </div>

      {cohorts.length === 0 ? (
        <p className="triage-empty">This saved gate has no comparable hardware cohorts.</p>
      ) : (
        <div className="distribution-layout">
          <div className="distribution-panel">
            <div className="distribution-controls">
              <label className="slicer-filter">
                <span>Metric</span>
                <select
                  value={metric}
                  onChange={(event) => setMetric(event.currentTarget.value as Metric)}
                >
                  {METRICS.map((item) => (
                    <option key={item} value={item}>
                      {metricTitle(item)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="slicer-filter">
                <span>Hardware cohort</span>
                <select
                  value={selectedCohort ? cohortKey(selectedCohort) : ""}
                  onChange={(event) => setSelectedCohortKey(event.currentTarget.value)}
                >
                  {cohorts.map((cohort) => (
                    <option key={cohortKey(cohort)} value={cohortKey(cohort)}>
                      {cohort.oem_model} · {cohort.gpu_driver_version ?? "driver unreported"}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {!result ||
            result.baseline.distribution === null ||
            result.candidate.distribution === null ? (
              <p className="triage-empty">No comparable distribution for this metric and cohort.</p>
            ) : (
              <>
                <div className="chart-heading">
                  <h3>{metricTitle(metric)} percentiles</h3>
                  <span>{unit} · per-device values</span>
                </div>
                <div
                  className="distribution-chart"
                  role="img"
                  aria-label={`${metricTitle(metric)} baseline and candidate percentile comparison`}
                >
                  <ResponsiveContainer width="100%" height={280}>
                    <BarChart data={chartData} margin={{ top: 12, right: 16, left: 8, bottom: 8 }}>
                      <CartesianGrid strokeDasharray="3 3" vertical={false} />
                      <XAxis dataKey="percentile" />
                      <YAxis unit={` ${unit}`} width={78} />
                      <Tooltip />
                      <Legend />
                      <Bar
                        dataKey="baseline"
                        name={`Baseline ${report.request.baseline_build}`}
                        fill="#73849a"
                        radius={[2, 2, 0, 0]}
                      />
                      <Bar
                        dataKey="candidate"
                        name={`Candidate ${report.request.candidate_build}`}
                        fill="#e28c3a"
                        radius={[2, 2, 0, 0]}
                      />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
                <div className="distribution-footnote">
                  <span>{formatCount(result.baseline.devices)} baseline devices</span>
                  <span>{formatCount(result.candidate.devices)} candidate devices</span>
                  <span>
                    Δ{" "}
                    {result.evidence === null
                      ? result.baseline.distribution && result.candidate.distribution
                        ? formatSigned(
                            result.candidate.distribution[result.statistic] -
                              result.baseline.distribution[result.statistic],
                            unit,
                          )
                        : "Not observed"
                      : formatSigned(result.evidence.delta, unit)}
                    {result.evidence?.delta_pct === null || result.evidence?.delta_pct === undefined
                      ? ""
                      : ` (${formatSigned(result.evidence.delta_pct, "%")})`}
                  </span>
                  <span>Adjusted p {formatPValue(result.evidence?.adjusted_p)}</span>
                </div>
                <table className="percentile-values">
                  <caption className="sr-only">Exact distribution percentile values</caption>
                  <thead>
                    <tr>
                      <th>Percentile</th>
                      <th>Baseline</th>
                      <th>Candidate</th>
                    </tr>
                  </thead>
                  <tbody>
                    {chartData.map((point) => (
                      <tr key={point.percentile}>
                        <th scope="row">{point.percentile}</th>
                        <td>{formatMetric(point.baseline, unit)}</td>
                        <td>{formatMetric(point.candidate, unit)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </div>

          <aside className="culprit-panel" aria-labelledby="culprit-title">
            <div className="culprit-panel__heading">
              <div>
                <p className="triage-eyebrow">Root-cause shortlist</p>
                <h3 id="culprit-title">Highest-risk cohorts</h3>
              </div>
              <span>{rootCauses.length}</span>
            </div>
            {rootCauses.length === 0 ? (
              <p className="triage-empty triage-empty--compact">
                No cohort metric was marked WARN or BLOCK in this report.
              </p>
            ) : (
              <ol className="culprit-list">
                {rootCauses
                  .filter((_, index) => index < 8)
                  .map((finding, index) => (
                    <li
                      key={`${finding.oem_model}:${finding.gpu_driver_version}:${finding.metric}`}
                    >
                      <button
                        className="culprit-item"
                        onClick={() =>
                          selectCulprit(
                            finding.oem_model,
                            finding.gpu_driver_version,
                            finding.metric,
                          )
                        }
                        type="button"
                      >
                        <span className="culprit-item__rank">
                          {String(index + 1).padStart(2, "0")}
                        </span>
                        <span className="culprit-item__main">
                          <span className="culprit-item__title">
                            {metricTitle(finding.metric)} · {finding.oem_model}
                          </span>
                          <span className="culprit-item__meta">
                            {finding.gpu_driver_version ?? "Driver unreported"} ·{" "}
                            {finding.reason.replaceAll("_", " ")}
                          </span>
                        </span>
                        <span className="culprit-item__result">
                          <span
                            className={`metric-status metric-status--${finding.status.toLowerCase()}`}
                          >
                            {finding.status}
                          </span>
                          <strong>
                            {finding.delta === null
                              ? "No data"
                              : formatSigned(finding.delta, metricUnit(finding.metric))}
                          </strong>
                        </span>
                      </button>
                    </li>
                  ))}
              </ol>
            )}
            <p className="culprit-panel__note">
              Findings are ranked by saved gate severity, then adverse movement. The gate remains
              the source of truth.
            </p>
          </aside>
        </div>
      )}
    </section>
  );
}
