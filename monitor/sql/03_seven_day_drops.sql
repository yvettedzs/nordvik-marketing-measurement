-- 03_seven_day_drops.sql
-- CHECK:  the last 7 days together fall sharply below the recent level. Built for small markets, where one day
--         has too few events to judge.
-- METHOD: add up the last 7 days and compare with the median of the four 7-day blocks before them.
-- RULE:   the same two conditions as check 02, applied to the 7-day total.
-- NOTE:   approved outage days are left out, so totals are scaled to the days that remain (at least 4 of 7).
-- LIMIT:  slow by design. A fault has to last most of a week, and small drops in small markets stay invisible.
WITH blocks AS (
    SELECT market, event_name,
           (getvariable('run_date') - event_date) // 7 AS block,   -- 0 = last 7 days, 1 to 4 = the blocks before
           SUM(n) AS total, COUNT(*) AS days
    FROM daily_counts
    WHERE event_date BETWEEN getvariable('run_date') - 34 AND getvariable('run_date')
    GROUP BY ALL
    HAVING COUNT(*) >= 4
),
baseline AS (
    SELECT market, event_name, MEDIAN(total / days) AS expected_per_day
    FROM blocks WHERE block >= 1
    GROUP BY market, event_name
)
SELECT market, event_name, total AS actual, ROUND(expected_per_day * days, 1) AS expected, days
FROM blocks JOIN baseline USING (market, event_name)
WHERE block = 0
  AND total / (expected_per_day * days) - 1 < -0.25
  AND total < expected_per_day * days - 3 * SQRT(expected_per_day * days)
ORDER BY market, event_name;
