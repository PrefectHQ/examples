"""Declare assets that live in other tools, so they show up in the lineage graph.

Dagster doesn't run these. They're there so that "what does this break?"
reaches past the warehouse: to the public datasets we read from, and to the
dashboard and spreadsheet that people outside the data team look at.
"""

import dagster as dg


class ExternalAssetsComponent(dg.Component, dg.Model, dg.Resolvable):
    """A list of external assets: other tools' datasets, dashboards and reports."""

    assets: list[dg.ResolvedAssetSpec]

    def build_defs(self, context: dg.ComponentLoadContext) -> dg.Definitions:
        return dg.Definitions(assets=self.assets)
