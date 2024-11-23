"""Storage records, not an evaluation API."""

from canarybench.contracts.gate import Verdict
from canarybench.contracts.v1 import Build, Ring, StrictRecord, UtcTimestamp


class GateVerdict(StrictRecord):
    """A decision already made for a candidate entering the specified ring."""

    ring: Ring
    baseline_build: Build
    candidate_build: Build
    evaluated_at: UtcTimestamp
    verdict: Verdict
