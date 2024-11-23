CREATE VIEW main.raw_telemetry AS
SELECT * FROM ring_canary.raw_telemetry
UNION ALL SELECT * FROM ring_beta.raw_telemetry
UNION ALL SELECT * FROM ring_release.raw_telemetry;

CREATE VIEW main.hourly_cohort_rollups AS
SELECT * FROM ring_canary.hourly_cohort_rollups
UNION ALL SELECT * FROM ring_beta.hourly_cohort_rollups
UNION ALL SELECT * FROM ring_release.hourly_cohort_rollups;

CREATE VIEW main.build_gate_verdicts AS
SELECT * FROM ring_canary.build_gate_verdicts
UNION ALL SELECT * FROM ring_beta.build_gate_verdicts
UNION ALL SELECT * FROM ring_release.build_gate_verdicts;
