SELECT report_json
FROM ring_{ring}.build_gate_verdicts
WHERE baseline_build = $baseline_build
  AND candidate_build = $candidate_build
  AND evaluated_at = $evaluated_at
