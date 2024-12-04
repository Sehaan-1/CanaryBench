import dashboardFixture from "../../../schemas/dashboard/v1/examples/dashboard-snapshot.json";
import gateReportFixture from "../../../schemas/dashboard/v1/examples/gate-report.json";

import { beforeEach, describe, expect, it, vi } from "vitest";

import { DashboardApiError, getDashboardSnapshot, getGateReport } from "./client";

const fetchMock = vi.fn<typeof fetch>();

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

describe("same-origin dashboard client", () => {
  it("uses relative, no-store GETs and validates returned query identity", async () => {
    fetchMock.mockResolvedValue(jsonResponse(dashboardFixture));
    const snapshot = await getDashboardSnapshot({ ring: "canary", hours: 24, build: "22621.1" });

    expect(snapshot.ring).toBe("canary");
    expect(fetchMock).toHaveBeenCalledOnce();
    const call = fetchMock.mock.calls[0];
    if (call === undefined) throw new Error("expected fetch to be called");
    const [url, options] = call;
    expect(url).toBe("/v1/dashboard/snapshot?ring=canary&hours=24&build=22621.1");
    expect(String(url)).not.toMatch(/^https?:/);
    expect(options).toMatchObject({ method: "GET", cache: "no-store", credentials: "same-origin" });
  });

  it("rejects a valid-shaped response for the wrong build", async () => {
    fetchMock.mockResolvedValue(jsonResponse(dashboardFixture));
    await expect(
      getDashboardSnapshot({ ring: "canary", hours: 24, build: "22621.0" }),
    ).rejects.toMatchObject({ code: "protocol" });
  });

  it("loads one immutable gate report and binds it to its requested identity", async () => {
    fetchMock.mockResolvedValue(jsonResponse(gateReportFixture));
    const report = await getGateReport("canary", {
      baseline_build: "22621.0",
      candidate_build: "22621.1",
      evaluated_at: "2026-12-12T11:00:00Z",
    });

    expect(report.verdict).toBe("PASS");
    const call = fetchMock.mock.calls[0];
    if (call === undefined) throw new Error("expected fetch to be called");
    const [url, options] = call;
    expect(String(url)).toContain("/v1/dashboard/gate-report?");
    expect(String(url)).toContain("evaluated_at=2026-12-12T11%3A00%3A00Z");
    expect(options).toMatchObject({ method: "GET", cache: "no-store", credentials: "same-origin" });
  });

  it("maps stable server problem codes to sanitized messages", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ error: "busy" }, 429));
    await expect(
      getDashboardSnapshot({ ring: "canary", hours: 6, build: undefined }),
    ).rejects.toMatchObject({
      code: "busy",
      message: expect.stringContaining("local data store is busy"),
    });

    fetchMock.mockResolvedValue(jsonResponse({ error: "internal SQL text must not escape" }, 500));
    await expect(
      getDashboardSnapshot({ ring: "canary", hours: 6, build: undefined }),
    ).rejects.toBeInstanceOf(DashboardApiError);
    await expect(
      getDashboardSnapshot({ ring: "canary", hours: 6, build: undefined }),
    ).rejects.toMatchObject({
      code: "stored_report_invalid",
    });
  });

  it("rejects malformed and schema-invalid responses", async () => {
    fetchMock.mockResolvedValue(new Response("{", { status: 200 }));
    await expect(
      getDashboardSnapshot({ ring: "canary", hours: 24, build: undefined }),
    ).rejects.toMatchObject({
      code: "protocol",
    });

    const unsafe = { ...dashboardFixture, private_hash: "should not be present" };
    fetchMock.mockResolvedValue(jsonResponse(unsafe));
    await expect(
      getDashboardSnapshot({ ring: "canary", hours: 24, build: undefined }),
    ).rejects.toMatchObject({
      code: "protocol",
    });
  });

  it("distinguishes its deadline from caller cancellation", async () => {
    fetchMock.mockImplementation(
      (_input, init) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener(
            "abort",
            () => reject(new DOMException("Aborted", "AbortError")),
            { once: true },
          );
        }),
    );
    vi.useFakeTimers();
    const timedRequest = getDashboardSnapshot({ ring: "canary", hours: 24, build: undefined });
    const timeoutAssertion = expect(timedRequest).rejects.toMatchObject({ code: "timeout" });
    await vi.advanceTimersByTimeAsync(4_001);
    await timeoutAssertion;

    const controller = new AbortController();
    const cancelledRequest = getDashboardSnapshot(
      { ring: "canary", hours: 24, build: undefined },
      controller.signal,
    );
    const cancellationAssertion = expect(cancelledRequest).rejects.toMatchObject({
      name: "AbortError",
    });
    controller.abort();
    await cancellationAssertion;
  });
});
