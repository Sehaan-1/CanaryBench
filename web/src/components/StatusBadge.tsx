import type { Verdict } from "../contracts/dashboard";

export function StatusBadge({ verdict }: { verdict: Verdict }) {
  return <span className={`status-badge status-badge--${verdict.toLowerCase()}`}>{verdict}</span>;
}
