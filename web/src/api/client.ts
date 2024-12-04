import {
  dashboardProblemSchema,
  dashboardSnapshotSchema,
  gateReportSchema,
} from "../contracts/dashboard";
import type {
  DashboardQuery,
  DashboardSnapshot,
  GateHistoryEntry,
  GateReport,
  Ring,
} from "../contracts/dashboard";

const CLIENT_TIMEOUT_MS = 4_000;

export type ApiErrorCode =
  | "busy"
  | "unavailable"
  | "capacity_exceeded"
  | "build_not_found"
  | "report_not_found"
  | "stored_report_invalid"
  | "invalid_query"
  | "network"
  | "timeout"
  | "protocol";

const ERROR_MESSAGES: Record<ApiErrorCode, string> = {
  busy: "The local data store is busy. The dashboard will retry shortly.",
  unavailable: "Dashboard data is temporarily unavailable.",
  capacity_exceeded: "This window is too large to summarize safely. Choose a shorter window.",
  build_not_found: "That build is no longer in the selected window. Choose another build.",
  report_not_found: "This verdict has no stored evidence report.",
  stored_report_invalid: "The saved report could not be validated. Review the local database.",
  invalid_query: "The dashboard request was rejected. Refresh the page and try again.",
  network: "The dashboard could not reach the local receiver.",
  timeout: "The local receiver took too long to answer. The last snapshot is preserved.",
  protocol: "The receiver returned data the dashboard could not validate.",
};

export class DashboardApiError extends Error {
  readonly code: ApiErrorCode;
  readonly status: number | undefined;

  constructor(code: ApiErrorCode, status?: number) {
    super(ERROR_MESSAGES[code]);
    this.name = "DashboardApiError";
    this.code = code;
    this.status = status;
  }
}

function safeProblemCode(body: unknown): ApiErrorCode | undefined {
  const result = dashboardProblemSchema.safeParse(body);
  return result.success ? result.data.error : undefined;
}

function fallbackCode(status: number): ApiErrorCode {
  if (status === 404) return "report_not_found";
  if (status === 422) return "invalid_query";
  if (status === 429) return "busy";
  if (status === 500) return "stored_report_invalid";
  if (status === 503) return "unavailable";
  return "protocol";
}

async function fetchJson<T>(
  url: string,
  schema: { safeParse: (value: unknown) => { success: true; data: T } | { success: false } },
  signal?: AbortSignal,
): Promise<T> {
  const controller = new AbortController();
  let timedOut = false;
  const timeoutId = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, CLIENT_TIMEOUT_MS);
  const relayAbort = (): void => controller.abort();
  if (signal?.aborted) controller.abort();
  else signal?.addEventListener("abort", relayAbort, { once: true });

  try {
    const response = await fetch(url, {
      method: "GET",
      cache: "no-store",
      credentials: "same-origin",
      redirect: "error",
      headers: { Accept: "application/json" },
      signal: controller.signal,
    });
    if (!response.ok) {
      let body: unknown;
      try {
        body = await response.json();
      } catch {
        body = undefined;
      }
      throw new DashboardApiError(
        safeProblemCode(body) ?? fallbackCode(response.status),
        response.status,
      );
    }

    let body: unknown;
    try {
      body = await response.json();
    } catch {
      throw new DashboardApiError("protocol", response.status);
    }
    const parsed = schema.safeParse(body);
    if (!parsed.success) throw new DashboardApiError("protocol", response.status);
    return parsed.data;
  } catch (error) {
    if (error instanceof DashboardApiError) throw error;
    if (signal?.aborted) throw new DOMException("Request aborted", "AbortError");
    throw new DashboardApiError(timedOut ? "timeout" : "network");
  } finally {
    window.clearTimeout(timeoutId);
    signal?.removeEventListener("abort", relayAbort);
  }
}

export function getDashboardSnapshot(
  query: DashboardQuery,
  signal?: AbortSignal,
): Promise<DashboardSnapshot> {
  const params = new URLSearchParams({ ring: query.ring, hours: String(query.hours) });
  if (query.build !== undefined) params.set("build", query.build);
  return fetchJson(
    `/v1/dashboard/snapshot?${params.toString()}`,
    dashboardSnapshotSchema,
    signal,
  ).then((snapshot) => {
    if (
      snapshot.ring !== query.ring ||
      snapshot.window.hours !== query.hours ||
      (query.build !== undefined && snapshot.selected_build !== query.build)
    ) {
      throw new DashboardApiError("protocol");
    }
    return snapshot;
  });
}

export function getGateReport(
  ring: Ring,
  entry: Pick<GateHistoryEntry, "baseline_build" | "candidate_build" | "evaluated_at">,
  signal?: AbortSignal,
): Promise<GateReport> {
  const params = new URLSearchParams({
    ring,
    baseline_build: entry.baseline_build,
    candidate_build: entry.candidate_build,
    evaluated_at: entry.evaluated_at,
  });
  return fetchJson(`/v1/dashboard/gate-report?${params.toString()}`, gateReportSchema, signal).then(
    (report) => {
      if (
        report.request.ring !== ring ||
        report.request.baseline_build !== entry.baseline_build ||
        report.request.candidate_build !== entry.candidate_build ||
        report.request.evaluated_at !== entry.evaluated_at
      ) {
        throw new DashboardApiError("protocol");
      }
      return report;
    },
  );
}
