CREATE TABLE checkout_events AS
WITH traffic AS (
    SELECT DATE '2026-03-01' + (i // 40000)::INTEGER AS event_day,
           CASE WHEN i % 2 = 0 THEN 'mobile' ELSE 'desktop' END AS device,
           (i // 2) % 100 AS bucket
    FROM range(1000000) AS visits(i)
)
SELECT event_day, device,
       CASE WHEN event_day = DATE '2026-03-14' AND device = 'mobile' AND bucket < 10
                THEN 'failed'
            WHEN bucket < 2 THEN 'failed'
            ELSE 'paid' END AS outcome
FROM traffic;
