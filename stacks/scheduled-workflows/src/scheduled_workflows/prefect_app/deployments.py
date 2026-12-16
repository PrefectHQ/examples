"""Serve one trigger policy at a time against a local Prefect server."""

import argparse

from prefect import serve
from prefect.schedules import Cron
from prefect.types.entrypoint import EntrypointType

from .flows import daily_orders, on_delivery


def deployments(mode: str):
    if mode == "delivery":
        return [
            daily_orders.to_deployment(
                name="report", entrypoint_type=EntrypointType.MODULE_PATH
            ),
            on_delivery.to_deployment(
                name="poll", interval=30, entrypoint_type=EntrypointType.MODULE_PATH
            ),
        ]
    return [
        daily_orders.to_deployment(
            name=mode,
            entrypoint_type=EntrypointType.MODULE_PATH,
            schedule=Cron("0 6 * * *", timezone="UTC"),
            parameters={"if_ready": mode == "if-ready"},
        )
    ]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["daily", "if-ready", "delivery"])
    serve(*deployments(parser.parse_args().mode))
