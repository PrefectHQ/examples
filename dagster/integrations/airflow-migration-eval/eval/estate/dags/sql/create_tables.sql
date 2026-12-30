CREATE TABLE IF NOT EXISTS orders (ds TEXT, order_id TEXT, sku TEXT, quantity INTEGER, unit_price REAL, status TEXT);
CREATE TABLE IF NOT EXISTS run_windows (ds TEXT PRIMARY KEY, prev_ds TEXT, next_ds TEXT, execution_date TEXT, ds_nodash TEXT, week_ago TEXT);
CREATE TABLE IF NOT EXISTS daily_summary (ds TEXT PRIMARY KEY, orders INTEGER, units INTEGER, paid_revenue REAL, prev_ds TEXT);
