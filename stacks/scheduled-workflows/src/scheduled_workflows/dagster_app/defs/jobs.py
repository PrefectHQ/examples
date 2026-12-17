import dagster as dg

from .assets import daily_orders

report = dg.define_asset_job("report", selection=[daily_orders])
