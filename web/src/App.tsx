import { useEffect, useMemo, useState } from "react";

import { useDashboardSnapshot, useGateReport } from "./api/hooks";
import type { DashboardHours, GateHistoryEntry, Ring } from "./contracts/dashboard";
import { CohortSlicerTable } from "./components/CohortSlicerTable";
import { DistributionCulpritView } from "./components/DistributionCulpritView";
import {
  EmptyDashboard,
  FailurePanel,
  Footer,
  Header,
  LoadingPanel,
  SectionHeading,
  StaleNotice,
} from "./components/Layout";
import { RingGateSummary } from "./components/RingGateSummary";
import { gateKey } from "./components/GateHistory";
import { formatCount, formatTimestamp } from "./format";

const WINDOWS: { value: DashboardHours; label: string }[] = [
  { value: 1, label: "1 hour" },
  { value: 6, label: "6 hours" },
  { value: 24, label: "24 hours" },
  { value: 168, label: "7 days" },
];

export function App() {
  const [ring, setRing] = useState<Ring>("canary");
  const [hours, setHours] = useState<DashboardHours>(24);
  const [selectedGateKey, setSelectedGateKey] = useState<string>();
  const query = useMemo(() => ({ ring, hours, build: undefined }), [ring, hours]);
  const { snapshot, loading, error, stale, retry } = useDashboardSnapshot(query);
  const selectedGate = snapshot?.gates.find((entry) => gateKey(ring, entry) === selectedGateKey);
  const gateState = useGateReport(ring, selectedGate);

  useEffect(() => {
    if (
      !snapshot ||
      (selectedGateKey && snapshot.gates.some((entry) => gateKey(ring, entry) === selectedGateKey))
    ) {
      return;
    }
    const first = snapshot.gates[0];
    setSelectedGateKey(first ? gateKey(ring, first) : undefined);
  }, [ring, selectedGateKey, snapshot]);

  const changeRing = (nextRing: Ring): void => {
    setRing(nextRing);
    setSelectedGateKey(undefined);
  };

  const selectGate = (entry: GateHistoryEntry): void => {
    setSelectedGateKey(gateKey(ring, entry));
  };

  if (!snapshot) {
    return (
      <div className="app-shell app-shell--triage">
        <Header ring={ring} onRingChange={changeRing} />
        <main className="triage-main" aria-busy={loading}>
          {error ? (
            <FailurePanel message={error.message} code={error.code} retry={retry} />
          ) : (
            <LoadingPanel />
          )}
        </main>
        <Footer />
      </div>
    );
  }

  const activeWindow = WINDOWS.find((option) => option.value === hours);
  return (
    <div className="app-shell app-shell--triage">
      <Header ring={ring} onRingChange={changeRing} />
      <main className="triage-main" aria-busy={loading}>
        <section className="triage-page-heading" aria-labelledby="page-title">
          <div>
            <p className="triage-eyebrow">Engineering triage · {ring}</p>
            <h1 id="page-title">Build verdicts, cohorts, evidence.</h1>
            <p>
              Inspect the saved gate decision and trace adverse shifts to the affected hardware
              cohorts.
            </p>
          </div>
          <div className="triage-page-heading__meta">
            <span>
              {formatCount(snapshot.totals.observations)} observations · {activeWindow?.label}
            </span>
            <span>Latest sample · {formatTimestamp(snapshot.totals.latest_sample_at)}</span>
          </div>
        </section>

        <section className="triage-controls" aria-label="Dashboard controls">
          <label className="slicer-filter">
            <span>Ring data window</span>
            <select
              value={hours}
              onChange={(event) => setHours(Number(event.currentTarget.value) as DashboardHours)}
            >
              {WINDOWS.map((window) => (
                <option key={window.value} value={window.value}>
                  {window.label}
                </option>
              ))}
            </select>
          </label>
          <span className="triage-controls__source">
            Live receiver data · agent and replay batches share the selected ring store
          </span>
          <span className="triage-controls__refresh">Refreshes every 30 seconds while visible</span>
        </section>

        {stale && error ? <StaleNotice message={error.message} retry={retry} /> : null}
        {error && !stale ? (
          <FailurePanel message={error.message} code={error.code} retry={retry} />
        ) : null}

        <RingGateSummary
          ring={ring}
          builds={snapshot.builds}
          gates={snapshot.gates}
          selectedKey={selectedGateKey}
          onSelectGate={selectGate}
        />

        <CohortSlicerTable
          cohorts={snapshot.cohorts}
          gates={snapshot.gates}
          onSelectGate={selectGate}
        />

        {selectedGate ? (
          <section className="triage-section" aria-labelledby="selected-evidence-title">
            <SectionHeading
              eyebrow="Selected immutable gate report"
              title={`${selectedGate.baseline_build} → ${selectedGate.candidate_build}`}
              titleId="selected-evidence-title"
              detail={`Evaluated ${formatTimestamp(selectedGate.evaluated_at)} · ${selectedGate.verdict}`}
            />
            {!selectedGate.report_available ? (
              <p className="triage-empty">
                This legacy verdict has no saved evidence report to chart or export.
              </p>
            ) : gateState.loading ? (
              <LoadingPanel />
            ) : gateState.error ? (
              <FailurePanel
                message={gateState.error.message}
                code={gateState.error.code}
                retry={gateState.retry}
              />
            ) : gateState.report ? (
              <DistributionCulpritView report={gateState.report} />
            ) : null}
          </section>
        ) : (
          <section className="triage-section" aria-labelledby="selected-evidence-title">
            <SectionHeading
              eyebrow="Selected immutable gate report"
              title="Select a saved comparison"
              titleId="selected-evidence-title"
              detail="Choose an active build card or a cohort row to load its distribution and evidence."
            />
            {snapshot.gates.length === 0 ? (
              <EmptyDashboard generatedAt={snapshot.generated_at} />
            ) : (
              <p className="triage-empty">No gate comparison is selected.</p>
            )}
          </section>
        )}
      </main>
      <Footer />
    </div>
  );
}
