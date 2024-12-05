import { useMemo, useState } from "react";
import {
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type ColumnFiltersState,
  type SortingFn,
  type SortingState,
} from "@tanstack/react-table";

import type {
  DashboardCohort,
  GateCohortSummary,
  GateHistoryEntry,
  GateMetricDelta,
  Verdict,
} from "../contracts/dashboard";
import { formatCount, formatMetric, formatSigned, metricUnit } from "../format";
import { StatusBadge } from "./StatusBadge";

type MetricId = GateMetricDelta["metric"];
type SlicerRow = {
  id: string;
  os_build: string;
  comparison: string;
  oem_model: string;
  gpu_driver_version: string | null;
  telemetry: DashboardCohort | null;
  cohort: GateCohortSummary | null;
  gate: GateHistoryEntry | null;
  gate_verdict: Verdict | null;
  cohort_verdict: Verdict | null;
};

type Props = {
  cohorts: DashboardCohort[];
  gates: GateHistoryEntry[];
  onSelectGate: (gate: GateHistoryEntry) => void;
};

const FILTER_COLUMNS = [
  { id: "os_build", label: "OS build" },
  { id: "oem_model", label: "OEM model" },
  { id: "gpu_driver_version", label: "GPU driver" },
] as const;

function cohortKey(osBuild: string, oemModel: string, driver: string | null): string {
  return JSON.stringify([osBuild, oemModel, driver]);
}

function makeRows(cohorts: DashboardCohort[], gates: GateHistoryEntry[]): SlicerRow[] {
  const telemetryByKey = new Map(
    cohorts.map((cohort) => [
      cohortKey(cohort.os_build, cohort.oem_model, cohort.gpu_driver_version),
      cohort,
    ]),
  );
  const representedTelemetry = new Set<string>();
  const rows: SlicerRow[] = [];

  for (const gate of gates) {
    for (const cohort of gate.cohorts) {
      const key = cohortKey(gate.candidate_build, cohort.oem_model, cohort.gpu_driver_version);
      const telemetry = representedTelemetry.has(key) ? undefined : telemetryByKey.get(key);
      if (telemetry) representedTelemetry.add(key);
      rows.push({
        id: `gate:${JSON.stringify([
          gate.baseline_build,
          gate.candidate_build,
          gate.evaluated_at,
          cohort.oem_model,
          cohort.gpu_driver_version,
        ])}`,
        os_build: gate.candidate_build,
        comparison: `${gate.baseline_build} → ${gate.candidate_build}`,
        oem_model: cohort.oem_model,
        gpu_driver_version: cohort.gpu_driver_version,
        telemetry: telemetry ?? null,
        cohort,
        gate,
        gate_verdict: gate.verdict,
        cohort_verdict: cohort.verdict,
      });
    }
  }

  for (const telemetry of cohorts) {
    const key = cohortKey(telemetry.os_build, telemetry.oem_model, telemetry.gpu_driver_version);
    if (representedTelemetry.has(key)) continue;
    rows.push({
      id: `window:${key}`,
      os_build: telemetry.os_build,
      comparison: "Current window",
      oem_model: telemetry.oem_model,
      gpu_driver_version: telemetry.gpu_driver_version,
      telemetry,
      cohort: null,
      gate: null,
      gate_verdict: null,
      cohort_verdict: null,
    });
  }

  return rows;
}

function valueFor(row: SlicerRow, metric: MetricId): number | null {
  return row.cohort?.metrics.find((item) => item.metric === metric)?.delta ?? null;
}

function verdictRank(verdict: Verdict | null): number {
  return verdict === "BLOCK" ? 3 : verdict === "WARN" ? 2 : verdict === "PASS" ? 1 : 0;
}

const verdictSorting: SortingFn<SlicerRow> = (left, right, columnId) =>
  verdictRank(left.getValue<Verdict | null>(columnId)) -
  verdictRank(right.getValue<Verdict | null>(columnId));

