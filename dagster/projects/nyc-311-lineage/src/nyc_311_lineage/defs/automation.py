import dagster as dg


@dg.definitions
def automation() -> dg.Definitions:
    # Evaluates every asset's automation condition (see policies.py). It
    # starts on, so `dg dev` keeps the project up to date while it runs.
    return dg.Definitions(
        sensors=[
            dg.AutomationConditionSensorDefinition(
                name="keep_assets_current",
                target=dg.AssetSelection.all(),
                default_status=dg.DefaultSensorStatus.RUNNING,
            )
        ]
    )
