import type { GateReport } from "./contracts/dashboard";
import { formatMetric, formatPValue, formatSigned, metricTitle, metricUnit } from "./format";

type MetricResult = GateReport["cohorts"][number]["metrics"][number];
type Finding = {
  os_build: string;
  baseline_build: string;
  candidate_build: string;
  oem_model: string;
  gpu_driver_version: string | null;
  cohort_verdict: GateReport["verdict"];
  metric: MetricResult["metric"];
  statistic: MetricResult["statistic"];
  worse_when: MetricResult["worse_when"];
  status: MetricResult["status"];
  reason: MetricResult["reason"];
  baseline_value: number | null;
  candidate_value: number | null;
  delta: number | null;
  delta_pct: number | null;
  adjusted_p: number | null;
  warn_at: number | null;
  block_at: number | null;
};

type TriageExport = {
  report_type: "canarybench.root-cause-triage";
  schema_version: "triage.v1";
  generated_at: string;
  ring: GateReport["request"]["ring"];
  baseline_build: string;
  candidate_build: string;
  evaluated_at: string;
  verdict: GateReport["verdict"];
  reason: GateReport["reason"];
  root_causes: Finding[];
  findings: Finding[];
  saved_gate_report: GateReport;
};

function metricValue(result: MetricResult, side: "baseline" | "candidate"): number | null {
  const distribution = result[side].distribution;
  return distribution === null ? null : distribution[result.statistic];
}

function findingFor(report: GateReport, cohortIndex: number, metric: MetricResult): Finding {
  const cohort = report.cohorts[cohortIndex];
  if (!cohort) throw new Error("gate report cohort is unavailable");
  const baseline = metricValue(metric, "baseline");
  const candidate = metricValue(metric, "candidate");
  const delta =
    baseline === null || candidate === null
      ? null
      : (metric.evidence?.delta ?? candidate - baseline);
  const calculatedPct =
    baseline !== null && baseline !== 0 && delta !== null ? (delta / baseline) * 100 : null;
  return {
    os_build: report.request.candidate_build,
    baseline_build: report.request.baseline_build,
    candidate_build: report.request.candidate_build,
    oem_model: cohort.oem_model,
    gpu_driver_version: cohort.gpu_driver_version,
    cohort_verdict: cohort.verdict,
    metric: metric.metric,
    statistic: metric.statistic,
    worse_when: metric.worse_when,
    status: metric.status,
    reason: metric.reason,
    baseline_value: baseline,
    candidate_value: candidate,
    delta,
    delta_pct: metric.evidence ? metric.evidence.delta_pct : calculatedPct,
    adjusted_p: metric.evidence?.adjusted_p ?? null,
    warn_at: metric.evidence?.warn_at ?? null,
    block_at: metric.evidence?.block_at ?? null,
  };
}

function statusRank(status: Finding["status"]): number {
  return status === "BLOCK" ? 3 : status === "WARN" ? 2 : status === "PASS" ? 1 : 0;
}

function harmScore(finding: Finding): number {
  if (finding.delta === null) return -1;
  const harm = finding.worse_when === "higher" ? finding.delta : -finding.delta;
  return finding.warn_at && finding.warn_at > 0 ? harm / finding.warn_at : harm;
}

export function collectFindings(report: GateReport): Finding[] {
  return report.cohorts
    .flatMap((cohort, index) => cohort.metrics.map((metric) => findingFor(report, index, metric)))
    .sort((left, right) => {
      const statusDifference = statusRank(right.status) - statusRank(left.status);
      if (statusDifference !== 0) return statusDifference;
      return harmScore(right) - harmScore(left);
    });
}

export function buildTriageExport(report: GateReport, now = new Date()): TriageExport {
  const findings = collectFindings(report);
  return {
    report_type: "canarybench.root-cause-triage",
    schema_version: "triage.v1",
    generated_at: now.toISOString(),
    ring: report.request.ring,
    baseline_build: report.request.baseline_build,
    candidate_build: report.request.candidate_build,
    evaluated_at: report.request.evaluated_at,
    verdict: report.verdict,
    reason: report.reason,
    root_causes: findings
      .filter((finding) => finding.status === "BLOCK" || finding.status === "WARN")
      .filter((_, index) => index < 10),
    findings,
    saved_gate_report: report,
  };
}

function markdownCell(value: string | number | null): string {
  return String(value ?? "Not observed")
    .replaceAll("\\", "\\\\")
    .replaceAll("|", "\\|")
    .replaceAll("`", "\\`")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll("\n", " ");
}

function formatFindingValue(value: number | null, finding: Finding): string {
  return value === null
    ? "Not observed"
    : `${formatMetric(value, metricUnit(finding.metric))} (${finding.statistic})`;
}

export function triageReportMarkdown(report: GateReport, now = new Date()): string {
  const triage = buildTriageExport(report, now);
  const rootCauses = triage.root_causes;
  const rows = rootCauses.map((finding) => {
    const cohort = `${finding.oem_model} / ${finding.gpu_driver_version ?? "driver unreported"}`;
    const delta =
      finding.delta === null
        ? "Not observed"
        : formatSigned(finding.delta, metricUnit(finding.metric));
    const pValue = finding.adjusted_p === null ? "Not tested" : formatPValue(finding.adjusted_p);
    return `| ${finding.status} | ${markdownCell(finding.os_build)} | ${markdownCell(cohort)} | ${metricTitle(finding.metric)} (${finding.statistic}) | ${markdownCell(formatFindingValue(finding.baseline_value, finding))} | ${markdownCell(formatFindingValue(finding.candidate_value, finding))} | ${markdownCell(delta)} | ${pValue} |`;
  });
  return [
    `# Root-cause triage · ${report.request.candidate_build}`,
    "",
    `- **Ring:** ${report.request.ring}`,
    `- **Baseline → candidate:** ${report.request.baseline_build} → ${report.request.candidate_build}`,
    `- **Gate:** ${report.verdict} (${report.reason})`,
    `- **Evaluated:** ${report.request.evaluated_at}`,
    `- **Exported:** ${triage.generated_at}`,
    "",
    "## Highest-priority cohort findings",
    "",
    rootCauses.length === 0
      ? "No WARN or BLOCK cohort findings were recorded in this saved gate report."
      : [
          "| Status | OS build | Cohort | Metric | Baseline | Candidate | Δ | Adjusted p |",
          "|:--|:--|:--|:--|--:|--:|--:|--:|",
          ...rows,
        ].join("\n"),
    "",
    "## Interpretation",
    "",
    "This export summarizes the immutable saved gate evidence. Deltas are candidate minus baseline; metric direction and coverage remain defined by the gate report. It does not re-run the gate or change a release decision.",
    "",
  ].join("\n");
}

export function downloadTriageReport(report: GateReport, format: "json" | "md"): void {
  const content =
    format === "json"
      ? JSON.stringify(buildTriageExport(report), null, 2)
      : triageReportMarkdown(report);
  const mime = format === "json" ? "application/json;charset=utf-8" : "text/markdown;charset=utf-8";
  const blobUrl = URL.createObjectURL(new Blob([content], { type: mime }));
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = `triage-${report.request.ring}-${report.request.candidate_build}-${report.request.evaluated_at.replaceAll(":", "-")}.${format}`;
  link.style.display = "none";
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 0);
}
