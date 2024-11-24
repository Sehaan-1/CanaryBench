"""Version-one comparison semantics and operator-adjustable release thresholds."""

from typing import Final, Literal, NamedTuple, Self

from pydantic import Field, model_validator

from .v1 import UINT32_MAX, StrictRecord

Metric = Literal[
    "boot_duration_ms",
    "battery_drain_mw_hr",
    "app_hang_count",
    "app_crash_count",
    "idle_cpu_pct",
    "working_set_mb",
]
Statistic = Literal["p05", "p95", "mean"]
Direction = Literal["higher", "lower"]


class MetricSpec(NamedTuple):
    name: Metric
    statistic: Statistic
    worse_when: Direction


METRICS: Final = (
    MetricSpec("boot_duration_ms", "p95", "higher"),
    MetricSpec("battery_drain_mw_hr", "p95", "higher"),
    MetricSpec("app_hang_count", "mean", "higher"),
    MetricSpec("app_crash_count", "mean", "higher"),
    MetricSpec("idle_cpu_pct", "p05", "lower"),
    MetricSpec("working_set_mb", "p95", "higher"),
)


class Limits(StrictRecord):
    warn_absolute: float = Field(gt=0, le=UINT32_MAX)
    block_absolute: float = Field(gt=0, le=UINT32_MAX)
    warn_pct: float = Field(ge=0, le=10_000)
    block_pct: float = Field(ge=0, le=10_000)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.warn_absolute >= self.block_absolute or self.warn_pct > self.block_pct:
            raise ValueError("blocking limits must not precede warning limits")
        return self


_EVENT_LIMITS = Limits(warn_absolute=0.002, block_absolute=0.005, warn_pct=0, block_pct=0)


class GatePolicy(StrictRecord):
    """Each metric override must explicitly supply both absolute and percentage limits."""

    min_devices: int = Field(default=30, ge=30, le=25_000)
    alpha: float = Field(default=0.05, gt=0, le=0.05)
    require_battery: bool = False
    boot_duration_ms: Limits = Limits(
        warn_absolute=500, block_absolute=1000, warn_pct=5, block_pct=10
    )
    battery_drain_mw_hr: Limits = Limits(
        warn_absolute=5, block_absolute=10, warn_pct=5, block_pct=10
    )
    app_hang_count: Limits = _EVENT_LIMITS
    app_crash_count: Limits = _EVENT_LIMITS
    idle_cpu_pct: Limits = Limits(warn_absolute=2, block_absolute=5, warn_pct=0, block_pct=0)
    working_set_mb: Limits = Limits(warn_absolute=128, block_absolute=256, warn_pct=5, block_pct=10)

    def limits(self, metric: Metric) -> Limits:
        limits: Limits = getattr(self, metric)
        return limits


DEFAULT_POLICY: Final = GatePolicy()
