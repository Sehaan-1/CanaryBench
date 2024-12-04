import type {
  DashboardSnapshot,
  GateHistoryEntry,
  Ring,
  GateMetricDelta,
} from "../contracts/dashboard";
import { formatCount, formatSigned, metricUnit } from "../format";
import { gateKey } from "./GateHistory";
import { StatusBadge } from "./StatusBadge";

type MetricId = GateMetricDelta["metric"];
type Props = {
  ring: Ring;
  builds: DashboardSnapshot["builds"];
  gates: GateHistoryEntry[];
  selectedKey: string | undefined;
  onSelectGate: (entry: GateHistoryEntry) => void;
};

const HEADLINES: { metric: MetricId; label: string; decimals: number }[] = [
  { metric: "boot_duration_ms", label: "Boot p95", decimals: 1 },
  { metric: "battery_drain_mw_hr", label: "Battery p95", decimals: 1 },
  { metric: "app_crash_count", label: "Crash mean", decimals: 3 },
  { metric: "app_hang_count", label: "Hang mean", decimals: 3 },
];

type WorstMetric = {
  delta: GateMetricDelta;
  oemModel: string;
  driver: string | null;
};

function worstMetric(entry: GateHistoryEntry, metric: MetricId): WorstMetric | undefined {
  const candidates: WorstMetric[] = [];
  for (const cohort of entry.cohorts) {
    const delta = cohort.metrics.find((item) => item.metric === metric);
    if (delta?.delta !== null && delta?.delta !== undefined) {
      candidates.push({ delta, oemModel: cohort.oem_model, driver: cohort.gpu_driver_version });
    }
  }
  return candidates.sort((left, right) => (right.delta.delta ?? 0) - (left.delta.delta ?? 0))[0];
}

export function RingGateSummary({ ring, builds, gates, selectedKey, onSelectGate }: Props) {
  const latestByCandidate = new Map<string, GateHistoryEntry>();
  for (const gate of gates) {
    if (!latestByCandidate.has(gate.candidate_build))
      latestByCandidate.set(gate.candidate_build, gate);
  }

  return (
    <section className="triage-section" aria-labelledby="ring-gate-summary-title">
      <div className="triage-section__heading">
        <div>
          <p className="triage-eyebrow">01 · Ring status</p>
          <h2 id="ring-gate-summary-title">Active build gates</h2>
          <p>Latest saved decision for builds observed in the current window.</p>
        </div>
        <span className="section-count">{formatCount(builds.length)} active builds</span>
      </div>
      {builds.length === 0 ? (
        <p className="triage-empty">No active builds have telemetry in this window.</p>
      ) : (
        <div className="gate-summary-grid">
          {builds.map((build) => {
            const gate = latestByCandidate.get(build.os_build);
            const key = gate ? gateKey(ring, gate) : undefined;
            const isSelected = key !== undefined && selectedKey === key;
            return (
              <article
                className={`gate-summary-card${isSelected ? " gate-summary-card--selected" : ""}`}
                key={build.os_build}
              >
                <div className="gate-summary-card__topline">
                  <div>
                    <p className="triage-eyebrow">OS build</p>
                    <h3>{build.os_build}</h3>
                  </div>
                  {gate ? (
                    <StatusBadge verdict={gate.verdict} />
                  ) : (
                    <span className="neutral-badge">Not evaluated</span>
                  )}
                </div>
                <p className="gate-summary-card__comparison">
                  {gate
                    ? `${gate.baseline_build} → ${gate.candidate_build} · ${new Date(gate.evaluated_at).toLocaleString()}`
                    : `${formatCount(build.devices)} devices · ${formatCount(build.observations)} observations`}
                </p>
                <div className="gate-headlines">
                  {HEADLINES.map(({ metric, label, decimals }) => {
                    const summary = gate ? worstMetric(gate, metric) : undefined;
                    const change = summary?.delta.delta;
                    return (
                      <div className="gate-headline" key={metric}>
                        <span>{label}</span>
                        <strong
                          className={
                            change !== undefined && change !== null && change > 0
                              ? "delta-cell--worse"
                              : ""
                          }
                        >
                          {change === undefined || change === null ? (
                            "Not observed"
                          ) : (
                            <>
                              {formatSigned(change, metricUnit(metric), decimals)}
                              {summary?.delta.delta_pct !== null &&
                              summary?.delta.delta_pct !== undefined
                                ? ` (${formatSigned(summary.delta.delta_pct, "%")})`
                                : ""}
                            </>
                          )}
                        </strong>
                        {summary ? (
                          <small>
                            {summary.oemModel} · {summary.driver ?? "driver unreported"}
                          </small>
                        ) : (
                          <small>
                            {gate ? "No complete metric coverage" : "No saved gate summary"}
                          </small>
                        )}
                      </div>
                    );
                  })}
                </div>
                {gate ? (
                  <button
                    aria-pressed={isSelected}
                    className="button button--quiet gate-summary-card__open"
                    onClick={() => onSelectGate(gate)}
                    type="button"
                  >
                    {isSelected ? "Selected comparison" : "Inspect comparison"}
                  </button>
                ) : null}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
