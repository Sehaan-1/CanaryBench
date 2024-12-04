import type { DashboardSnapshot } from "../contracts/dashboard";
import { formatCount } from "../format";

type Props = {
  builds: DashboardSnapshot["builds"];
  truncated: boolean;
  selectedBuild: string | null;
  onSelect: (build: string) => void;
};

export function BuildVolume({ builds, truncated, selectedBuild, onSelect }: Props) {
  if (builds.length === 0) {
    return <p className="empty-inline">No builds were observed in this window.</p>;
  }

  const maximum = Math.max(...builds.map((item) => item.observations));
  return (
    <div className="build-volume">
      <div className="build-volume__list">
        {builds
          .filter((_, index) => index < 5)
          .map((item) => (
            <button
              aria-pressed={selectedBuild === item.os_build}
              className="build-volume__item"
              key={item.os_build}
              onClick={() => onSelect(item.os_build)}
              type="button"
            >
              <span className="build-volume__label">{item.os_build}</span>
              <label className="build-volume__meter">
                <span className="sr-only">
                  {formatCount(item.observations)} observations for build {item.os_build}
                </span>
                <progress className="build-volume__bar" max={maximum} value={item.observations} />
              </label>
              <span className="build-volume__count">{formatCount(item.observations)}</span>
            </button>
          ))}
      </div>
      <p className="panel-footnote">
        {truncated
          ? "Showing the 5 most recently observed builds; older builds are omitted."
          : "Recent builds, ordered by latest observation."}
      </p>
    </div>
  );
}
