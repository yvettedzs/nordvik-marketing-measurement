-- 00_apply_fixes.sql
-- PURPOSE: build the corrected views that every check reads. The raw feed is never edited.
-- INPUT:   raw_events, plus three tables of fixes a human has approved: fix_duplicates, fix_utms, fix_outages.

-- Duplicates: keep one row for each transaction_id on the approved list.
-- UTMs: replace an approved broken combination with the right one (IS NOT DISTINCT FROM also matches empty values).
CREATE OR REPLACE VIEW events AS
WITH deduplicated AS (
    SELECT r.*
    FROM raw_events r
    LEFT JOIN fix_duplicates d ON r.transaction_id = d.transaction_id
    QUALIFY d.transaction_id IS NULL
         OR ROW_NUMBER() OVER (PARTITION BY r.transaction_id ORDER BY r.event_date) = 1
)
SELECT e.event_date, e.event_name, e.market, e.transaction_id, e.value_eur,
       CASE WHEN u.market IS NULL THEN e.utm_source   ELSE u.new_source   END AS utm_source,
       CASE WHEN u.market IS NULL THEN e.utm_medium   ELSE u.new_medium   END AS utm_medium,
       CASE WHEN u.market IS NULL THEN e.utm_campaign ELSE u.new_campaign END AS utm_campaign
FROM deduplicated e
LEFT JOIN fix_utms u
       ON e.market = u.market
      AND e.utm_source   IS NOT DISTINCT FROM u.old_source
      AND e.utm_medium   IS NOT DISTINCT FROM u.old_medium
      AND e.utm_campaign IS NOT DISTINCT FROM u.old_campaign;

-- One row per day, market and event, with a real 0 where nothing arrived.
-- Days approved as an outage are left out, so they do not distort any baseline.
CREATE OR REPLACE VIEW daily_counts AS
WITH grid AS (
    SELECT * FROM (SELECT DISTINCT event_date FROM raw_events)
    CROSS JOIN expected_markets CROSS JOIN expected_events
),
counted AS (
    SELECT event_date, market, event_name, COUNT(*) AS n FROM events GROUP BY ALL
)
SELECT g.event_date, g.market, g.event_name, COALESCE(c.n, 0) AS n
FROM grid g
LEFT JOIN counted c USING (event_date, market, event_name)
WHERE NOT EXISTS (
    SELECT 1 FROM fix_outages o
    WHERE o.event_name = g.event_name
      AND o.market IN (g.market, 'ALL')
      AND g.event_date BETWEEN o.start_date AND o.end_date
);
