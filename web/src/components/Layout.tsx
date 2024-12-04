import type { ReactNode } from "react";

import type { Ring } from "../contracts/dashboard";
import { formatTimestamp } from "../format";

export const RINGS: { value: Ring; label: string; short: string; hint: string }[] = [
  { value: "canary", label: "Canary", short: "01", hint: "Early validation" },
  { value: "beta", label: "Beta", short: "02", hint: "Pre-release" },
  { value: "release", label: "Release", short: "03", hint: "Production" },
];

export function Header({ ring, onRingChange }: { ring: Ring; onRingChange: (ring: Ring) => void }) {
  return (
    <header className="topbar">
      <a className="brand" href="/dashboard/" aria-label="CanaryBench dashboard home">
        <span className="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 36 36" fill="none">
            <title>CanaryBench</title>
            <path
              d="M18 2.5 32 10.25v15.5L18 33.5 4 25.75v-15.5L18 2.5Z"
              stroke="currentColor"
              strokeWidth="1.5"
            />
            <path
              d="M11 13.2a8.2 8.2 0 0 1 12.3-1.7M25 22.8a8.2 8.2 0 0 1-12.3 1.7"
              stroke="currentColor"
              strokeWidth="1.7"
              strokeLinecap="round"
            />
            <path
              d="m22.5 8.8 1.2 3.5-3.6-.9m-6.6 16.8-1.2-3.5 3.6.9"
              stroke="currentColor"
              strokeWidth="1.7"
              strokeLinejoin="round"
            />
          </svg>
        </span>
        <span className="brand__wordmark">
          Canary<span>Bench</span>
        </span>
      </a>
      <div className="topbar__right">
        <div className="environment-pill">
          <span aria-hidden="true" />
          Local receiver
        </div>
        <a className="topbar__link" href="/health" target="_blank" rel="noreferrer">
          Receiver status <span aria-hidden="true">↗</span>
        </a>
      </div>
      <nav className="ring-nav" aria-label="Deployment ring">
        {RINGS.map((item) => (
          <button
            aria-pressed={ring === item.value}
            aria-label={`${item.label} ring, ${item.hint}`}
            className={`ring-tab${ring === item.value ? " ring-tab--active" : ""}`}
            key={item.value}
            onClick={() => onRingChange(item.value)}
            type="button"
          >
            <span className="ring-tab__index">{item.short}</span>
            <span className="ring-tab__label">{item.label}</span>
          </button>
        ))}
      </nav>
    </header>
  );
}

export function SectionHeading({
  eyebrow,
  title,
  detail,
  trailing,
  titleId,
}: {
  eyebrow: string;
  title: string;
  detail?: string;
  trailing?: ReactNode;
  titleId?: string;
}) {
  return (
    <div className="section-heading">
      <div>
        <p className="eyebrow">{eyebrow}</p>
        <h2 id={titleId}>{title}</h2>
        {detail ? <p className="section-heading__detail">{detail}</p> : null}
      </div>
      {trailing ? <div className="section-heading__trailing">{trailing}</div> : null}
    </div>
  );
}

export function LoadingPanel() {
  return (
    <div className="loading-panel" role="status" aria-live="polite">
      <span className="loading-panel__spinner" aria-hidden="true" />
      <span>Reading a bounded snapshot from the local store…</span>
    </div>
  );
}

export function FailurePanel({
  message,
  code,
  retry,
}: {
  message: string;
  code: string;
  retry: () => void;
}) {
  return (
    <div className="failure-panel" role="alert">
      <span className="failure-panel__icon" aria-hidden="true">
        !
      </span>
      <div className="failure-panel__copy">
        <p className="eyebrow">Snapshot unavailable · {code.replaceAll("_", " ")}</p>
        <h2>We couldn’t read the local store.</h2>
        <p>{message}</p>
      </div>
      <button className="button button--secondary" onClick={retry} type="button">
        Try again
      </button>
    </div>
  );
}

export function StaleNotice({ message, retry }: { message: string; retry: () => void }) {
  return (
    <div className="stale-notice" role="status">
      <span className="stale-notice__dot" aria-hidden="true" />
      <span>Showing the last validated snapshot. {message}</span>
      <button onClick={retry} type="button">
        Retry now
      </button>
    </div>
  );
}

export function EmptyDashboard({ generatedAt }: { generatedAt: string }) {
  return (
    <div className="empty-dashboard">
      <div className="empty-dashboard__icon" aria-hidden="true">
        <svg viewBox="0 0 48 48" fill="none">
          <title>Observation volume overview</title>
          <path
            d="M10 34V17m9 17V10m10 24V22m9 12V14"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
          />
          <path d="M6 40h36" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        </svg>
      </div>
      <p className="eyebrow">A clean slate</p>
      <h2>No observations in this window</h2>
      <p>
        The receiver is ready. Once telemetry arrives for this ring, build and hardware summaries
        will appear here.
      </p>
      <span>Snapshot checked {formatTimestamp(generatedAt)}</span>
    </div>
  );
}

export function Footer() {
  return (
    <footer className="footer">
      <span>
        CanaryBench <span className="footer__version">/ Local fleet observability</span>
      </span>
      <span>
        <i aria-hidden="true" />
        Private by design · No external requests
      </span>
    </footer>
  );
}
