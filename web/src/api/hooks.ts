import { useEffect, useRef, useState } from "react";

import { DashboardApiError, getDashboardSnapshot, getGateReport } from "./client";
import type { DashboardQuery } from "../contracts/dashboard";
import type { GateHistoryEntry, GateReport, Ring } from "../contracts/dashboard";

const POLL_INTERVAL_MS = 30_000;

type SnapshotState = {
  queryKey: string;
  snapshot: Awaited<ReturnType<typeof getDashboardSnapshot>> | undefined;
  loading: boolean;
  error: DashboardApiError | undefined;
};

type GateReportState = {
  requestKey: string;
  report: GateReport | undefined;
  error: DashboardApiError | undefined;
  loading: boolean;
};

function asApiError(error: unknown): DashboardApiError {
  return error instanceof DashboardApiError ? error : new DashboardApiError("network");
}

function snapshotKey(query: DashboardQuery): string {
  return `${query.ring}:${query.hours}:${query.build ?? "latest"}`;
}

export function useDashboardSnapshot(query: DashboardQuery) {
  const { ring, hours, build } = query;
  const key = snapshotKey(query);
  const refreshRef = useRef<(() => void) | undefined>(undefined);
  const [state, setState] = useState<SnapshotState>({
    queryKey: "",
    snapshot: undefined,
    loading: true,
    error: undefined,
  });

  useEffect(() => {
    let active = true;
    let inFlight = false;
    let timer: number | undefined;
    let controller: AbortController | undefined;
    const requestKey = `${ring}:${hours}:${build ?? "latest"}`;
    const request = { ring, hours, build };

    setState((previous) =>
      previous.queryKey === requestKey
        ? { ...previous, loading: true, error: undefined }
        : { queryKey: requestKey, snapshot: undefined, loading: true, error: undefined },
    );

    const schedule = (): void => {
      if (active) timer = window.setTimeout(() => void refresh(), POLL_INTERVAL_MS);
    };

    const refresh = async (): Promise<void> => {
      if (!active || inFlight) return;
      if (document.visibilityState === "hidden") {
        schedule();
        return;
      }
      inFlight = true;
      const current = new AbortController();
      controller = current;
      try {
        const snapshot = await getDashboardSnapshot(request, current.signal);
        if (active) setState({ queryKey: requestKey, snapshot, loading: false, error: undefined });
      } catch (error) {
        if (!current.signal.aborted && active) {
          setState((previous) =>
            previous.queryKey === requestKey
              ? { ...previous, loading: false, error: asApiError(error) }
              : previous,
          );
        }
      } finally {
        if (controller === current) controller = undefined;
        inFlight = false;
        schedule();
      }
    };

    const onVisibilityChange = (): void => {
      if (document.visibilityState === "hidden") {
        if (timer !== undefined) window.clearTimeout(timer);
        controller?.abort();
        return;
      }
      if (!inFlight) {
        if (timer !== undefined) window.clearTimeout(timer);
        void refresh();
      }
    };

    const retry = (): void => {
      if (timer !== undefined) window.clearTimeout(timer);
      if (inFlight) return;
      setState((previous) =>
        previous.queryKey === requestKey
          ? { ...previous, loading: true, error: undefined }
          : previous,
      );
      void refresh();
    };

    refreshRef.current = retry;
    document.addEventListener("visibilitychange", onVisibilityChange);
    void refresh();

    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
      controller?.abort();
      refreshRef.current = undefined;
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [ring, hours, build]);

  const visibleState =
    state.queryKey === key
      ? state
      : { queryKey: key, snapshot: undefined, loading: true, error: undefined };

  return {
    snapshot: visibleState.snapshot,
    loading: visibleState.loading,
    error: visibleState.error,
    stale: visibleState.snapshot !== undefined && visibleState.error !== undefined,
    retry: () => refreshRef.current?.(),
  };
}

export function useGateReport(ring: Ring, entry: GateHistoryEntry | undefined) {
  const retryRef = useRef<(() => void) | undefined>(undefined);
  const [state, setState] = useState<GateReportState>({
    requestKey: "",
    report: undefined,
    error: undefined,
    loading: false,
  });
  const baseline = entry?.baseline_build;
  const candidate = entry?.candidate_build;
  const evaluatedAt = entry?.evaluated_at;
  const reportAvailable = entry?.report_available ?? false;
  const key =
    reportAvailable && baseline && candidate && evaluatedAt
      ? JSON.stringify([ring, baseline, candidate, evaluatedAt])
      : "";

  useEffect(() => {
    if (!reportAvailable || !baseline || !candidate || !evaluatedAt) {
      setState({ requestKey: "", report: undefined, error: undefined, loading: false });
      retryRef.current = undefined;
      return;
    }

    const requestKey = JSON.stringify([ring, baseline, candidate, evaluatedAt]);
    let active = true;
    let controller: AbortController | undefined;
    const lookup = {
      baseline_build: baseline,
      candidate_build: candidate,
      evaluated_at: evaluatedAt,
    };

    const load = (): void => {
      controller?.abort();
      const current = new AbortController();
      controller = current;
      setState({ requestKey, report: undefined, error: undefined, loading: true });
      void getGateReport(ring, lookup, current.signal)
        .then((report) => {
          if (active && !current.signal.aborted) {
            setState({ requestKey, report, error: undefined, loading: false });
          }
        })
        .catch((reason: unknown) => {
          if (active && !current.signal.aborted) {
            setState({ requestKey, report: undefined, error: asApiError(reason), loading: false });
          }
        });
    };

    retryRef.current = load;
    load();
    return () => {
      active = false;
      controller?.abort();
      retryRef.current = undefined;
    };
  }, [ring, baseline, candidate, evaluatedAt, reportAvailable]);

  const visibleState =
    state.requestKey === key
      ? state
      : { requestKey: key, report: undefined, error: undefined, loading: key !== "" };

  return {
    ...visibleState,
    retry: () => retryRef.current?.(),
  };
}
