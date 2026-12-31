-- 05_broken_utms.sql
-- CHECK:  UTM tags on the run date that break the convention in the tracking plan (nordvik-tracking-demo repo).
-- RULE:   FLAG a tagged visit when a tag is missing, contains a capital letter or a space, uses a source/medium pair
--         that is not in the plan, or has a campaign that does not end in the market code.
-- LIMIT:  a misspelt campaign that still follows the rules is not caught. That needs a list of live campaigns.
-- ACTION: correct the link in the ad platform; map the broken values to the right ones in reporting.
WITH tagged AS (
    SELECT market, utm_source, utm_medium, utm_campaign, COUNT(*) AS rows_affected
    FROM events
    WHERE event_date = getvariable('run_date')
      AND COALESCE(utm_source, utm_medium, utm_campaign) IS NOT NULL
    GROUP BY ALL
),
tested AS (
    SELECT *,
           CASE
               WHEN utm_source IS NULL OR utm_medium IS NULL OR utm_campaign IS NULL THEN 'missing tag'
               WHEN regexp_matches(utm_source || utm_medium || utm_campaign, '[A-Z\s]') THEN 'capital letter or space'
               WHEN utm_medium <> 'affiliate'
                    AND (utm_source, utm_medium) NOT IN (('google', 'cpc'), ('meta', 'paid_social'),
                                                         ('tiktok', 'paid_social'), ('newsletter', 'email'))
                    THEN 'source and medium do not match the plan'
               WHEN NOT ends_with(utm_campaign, '_' || lower(market)) THEN 'campaign does not end in the market code'
           END AS problem
    FROM tagged
)
SELECT market, '*' AS event_name, utm_source, utm_medium, utm_campaign, rows_affected, problem
FROM tested
WHERE problem IS NOT NULL
ORDER BY market, utm_source, utm_medium, utm_campaign;
