import type { GateReport } from "./contracts/dashboard";

const countFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const wholeFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const oneDecimalFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
const twoDecimalFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const dateFormat = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  timeZoneName: "short",
});

export function formatCount(value: number): string {
  return countFormat.format(value);
}

export function formatMetric(value: number | null, unit = "", decimals = 1): string {
  if (value === null) return "—";
  const formatted = (decimals > 1 ? twoDecimalFormat : oneDecimalFormat).format(value);
  return unit ? `${formatted} ${unit}` : formatted;
}

export function formatTimestamp(value: string | null): string {
  if (value === null) return "No samples in this window";
  const instant = new Date(value);
  return Number.isNaN(instant.valueOf()) ? "Timestamp unavailable" : dateFormat.format(instant);
}

export function formatSigned(value: number, unit = "", decimals = 1): string {
  const formatter =
    decimals === 0 ? wholeFormat : decimals > 1 ? twoDecimalFormat : oneDecimalFormat;
  const formatted = formatter.format(value);
  const signed = value > 0 ? `+${formatted}` : formatted;
  return unit ? `${signed} ${unit}` : signed;
}

export function formatPValue(value: number | undefined): string {
  if (value === undefined) return "Not tested";
  return value < 0.001 ? value.toExponential(2) : value.toFixed(3);
}

export function metricUnit(
  metric: GateReport["cohorts"][number]["metrics"][number]["metric"],
): string {
  switch (metric) {
    case "boot_duration_ms":
      return "ms";
    case "battery_drain_mw_hr":
      return "mWh";
    case "idle_cpu_pct":
      return "%";
    case "app_hang_count":
    case "app_crash_count":
      return "events / observation";
    case "working_set_mb":
      return "MB";
  }
}

export function metricTitle(
  metric: GateReport["cohorts"][number]["metrics"][number]["metric"],
): string {
  switch (metric) {
    case "boot_duration_ms":
      return "Boot duration";
    case "battery_drain_mw_hr":
      return "Battery drain";
    case "app_hang_count":
      return "App hangs";
    case "app_crash_count":
      return "App crashes";
    case "idle_cpu_pct":
      return "Idle CPU";
    case "working_set_mb":
      return "Working set";
  }
}
