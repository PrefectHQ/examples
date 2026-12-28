import dagster as dg

# Off until you turn it on in the UI. The server's 36-hour limit assumes it runs.
daily_refresh = dg.ScheduleDefinition(
    name="daily_refresh", target="*", cron_schedule="0 6 * * *"
)
