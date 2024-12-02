INSERT INTO ring_{ring}.hourly_cohort_rollups BY NAME
WITH cohorts AS (
    SELECT
        time_bucket(INTERVAL '1 hour', captured_at) AS hour_start,
        os_build,
        oem_model,
        gpu_driver_version,
        count(*) AS sample_count,
        count(DISTINCT device_id_hash) AS device_count,
        count(boot_duration_ms) AS boot_sample_count,
        avg(boot_duration_ms) AS boot_duration_ms_avg,
        quantile_cont(boot_duration_ms, [0.50, 0.95, 0.99]) AS boot_quantiles,
        count(battery_drain_mw_hr) AS battery_sample_count,
        avg(battery_drain_mw_hr) AS battery_drain_mw_hr_avg,
        quantile_cont(battery_drain_mw_hr, [0.50, 0.95, 0.99]) AS battery_quantiles,
        sum(app_hang_count) AS app_hang_total,
        sum(app_crash_count) AS app_crash_total,
        avg(idle_cpu_pct) AS idle_cpu_pct_avg,
        avg(working_set_mb) AS working_set_mb_avg
    FROM ring_{ring}.raw_telemetry
    WHERE captured_at >= $start_at AND captured_at < $end_at
    GROUP BY hour_start, os_build, oem_model, gpu_driver_version
)
SELECT
    * EXCLUDE (boot_quantiles, battery_quantiles),
    boot_quantiles[1] AS boot_duration_ms_p50,
    boot_quantiles[2] AS boot_duration_ms_p95,
    boot_quantiles[3] AS boot_duration_ms_p99,
    battery_quantiles[1] AS battery_drain_mw_hr_p50,
    battery_quantiles[2] AS battery_drain_mw_hr_p95,
    battery_quantiles[3] AS battery_drain_mw_hr_p99
FROM cohorts;
