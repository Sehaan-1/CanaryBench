import dashboardFixture from "../../../schemas/dashboard/v1/examples/dashboard-snapshot.json";
import emptySnapshotFixture from "../../../schemas/dashboard/v1/examples/dashboard-snapshot-empty.json";
import gateReportFixture from "../../../schemas/dashboard/v1/examples/gate-report.json";

import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import type { DashboardHours, Ring } from "../contracts/dashboard";

const fetchMock = vi.fn<typeof fetch>();

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function snapshotFor(ring: Ring, hours: DashboardHours, requestedBuild: string | null) {
  const snapshot = structuredClone(dashboardFixture);
  const defaultBuild = snapshot.builds[0]?.os_build;
  if (defaultBuild === undefined) throw new Error("expected a build fixture");
  const selectedBuild = requestedBuild ?? defaultBuild;
  const start = new Date(Date.parse(snapshot.generated_at) - hours * 60 * 60 * 1000).toISOString();
  const gate = snapshot.gates[0];
  const cohort = gate?.cohorts[0];
  const telemetry = snapshot.cohorts[0];
  if (!gate || !cohort || !telemetry) throw new Error("expected dashboard cohort fixtures");
  gate.cohorts.push({
    ...structuredClone(cohort),
    oem_model: "Canary Mobile 14",
    gpu_driver_version: "32.0.1",
  });
  const currentCohorts = snapshot.cohorts.map((row) => ({ ...row, os_build: selectedBuild }));
  const replayedCohort = {
    ...structuredClone(currentCohorts[0] ?? telemetry),
    os_build: "22621.0",
    oem_model: "Replayed cohort",
    gpu_driver_version: "30.0.0",
    observations: 1,
    devices: 1,
    boot_samples: 1,
    boot_p95_ms: 745,
  };
  return {
    ...snapshot,
    ring,
    window: { ...snapshot.window, start, end: snapshot.generated_at, hours },
    selected_build: selectedBuild,
    cohorts: [...currentCohorts, replayedCohort],
  };
}

function installDashboardServer(): void {
  fetchMock.mockImplementation(async (input) => {
    const url = new URL(String(input), window.location.origin);
    if (url.pathname === "/v1/dashboard/snapshot") {
      return jsonResponse(
        snapshotFor(
          (url.searchParams.get("ring") ?? "canary") as Ring,
          Number(url.searchParams.get("hours") ?? "24") as DashboardHours,
          url.searchParams.get("build"),
        ),
      );
    }
    if (url.pathname === "/v1/dashboard/gate-report") return jsonResponse(gateReportFixture);
    throw new Error(`unexpected non-dashboard request: ${url.pathname}`);
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  installDashboardServer();
});

describe("local read-only dashboard", () => {
  it("renders the explicit empty state without inventing metrics", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(emptySnapshotFixture));
    render(<App />);

    expect(screen.getByRole("status")).toHaveTextContent("Reading a bounded snapshot");
    expect(
      await screen.findByRole("heading", { name: "No observations in this window" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("table", { name: /Current telemetry and saved regression summaries/ }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Once telemetry arrives for this ring/)).toBeInTheDocument();
  });

  it("shows active gate deltas, filters cohorts, and loads distribution evidence from the API", async () => {
    const user = userEvent.setup();
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Active build gates" })).toBeInTheDocument();
    expect(
      await screen.findByRole("heading", { name: "Boot duration percentiles" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("PASS").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Export Markdown" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export JSON" })).toBeInTheDocument();

    const table = screen.getByRole("table", {
      name: /Current telemetry and saved regression summaries/,
    });
    expect(table.querySelectorAll("tbody tr")).toHaveLength(3);
    expect(screen.getByRole("row", { name: /Replayed cohort/ })).toHaveTextContent(
      "Current window",
    );
    await user.type(screen.getByLabelText("Filter by OEM model"), "Canary Mobile");
    expect(table.querySelectorAll("tbody tr")).toHaveLength(1);
    expect(screen.getByRole("row", { name: /Canary Mobile 14/ })).toBeInTheDocument();

    await user.clear(screen.getByLabelText("Filter by OEM model"));
    await user.type(screen.getByLabelText("Filter by OS build"), "22621.1");
    expect(table.querySelectorAll("tbody tr")).toHaveLength(2);
    await user.type(screen.getByLabelText("Filter by GPU driver"), "31.0.15");
    expect(table.querySelectorAll("tbody tr")).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "Sort by Boot p95 / Δ" }));
    expect(
      screen.getByRole("button", { name: /Open 22621\.1 comparison for Acme Devices/ }),
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).includes("/v1/dashboard/gate-report?")),
    ).toBe(true);
    expect(fetchMock.mock.calls.every(([url]) => String(url).startsWith("/v1/"))).toBe(true);
  });

  it("changes ring and time window using only same-origin snapshot requests", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByRole("heading", { name: "Active build gates" });

    await user.click(screen.getByRole("button", { name: "Beta ring, Pre-release" }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes("ring=beta"))).toBe(true),
    );
    await user.selectOptions(screen.getByLabelText("Ring data window"), "6");
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes("hours=6"))).toBe(true),
    );
    expect(screen.getByText(/Engineering triage · beta/)).toBeInTheDocument();
    expect(fetchMock.mock.calls.every(([url]) => String(url).startsWith("/v1/"))).toBe(true);
  });

  it("shows a retryable busy state, then recovers", async () => {
    const user = userEvent.setup();
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ error: "busy" }, 429))
      .mockImplementation(async (input) => {
        const url = new URL(String(input), window.location.origin);
        if (url.pathname === "/v1/dashboard/snapshot") {
          return jsonResponse(snapshotFor("canary", 24, url.searchParams.get("build")));
        }
        return jsonResponse(gateReportFixture);
      });
    render(<App />);

    expect(await screen.findByRole("alert")).toHaveTextContent("local data store is busy");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Active build gates" })).toBeInTheDocument();
  });

  it("keeps the last validated snapshot and marks it stale when polling fails", async () => {
    vi.useFakeTimers();
    let snapshotRequests = 0;
    fetchMock.mockImplementation(async (input) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === "/v1/dashboard/snapshot") {
        snapshotRequests += 1;
        return snapshotRequests === 1
          ? jsonResponse(snapshotFor("canary", 24, null))
          : jsonResponse({ error: "busy" }, 429);
      }
      return jsonResponse(gateReportFixture);
    });
    render(<App />);

    await act(async () => {
      for (let index = 0; index < 8; index += 1) await Promise.resolve();
    });
    expect(screen.getByRole("heading", { name: "Active build gates" })).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
      for (let index = 0; index < 8; index += 1) await Promise.resolve();
    });
    expect(screen.getByRole("status")).toHaveTextContent("Showing the last validated snapshot");
    expect(screen.getByRole("heading", { name: "Active build gates" })).toBeInTheDocument();
  });
});
