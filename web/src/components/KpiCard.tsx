type IconName = "observations" | "devices" | "time" | "gates";

type KpiCardProps = {
  label: string;
  value: string;
  note: string;
  icon: IconName;
};

function KpiIcon({ icon }: { icon: IconName }) {
  const paths: Record<IconName, string> = {
    observations: "M3 12h4l2-7 4 14 2-7h6",
    devices: "M4 5.5h16v11H4z M9 20h6 M12 16.5V20",
    time: "M12 7v5l3 2 M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
    gates: "M12 3 20 6v5c0 5-3.5 8.5-8 10-4.5-1.5-8-5-8-10V6z M8.5 12l2.3 2.3 4.8-4.8",
  };
  return (
    <span className={`kpi-icon kpi-icon--${icon}`} aria-hidden="true">
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <title>{icon} metric</title>
        <path d={paths[icon]} />
      </svg>
    </span>
  );
}

export function KpiCard({ label, value, note, icon }: KpiCardProps) {
  return (
    <article className="kpi-card">
      <div className="kpi-card__top">
        <span className="kpi-card__label">{label}</span>
        <KpiIcon icon={icon} />
      </div>
      <p className="kpi-card__value">{value}</p>
      <p className="kpi-card__note">{note}</p>
    </article>
  );
}
