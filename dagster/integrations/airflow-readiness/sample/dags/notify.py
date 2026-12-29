"""A manual DAG with no date dependencies."""

from airflow.sdk import dag, task


@dag(schedule=None)
def notify():
    @task
    def send():
        print("New orders are available")

    send()


notify()
