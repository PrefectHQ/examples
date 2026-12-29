"""Static input only. An automated edit fixed the call but left the old import."""

from airflow.datasets import Dataset  # noqa: F401
from airflow.sdk import Asset, dag, task


@dag(schedule="@daily", catchup=False)
def orders():
    @task(outlets=[Asset("s3://warehouse/orders")])
    def export(ds=None):
        return f"orders/{ds}.csv"

    export()


orders()
