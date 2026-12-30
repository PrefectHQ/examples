INSERT OR REPLACE INTO daily_summary (ds, orders, units, paid_revenue, prev_ds)
SELECT '{{ ds }}', count(*), sum(quantity), round(sum(CASE WHEN status = 'paid' THEN quantity * unit_price ELSE 0 END), 2), '{{ prev_ds }}'
FROM orders
WHERE ds = '{{ ds }}'
