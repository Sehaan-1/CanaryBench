import type { GateHistoryEntry, Ring } from "../contracts/dashboard";
import { formatTimestamp } from "../format";
import { StatusBadge } from "./StatusBadge";

export function gateKey(ring: Ring, entry: GateHistoryEntry): string {
  return JSON.stringify([ring, entry.baseline_build, entry.candidate_build, entry.evaluated_at]);
}

type Props = {
  ring: Ring;
  entries: GateHistoryEntry[];
  selectedKey: string | undefined;
  onSelect: (entry: GateHistoryEntry) => void;
};

export function GateHistory({ ring, entries, selectedKey, onSelect }: Props) {
  if (entries.length === 0) {
    return (
      <div className="empty-state empty-state--compact">
        <span className="empty-state__mark" aria-hidden="true">
          ◷
        </span>
        <h3>No saved decisions yet</h3>
        <p>Run the offline regression gate to add an auditable verdict for this ring.</p>
      </div>
    );
  }

  return (
    <ol className="gate-list" aria-label={`Recent saved gate decisions for ${ring}`}>
      {entries.map((entry) => {
        const key = gateKey(ring, entry);
        const isSelected = selectedKey === key;
        const content = (
          <>
            <span className="gate-list__status">
              <StatusBadge verdict={entry.verdict} />
            </span>
            <span className="gate-list__builds">
              <span className="gate-list__candidate">{entry.candidate_build}</span>
              <span className="gate-list__arrow" aria-hidden="true">
                ←
              </span>
              <span className="gate-list__baseline">{entry.baseline_build}</span>
            </span>
            <span className="gate-list__time">{formatTimestamp(entry.evaluated_at)}</span>
            <span
              className={`gate-list__evidence${entry.report_available ? "" : " gate-list__evidence--legacy"}`}
            >
              {entry.report_available ? "Evidence" : "Legacy verdict"}
            </span>
            <span className="gate-list__chevron" aria-hidden="true">
              {isSelected ? "−" : "+"}
            </span>
          </>
        );
        return (
          <li
            className={`gate-list__row${isSelected ? " gate-list__row--selected" : ""}`}
            key={key}
          >
            {entry.report_available ? (
              <button
                aria-controls="gate-evidence-panel"
                aria-expanded={isSelected}
                aria-label={`${entry.verdict}: candidate ${entry.candidate_build} compared with ${entry.baseline_build}, ${formatTimestamp(entry.evaluated_at)}. ${isSelected ? "Hide" : "Show"} evidence.`}
                className="gate-list__button"
                onClick={() => onSelect(entry)}
                type="button"
              >
                {content}
              </button>
            ) : (
              <div className="gate-list__button gate-list__button--legacy">{content}</div>
            )}
          </li>
        );
      })}
    </ol>
  );
}
