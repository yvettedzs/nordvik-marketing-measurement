-- 02_sudden_drops.sql
-- CHECK:  one day's events fall sharply below the recent level.
-- METHOD: same logic as sql/02_weekly_volume_anomalies.sql, on days instead of weeks: compare the run date with
--         the median of the previous 28 days.
-- RULE:   FLAG when the count is more than 25% below the median AND more than 3 standard errors below it
--         (standard error approximated as the square root of the median, as for count data).
-- LIMIT:  can never flag when the median is 9 or less, because 9 - 3 * sqrt(9) = 0. Check 03 covers small markets.
-- ACTION: compare with releases, campaigns and holidays before treating it as a tracking error.
WITH baseline AS (
    SELECT market, event_name, MEDIAN(n) AS expected
    FROM daily_counts
    WHERE event_date BETWEEN getvariable('run_date') - 28 AND getvariable('run_date') - 1
    GROUP BY market, event_name
)
SELECT market, event_name, d.n AS actual, expected, 1 AS days
FROM daily_counts d JOIN baseline USING (market, event_name)
WHERE d.event_date = getvariable('run_date')
  AND d.n / expected - 1 < -0.25
  AND d.n < expected - 3 * SQRT(expected)
ORDER BY market, event_name;
