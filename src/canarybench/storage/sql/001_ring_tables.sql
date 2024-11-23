-- Applied once per v1 ring. A generated constant cannot disagree with its partition.
CREATE SCHEMA ring_{ring};

CREATE TABLE ring_{ring}.raw_telemetry (
    schema_version VARCHAR NOT NULL CHECK (schema_version = 'v1'),
    device_id_hash VARCHAR NOT NULL CHECK (regexp_full_match(device_id_hash, '[0-9a-f]{64}')),
    ring VARCHAR GENERATED ALWAYS AS ('{ring}') VIRTUAL,
    os_build VARCHAR NOT NULL CHECK (regexp_full_match(os_build, '[0-9]{1,10}(\.[0-9]{1,10}){0,3}')),
    oem_model VARCHAR NOT NULL CHECK (length(oem_model) BETWEEN 1 AND 128 AND trim(oem_model) = oem_model),
    bios_version VARCHAR CHECK (length(bios_version) BETWEEN 1 AND 128 AND trim(bios_version) = bios_version),
    gpu_driver_version VARCHAR CHECK (
        length(gpu_driver_version) BETWEEN 1 AND 128 AND trim(gpu_driver_version) = gpu_driver_version
    ),
    boot_duration_ms UINTEGER,
    battery_drain_mw_hr DOUBLE CHECK (battery_drain_mw_hr BETWEEN 0 AND 4294967295),
    app_hang_count UINTEGER NOT NULL,
    app_crash_count UINTEGER NOT NULL,
    idle_cpu_pct DOUBLE NOT NULL CHECK (idle_cpu_pct BETWEEN 0 AND 100),
    working_set_mb DOUBLE NOT NULL CHECK (working_set_mb BETWEEN 0 AND 4294967295),
    captured_at TIMESTAMPTZ NOT NULL CHECK (isfinite(captured_at)),
    PRIMARY KEY (device_id_hash, captured_at)
);

CREATE TABLE ring_{ring}.hourly_cohort_rollups (
    hour_start TIMESTAMPTZ NOT NULL CHECK (
        isfinite(hour_start) AND time_bucket(INTERVAL '1 hour', hour_start) = hour_start
    ),
    ring VARCHAR GENERATED ALWAYS AS ('{ring}') VIRTUAL,
    os_build VARCHAR NOT NULL,
    oem_model VARCHAR NOT NULL,
    gpu_driver_version VARCHAR,
    sample_count UBIGINT NOT NULL CHECK (sample_count > 0),
    device_count UBIGINT NOT NULL CHECK (device_count BETWEEN 1 AND sample_count),
    boot_sample_count UBIGINT NOT NULL CHECK (boot_sample_count <= sample_count),
    boot_duration_ms_avg DOUBLE,
    boot_duration_ms_p50 DOUBLE,
    boot_duration_ms_p95 DOUBLE,
    boot_duration_ms_p99 DOUBLE,
    battery_sample_count UBIGINT NOT NULL CHECK (battery_sample_count <= sample_count),
    battery_drain_mw_hr_avg DOUBLE,
    battery_drain_mw_hr_p50 DOUBLE,
    battery_drain_mw_hr_p95 DOUBLE,
    battery_drain_mw_hr_p99 DOUBLE,
    app_hang_total UBIGINT NOT NULL,
    app_crash_total UBIGINT NOT NULL,
    idle_cpu_pct_avg DOUBLE NOT NULL,
    working_set_mb_avg DOUBLE NOT NULL
);

-- SQL UNIQUE treats NULLs as distinct. The contract forbids empty driver labels.
CREATE UNIQUE INDEX cohort_hour ON ring_{ring}.hourly_cohort_rollups (
    hour_start, os_build, oem_model, coalesce(gpu_driver_version, '')
);

CREATE TABLE ring_{ring}.build_gate_verdicts (
    ring VARCHAR GENERATED ALWAYS AS ('{ring}') VIRTUAL,
    baseline_build VARCHAR NOT NULL CHECK (
        regexp_full_match(baseline_build, '[0-9]{1,10}(\.[0-9]{1,10}){0,3}')
    ),
    candidate_build VARCHAR NOT NULL CHECK (
        regexp_full_match(candidate_build, '[0-9]{1,10}(\.[0-9]{1,10}){0,3}')
    ),
    evaluated_at TIMESTAMPTZ NOT NULL CHECK (isfinite(evaluated_at)),
    verdict VARCHAR NOT NULL CHECK (verdict IN ('PASS', 'WARN', 'BLOCK')),
    PRIMARY KEY (baseline_build, candidate_build, evaluated_at)
);
