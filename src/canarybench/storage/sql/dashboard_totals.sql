SELECT
    count(*) AS observations,
    count(DISTINCT device_id_hash) AS devices,
    max(captured_at) AS latest_sample_at
FROM ring_{ring}.raw_telemetry
WHERE captured_at >= $start_at AND captured_at < $end_at
