-- One row per run: what the scheduler said the window was.
INSERT OR REPLACE INTO run_windows (ds, prev_ds, next_ds, execution_date, ds_nodash, week_ago)
VALUES ('{{ ds }}', '{{ prev_ds }}', '{{ next_ds }}', '{{ execution_date }}', '{{ ds_nodash }}', '{{ macros.ds_add(ds, -7) }}')
