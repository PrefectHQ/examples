"""DbtProjectComponent for one slice of a dbt project.

The transform layer loads the same dbt project twice: once for the models
partitioned by day and once for the rolling summaries, because one dbt
component can't mix partitioned and unpartitioned models. This subclass
adds two things to the stock component:

- Models tagged `daily` in dbt get the project's daily partitions from
  policies.py, the same object the raw tables use.
- The cached manifest is keyed by op name as well as project, so the two
  instances don't share one cache entry. (That cache is gitignored, so a
  hosted deploy doesn't have it; deploy.sh ships dbt's own manifest instead,
  which the component falls back to.)
- Column metadata works on MotherDuck. To fetch it, dagster-dbt opens its
  own read-only connection and first turns the DuckDB path into an absolute
  file path, which breaks an `md:` path, and it opens the connection read
  only, which dbt-duckdb can't start on MotherDuck.
  `_MotherDuckSafeDbtCliResource` undoes both for `md:` paths. (Read only is
  there because a DuckDB file allows one writer; MotherDuck allows many.)
"""

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import dagster as dg
from dagster.components.utils.defs_state import DefsStateConfig
from dagster_dbt import DbtCliResource, DbtProject, DbtProjectComponent

from nyc_311_lineage import policies


class _MotherDuckSafeDbtCliResource(DbtCliResource):
    def _initialize_dbt_core_adapter(self, args: Sequence[str]):
        adapter = super()._initialize_dbt_core_adapter(args)
        credentials = adapter.config.credentials
        path = str(getattr(credentials, "path", ""))
        if "md:" in path and not path.startswith("md:"):
            # "/abs/project/dir/md:nyc_311" -> "md:nyc_311"
            credentials.path = path[path.index("md:") :]
            (credentials.config_options or {}).pop("access_mode", None)
        return adapter


class DbtSliceComponent(DbtProjectComponent):
    def execute(self, context: dg.AssetExecutionContext, dbt: DbtCliResource) -> Iterator:
        yield from super().execute(
            context, _MotherDuckSafeDbtCliResource(**dbt._get_non_default_public_field_values())
        )

    def get_asset_spec(
        self, manifest: Mapping[str, Any], unique_id: str, project: DbtProject | None
    ) -> dg.AssetSpec:
        spec = super().get_asset_spec(manifest, unique_id, project)
        if "daily" in self.get_resource_props(manifest, unique_id).get("tags", []):
            spec = spec.replace_attributes(partitions_def=policies.DAILY)
        return spec

    @property
    def defs_state_config(self) -> DefsStateConfig:
        base = super().defs_state_config
        name = self.op.name if self.op and self.op.name else "default"
        return DefsStateConfig(
            key=f"{base.key}[{name}]",
            management_type=base.management_type,
            refresh_if_dev=base.refresh_if_dev,
        )
