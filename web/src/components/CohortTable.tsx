import type { DashboardSnapshot } from "../contracts/dashboard";
import { formatCount, formatMetric } from "../format";

type Props = {
  cohorts: DashboardSnapshot["cohorts"];
  selectedBuild: string | null;
};

function MeasuredCell({
  value,
  unit,
  measured,
  total,
}: {
  value: number | null;
  unit: string;
  measured: number;
  total: number;
}) {
  return (
    <div className="table-metric">
      <span className="table-metric__value">
        {value === null ? "Not observed" : formatMetric(value, unit)}
      </span>
      <span className="table-metric__note">
        {formatCount(measured)} / {formatCount(total)} samples
      </span>
    </div>
  );
}

export function CohortTable({ cohorts, selectedBuild }: Props) {
  if (selectedBuild === null) {
    return (
      <div className="empty-state empty-state--compact">
        <span className="empty-state__mark" aria-hidden="true">
          ∅
        </span>
        <h3>No build in this window</h3>
        <p>New observations will appear here after the receiver accepts them.</p>
      </div>
    );
  }

  if (cohorts.length === 0) {
    return (
      <div className="empty-state empty-state--compact">
        <span className="empty-state__mark" aria-hidden="true">
          ⌕
        </span>
        <h3>No hardware cohorts for {selectedBuild}</h3>
        <p>Try another build or widen the selected time window.</p>
      </div>
    );
  }

  return (
    <section className="table-scroll" aria-label={`Hardware cohorts for build ${selectedBuild}`}>
      <table className="cohort-table">
        <caption className="sr-only">
          Sample-level telemetry metrics by OEM model and GPU driver for build {selectedBuild}.
        </caption>
        <thead>
          <tr>
            <th scope="col">Hardware cohort</th>
            <th scope="col">Devices</th>
            <th scope="col">Samples</th>
            <th scope="col">Boot p95</th>
            <th scope="col">Battery p95</th>
            <th scope="col">Idle CPU p05</th>
            <th scope="col">Hang / crash events</th>
            <th scope="col">Working set avg</th>
          </tr>
        </thead>
        <tbody>
          {cohorts.map((row) => (
            <tr key={JSON.stringify([row.oem_model, row.gpu_driver_version])}>
              <th scope="row">
                <span className="cohort-name">{row.oem_model}</span>
                <span className="cohort-driver">
                  {row.gpu_driver_version ?? "Driver unreported"}
                </span>
              </th>
              <td className="table-number">{formatCount(row.devices)}</td>
              <td className="table-number">{formatCount(row.observations)}</td>
              <td>
                <MeasuredCell
                  value={row.boot_p95_ms}
                  unit="ms"
                  measured={row.boot_samples}
                  total={row.observations}
                />
              </td>
              <td>
                <MeasuredCell
                  value={row.battery_p95_mwh}
                  unit="mWh"
                  measured={row.battery_samples}
                  total={row.observations}
                />
              </td>
              <td className="table-number">{formatMetric(row.idle_cpu_p05_pct, "%")}</td>
              <td>
                <div className="event-counts">
                  <span>
                    <strong>{formatCount(row.hang_events)}</strong> hangs
                  </span>
                  <span>
                    <strong>{formatCount(row.crash_events)}</strong> crashes
                  </span>
                </div>
              </td>
              <td className="table-number">{formatMetric(row.working_set_mean_mb, "MB")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