const nullableNumberSorting: SortingFn<SlicerRow> = (left, right, columnId) => {
  const leftValue = left.getValue<number | null>(columnId);
  const rightValue = right.getValue<number | null>(columnId);
  if (leftValue === null) return rightValue === null ? 0 : 1;
  if (rightValue === null) return -1;
  return leftValue - rightValue;
};

function observedValue(row: SlicerRow, metric: MetricId): string {
  if (!row.telemetry) return "No current-window cohort";
  switch (metric) {
    case "boot_duration_ms":
      return row.telemetry.boot_p95_ms === null
        ? "Not observed"
        : formatMetric(row.telemetry.boot_p95_ms, "ms", 1);
    case "battery_drain_mw_hr":
      return row.telemetry.battery_p95_mwh === null
        ? "Not observed"
        : formatMetric(row.telemetry.battery_p95_mwh, "mWh", 1);
    case "app_hang_count":
      return `${formatCount(row.telemetry.hang_events)} events`;
    case "app_crash_count":
      return `${formatCount(row.telemetry.crash_events)} events`;
  }
}

function deltaValue(row: SlicerRow, metric: MetricId): string {
  const summary = row.cohort?.metrics.find((item) => item.metric === metric);
  if (!summary) return "No saved gate";
  if (summary.delta === null) return "Not comparable";
  const decimals = metric === "app_crash_count" || metric === "app_hang_count" ? 3 : 1;
  const percentage = summary.delta_pct === null ? "" : ` · ${formatSigned(summary.delta_pct, "%")}`;
  return `${formatSigned(summary.delta, metricUnit(metric), decimals)}${percentage}`;
}

function deltaColumn(metric: MetricId, title: string): ColumnDef<SlicerRow> {
  return {
    id: metric,
    accessorFn: (row) => valueFor(row, metric),
    header: title,
    sortingFn: nullableNumberSorting,
    cell: ({ getValue, row }) => {
      const value = getValue<number | null>();
      return (
        <span className="metric-cell">
          <span>{observedValue(row.original, metric)}</span>
          <small className={value !== null && value > 0 ? "delta-cell--worse" : undefined}>
            Saved Δ · {deltaValue(row.original, metric)}
          </small>
        </span>
      );
    },
  };
}

function makeColumns(onSelectGate: Props["onSelectGate"]): ColumnDef<SlicerRow>[] {
  return [
    {
      id: "os_build",
      accessorKey: "os_build",
      header: "OS build",
      filterFn: "includesString",
    },
    {
      id: "comparison",
      accessorKey: "comparison",
      header: "Comparison / scope",
    },
    {
      id: "oem_model",
      accessorKey: "oem_model",
      header: "OEM model",
      filterFn: "includesString",
    },
    {
      id: "gpu_driver_version",
      accessorFn: (row) => row.gpu_driver_version ?? "",
      header: "GPU driver",
      cell: ({ getValue }) => getValue<string>() || "Unreported",
      filterFn: "includesString",
    },
    {
      id: "sample_scope",
      accessorFn: (row) => row.telemetry?.observations ?? 0,
      header: "Devices / observations",
      cell: ({ row }) =>
        row.original.telemetry ? (
          <span>
            {formatCount(row.original.telemetry.devices)} /{" "}
            {formatCount(row.original.telemetry.observations)}
          </span>
        ) : (
          "No current sample"
        ),
    },
    deltaColumn("boot_duration_ms", "Boot p95 / Δ"),
    deltaColumn("battery_drain_mw_hr", "Battery p95 / Δ"),
    deltaColumn("app_hang_count", "Hang events / Δ"),
    deltaColumn("app_crash_count", "Crash events / Δ"),
    {
      id: "cohort_verdict",
      accessorKey: "cohort_verdict",
      header: "Cohort status",
      sortingFn: verdictSorting,
      cell: ({ getValue }) => {
        const verdict = getValue<Verdict | null>();
        return verdict ? (
          <StatusBadge verdict={verdict} />
        ) : (
          <span className="neutral-badge">Not gated</span>
        );
      },
    },
    {
      id: "gate_verdict",
      accessorKey: "gate_verdict",
      header: "Ring gate",
      sortingFn: verdictSorting,
      cell: ({ getValue }) => {
        const verdict = getValue<Verdict | null>();
        return verdict ? (
          <StatusBadge verdict={verdict} />
        ) : (
          <span className="neutral-badge">No saved gate</span>
        );
      },
    },
    {
      id: "open_report",
      header: "Evidence",
      enableSorting: false,
      cell: ({ row }) => {
        const gate = row.original.gate;
        return gate ? (
          <button
            aria-label={`Open ${gate.candidate_build} comparison for ${row.original.oem_model}`}
            className="table-link"
            onClick={() => onSelectGate(gate)}
            type="button"
          >
            Open
          </button>
        ) : (
          <span className="neutral-badge">Telemetry</span>
        );
      },
    },
  ];
}

