-- 01_missing_events.sql
-- CHECK:  an event stopped arriving completely.
-- METHOD: count events on the run date and compare with the median of the previous 28 days.
-- RULE:   FLAG when the count is 0 and at least 7 were expected. At 7 expected, a random zero happens
--         less than once in 1,000 days. If a market expects fewer than 7, use the last 2 days together.
--         Also flag when the event is zero in every market at once.
-- ACTION: check the GTM trigger and the consent banner, and whether the shop released a change that day.
WITH baseline AS (
    SELECT market, event_name, MEDIAN(n) AS expected
    FROM daily_counts
    WHERE event_date BETWEEN getvariable('run_date') - 28 AND getvariable('run_date') - 1
    GROUP BY market, event_name
),
recent AS (
    SELECT market, event_name,
           MAX(n) FILTER (event_date = getvariable('run_date'))     AS today,
           MAX(n) FILTER (event_date = getvariable('run_date') - 1) AS yesterday
    FROM daily_counts
    GROUP BY market, event_name
),
joined AS (
    SELECT *, SUM(today) OVER (PARTITION BY event_name)    AS today_all_markets,
              SUM(expected) OVER (PARTITION BY event_name) AS expected_all_markets
    FROM recent JOIN baseline USING (market, event_name)
)
SELECT market, event_name, today AS actual, expected, 1 AS days
FROM joined
WHERE today = 0
  AND (expected >= 7
       OR (yesterday = 0 AND 2 * expected >= 7)
       OR (today_all_markets = 0 AND expected_all_markets >= 7))
ORDER BY market, event_name;
