SELECT
    baseline_build,
    candidate_build,
    evaluated_at,
    verdict,
    report_json,
    report_json IS NOT NULL AS report_available
FROM ring_{ring}.build_gate_verdicts
ORDER BY evaluated_at DESC, baseline_build, candidate_build
LIMIT $gate_limit
