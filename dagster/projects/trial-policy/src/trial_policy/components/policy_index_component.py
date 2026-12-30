"""Dagster refreshes the search copy. The application separately decides when to use it."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import dagster as dg
from trial_policy.models import embed
from trial_policy.policy import TRIAL, digest, duration, extract, snapshot, valid


def page_hashes(source: dict) -> dict[str, str]:
    """Fingerprint source pages before extraction normalizes whitespace."""
    return {name: digest(text.encode("utf-8")) for name, text in source["docs"].items()}


def make_definitions(root: Path, embed_texts=embed, *, trial_check=None):
    def validate(source, docs):
        return valid(source, docs) and (
            trial_check is None or trial_check(source["docs"][TRIAL])
        )

    @dg.asset
    def help_center() -> dg.MaterializeResult[dict]:
        source = snapshot(root)
        return dg.MaterializeResult(
            value=source,
            metadata={"revision": source["version"], "sha256": source["sha256"]},
            data_version=dg.DataVersion(source["sha256"]),
        )

    @dg.asset
    def extracted_pages(context: dg.AssetExecutionContext, help_center: dict) -> dict:
        docs = extract(help_center, broken=(root / "first_paragraph_only").exists())
        context.add_output_metadata({"trial": docs[TRIAL]})
        return {"source": help_center, "docs": docs}

    @dg.asset_check(asset=extracted_pages, blocking=True)
    def matches_source(extracted_pages: dict) -> dg.AssetCheckResult:
        source, docs = extracted_pages["source"], extracted_pages["docs"]
        return dg.AssetCheckResult(
            passed=validate(source, docs),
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
        # An index-only run can load cached pages without running matches_source.
        if not validate(source, docs):
            raise dg.Failure("Extracted pages do not match the policy source.")
        fingerprints = page_hashes(source)
        vectors = embed_texts(list(docs.values()))
        if snapshot(root)["sha256"] != source["sha256"]:
            raise dg.Failure("The policy changed. Refresh the full index.")
        data = json.dumps(
            {
                "version": source["version"],
                "source_sha256": source["sha256"],
                "page_sha256": fingerprints,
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
            metadata={
                "sha256": digest(data),
                "revision": source["version"],
                "page_sha256": fingerprints,
            }
        )

    assets = [help_center, extracted_pages, search_index]
    job = dg.define_asset_job(
        "refresh_index", selection=dg.AssetSelection.assets(*assets)
    )

    @dg.sensor(job=job)
    def policy_changed(context: dg.SensorEvaluationContext):
        if not (root / "help.json").exists():
            context.update_cursor(None)
            return dg.SkipReason("No local help center")
        source = snapshot(root)
        parser = "first" if (root / "first_paragraph_only").exists() else "all"
        revision = f"{source['sha256']}-{parser}"
        previous = context.cursor
        context.update_cursor(revision)
        live = root / "index.json"
        index = json.loads(live.read_bytes()) if live.exists() else {}
        if (
            index.get("source_sha256") == source["sha256"]
            and index.get("page_sha256") == page_hashes(source)
            and validate(source, index.get("docs", {}))
        ):
            return dg.SkipReason("Search already has this revision")

        # Run keys are permanent. A reverted policy needs a fresh run, as does
        # a failed publish. Only suppress a duplicate while its run is active.
        tags = {"policy_revision": revision}
        if previous == revision and context.instance_ref is not None:
            recent = context.instance.get_runs(
                filters=dg.RunsFilter(job_name=job.name, tags=tags), limit=1
            )
            if recent and not recent[0].is_finished:
                return dg.SkipReason("Refresh already in progress")
        return dg.RunRequest(tags=tags)

    return dg.Definitions(
        assets=assets,
        asset_checks=[matches_source],
        jobs=[job],
        sensors=[policy_changed],
    )


class PolicyIndexComponent(dg.Component, dg.Model, dg.Resolvable):
    """Local files only. No input or model calls during definition loading."""

    folder: str

    def build_defs(self, context: dg.ComponentLoadContext) -> dg.Definitions:
        return make_definitions(Path(self.folder).resolve())
