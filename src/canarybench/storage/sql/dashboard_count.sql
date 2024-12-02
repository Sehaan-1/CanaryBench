-- Stop after the snapshot budget plus one; never return a partial fleet window.
SELECT count(*)
FROM (
    SELECT 1
    FROM ring_{ring}.raw_telemetry
    WHERE captured_at >= $start_at AND captured_at < $end_at
    LIMIT $sample_limit
)
