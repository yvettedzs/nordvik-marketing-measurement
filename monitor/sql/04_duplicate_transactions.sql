-- 04_duplicate_transactions.sql
-- CHECK:  the same transaction_id arrives more than once, so revenue is counted twice.
-- RULE:   FLAG every purchase ID seen more than once in the last 28 days, if a copy arrived on the run date.
-- ACTION: remove the extra copies from reporting, and stop the purchase tag firing on a reloaded thank-you page.
WITH repeated AS (
    SELECT market, transaction_id, COUNT(*) - 1 AS extra_rows,
           MAX(value_eur) * (COUNT(*) - 1) AS extra_value
    FROM events
    WHERE event_name = 'purchase'
      AND event_date BETWEEN getvariable('run_date') - 27 AND getvariable('run_date')
    GROUP BY market, transaction_id
    HAVING COUNT(*) > 1 AND MAX(event_date) = getvariable('run_date')
)
SELECT market, 'purchase' AS event_name,
       SUM(extra_rows)::INT AS extra_rows,
       SUM(extra_value) AS extra_value_eur,
       LIST(transaction_id ORDER BY transaction_id) AS transaction_ids
FROM repeated
GROUP BY market
ORDER BY market;