export function CohortSlicerTable({ cohorts, gates, onSelectGate }: Props) {
  const data = useMemo(() => makeRows(cohorts, gates), [cohorts, gates]);
  const columns = useMemo(() => makeColumns(onSelectGate), [onSelectGate]);
  const [sorting, setSorting] = useState<SortingState>([{ id: "cohort_verdict", desc: true }]);
  const [columnFilters, setColumnFilters] = useState<ColumnFiltersState>([]);
  const table = useReactTable({
    data,
    columns,
    state: { sorting, columnFilters },
    onSortingChange: setSorting,
    onColumnFiltersChange: setColumnFilters,
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  return (
    <section className="slicer" aria-labelledby="cohort-slicer-title">
      <div className="slicer__toolbar">
        <div>
          <h2 id="cohort-slicer-title">Cohort slicer</h2>
          <p>Filter current-window cohorts and saved gate regressions by build and hardware.</p>
        </div>
        <span className="slicer__count" aria-live="polite">
          {formatCount(table.getRowModel().rows.length)} / {formatCount(data.length)} cohorts
        </span>
      </div>
      <fieldset className="slicer__filters">
        <legend className="sr-only">Cohort filters</legend>
        {FILTER_COLUMNS.map(({ id, label }) => {
          const column = table.getColumn(id);
          return (
            <label className="slicer-filter" key={id}>
              <span>{label}</span>
              <input
                aria-label={`Filter by ${label}`}
                onChange={(event) => column?.setFilterValue(event.currentTarget.value)}
                placeholder={`All ${label.toLowerCase()}s`}
                type="search"
                value={(column?.getFilterValue() as string | undefined) ?? ""}
              />
            </label>
          );
        })}
        <button
          className="button button--quiet"
          disabled={columnFilters.length === 0}
          onClick={() => table.resetColumnFilters()}
          type="button"
        >
          Clear filters
        </button>
      </fieldset>
      <div className="slicer__table-wrap">
        <table className="slicer-table">
          <caption className="sr-only">
            Current telemetry and saved regression summaries by OS build, OEM model, and GPU driver
          </caption>
          <thead>
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header) => (
                  <th key={header.id} scope="col">
                    {header.isPlaceholder ? null : header.column.getCanSort() ? (
                      <button
                        aria-label={`Sort by ${String(header.column.columnDef.header)}`}
                        className="sort-button"
                        onClick={header.column.getToggleSortingHandler()}
                        type="button"
                      >
                        {flexRender(header.column.columnDef.header, header.getContext())}
                        <span aria-hidden="true">
                          {header.column.getIsSorted() === "asc"
                            ? " ↑"
                            : header.column.getIsSorted() === "desc"
                              ? " ↓"
                              : " ↕"}
                        </span>
                      </button>
                    ) : (
                      flexRender(header.column.columnDef.header, header.getContext())
                    )}
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row) => (
              <tr key={row.id}>
                {row.getVisibleCells().map((cell) => (
                  <td key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</td>
                ))}
              </tr>
            ))}
            {table.getRowModel().rows.length === 0 ? (
              <tr>
                <td className="slicer__empty" colSpan={columns.length}>
                  {data.length === 0
                    ? "No current-window telemetry or saved gate cohorts are available."
                    : "No cohorts match these filters."}
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </section>
  );
}
