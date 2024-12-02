SELECT
    os_build,
    oem_model,
    gpu_driver_version,
    count(*) AS observations,
    count(DISTINCT device_id_hash) AS devices,
    count(boot_duration_ms) AS boot_samples,
    quantile_cont(boot_duration_ms, 0.95) AS boot_p95_ms,
    count(battery_drain_mw_hr) AS battery_samples,
    quantile_cont(battery_drain_mw_hr, 0.95) AS battery_p95_mwh,
    sum(app_hang_count) AS hang_events,
    sum(app_crash_count) AS crash_events,
    quantile_cont(idle_cpu_pct, 0.05) AS idle_cpu_p05_pct,
    avg(working_set_mb) AS working_set_mean_mb
FROM ring_{ring}.raw_telemetry
WHERE captured_at >= $start_at AND captured_at < $end_at
  AND os_build IN (
      SELECT os_build
      FROM ring_{ring}.raw_telemetry
      WHERE captured_at >= $start_at AND captured_at < $end_at
      GROUP BY os_build
      ORDER BY max(captured_at) DESC, os_build DESC
      LIMIT $build_limit
  )
GROUP BY os_build, oem_model, gpu_driver_version
ORDER BY count(*) DESC, oem_model, coalesce(gpu_driver_version, '')
LIMIT $cohort_limit
