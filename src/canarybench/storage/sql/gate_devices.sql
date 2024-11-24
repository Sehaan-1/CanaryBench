-- Each limit includes one overflow row. Reject overflow before calling the evaluator.
WITH selected AS (
    SELECT * FROM ring_{ring}.raw_telemetry
    WHERE captured_at >= $start_at AND captured_at < $end_at
      AND os_build IN ($baseline, $candidate)
    LIMIT $observation_limit
), memberships AS (
    SELECT
        device_id_hash, os_build, oem_model, gpu_driver_version,
        count(*) AS samples,
        count(boot_duration_ms) AS boot_samples,
        count(battery_drain_mw_hr) AS battery_samples,
        avg(boot_duration_ms) AS boot_duration_ms,
        favg(battery_drain_mw_hr ORDER BY captured_at) AS battery_drain_mw_hr,
        avg(app_hang_count) AS app_hang_count,
        avg(app_crash_count) AS app_crash_count,
        favg(idle_cpu_pct ORDER BY captured_at) AS idle_cpu_pct,
        favg(working_set_mb ORDER BY captured_at) AS working_set_mb
    FROM selected
    GROUP BY device_id_hash, os_build, oem_model, gpu_driver_version
)
SELECT
    * EXCLUDE (device_id_hash),
    count(*) OVER (PARTITION BY device_id_hash) > 1 AS excluded
FROM memberships
LIMIT $membership_limit;
