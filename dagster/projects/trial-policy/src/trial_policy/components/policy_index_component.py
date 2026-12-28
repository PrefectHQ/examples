"""Dagster refreshes the search copy. The application separately decides when to use it."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import dagster as dg
from trial_policy.models import embed
from trial_policy.policy import TRIAL, digest, duration, extract, snapshot, valid


def make_definitions(root: Path, embed_texts=embed):
    @dg.asset
    def help_center(context: dg.AssetExecutionContext) -> dict:
        source = snapshot(root)
        context.add_output_metadata(
            {"revision": source["version"], "sha256": source["sha256"]}
        )
        return source

    @dg.asset
    def extracted_pages(context: dg.AssetExecutionContext, help_center: dict) -> dict:
        docs = extract(help_center, broken=(root / "first_paragraph_only").exists())
        context.add_output_metadata({"trial": docs[TRIAL]})
        return {"source": help_center, "docs": docs}

    @dg.asset_check(asset=extracted_pages, blocking=True)
    def matches_source(extracted_pages: dict) -> dg.AssetCheckResult:
        source, docs = extracted_pages["source"], extracted_pages["docs"]
        return dg.AssetCheckResult(
            passed=valid(source, docs),
            severity=dg.AssetCheckSeverity.ERROR,
            metadata={
                "source_days": duration(source["docs"][TRIAL]),
                "candidate_days": duration(docs[TRIAL]),
                "candidate_text": docs[TRIAL],
            },
        )

    @dg.asset
    def search_index(extracted_pages: dict) -> dg.MaterializeResult:
        source, docs = extracted_pages["source"], extracted_pages["docs"]
        vectors = embed_texts(list(docs.values()))
        data = json.dumps(
            {
                "version": source["version"],
                "source_sha256": source["sha256"],
                # Fingerprint the approved source before extraction normalizes whitespace.
                "page_sha256": {
                    name: digest(text.encode("utf-8"))
                    for name, text in source["docs"].items()
                },
                "docs": docs,
                "vectors": dict(zip(docs, vectors, strict=True)),
            },
            sort_keys=True,
            allow_nan=False,
        ).encode()
        with NamedTemporaryFile(dir=root, delete=False) as tmp:
            tmp.write(data)
        Path(tmp.name).replace(root / "index.json")
        return dg.MaterializeResult(
            metadata={"sha256": digest(data), "revision": source["version"]}
        )

    job = dg.define_asset_job("refresh_index", selection=dg.AssetSelection.all())

    @dg.sensor(job=job)
    def policy_changed(context: dg.SensorEvaluationContext):
        if not (root / "help.json").exists():
            return dg.SkipReason("No local help center")
        source = snapshot(root)
        live = root / "index.json"
        if (
            live.exists()
            and json.loads(live.read_bytes())["source_sha256"] == source["sha256"]
        ):
            return dg.SkipReason("Search already has this revision")
        parser = "first" if (root / "first_paragraph_only").exists() else "all"
        return dg.RunRequest(run_key=f"{source['sha256']}-{parser}")

    return dg.Definitions(
        assets=[help_center, extracted_pages, search_index],
        asset_checks=[matches_source],
        jobs=[job],
        sensors=[policy_changed],
    )


class PolicyIndexComponent(dg.Component, dg.Model, dg.Resolvable):
    """Local files only. No input or model calls during definition loading."""

    def build_defs(self, context: dg.ComponentLoadContext) -> dg.Definitions:
        return make_definitions(
            Path(os.getenv("TRIAL_STATE", ".trial-state")).resolve()
        )
