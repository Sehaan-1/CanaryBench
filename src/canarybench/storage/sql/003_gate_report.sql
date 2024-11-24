-- Legacy and externally supplied verdicts have no regression report.
ALTER TABLE ring_{ring}.build_gate_verdicts ADD COLUMN report_json VARCHAR;
