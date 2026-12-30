"""Dagster migration and Airflow 3 readiness checker.

Estimate the work to migrate each DAG to Dagster, identify Airflow 3.4
upgrade risks and choose what to verify in a Dagster pilot.
"""

import argparse
import ast
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

import ruff_checks
from checks import (
    DAG_IMPORTS,
    RULES,
    dag_calls,
    dag_options,
    delta_schedules,
    notification_dates,
    python_hits,
    request_windows,
    template_hits,
)
from legacy_checks import imported_calls
from report_dates import ReportDates
from skill import REVISION, load_skill
from workflow_inventory import factory_calls, planning_manifest, resolve_ids

SHARED_IMPORT_RULES = {
    "invalid-sdk-import",
    "datasets",
    "datasets-fallback",
    "dagbag-import",
    "dataset-root",
    "mappedoperator-import",
    "subdag-import",
}


def files(root, skip):
    """Keep the skill and the rule engine inside the same source tree."""

    def fail(error):
        raise error

    for current, dirs, names in os.walk(root, onerror=fail):
        dirs[:] = sorted(set(dirs) - skip)
        for name in dirs + sorted(names):
            path = Path(current) / name
            if name not in dirs and path.suffix not in {".py", ".sql", ".yml", ".yaml"}:
                continue
            if path.is_symlink() or (name not in dirs and not path.is_file()):
                raise ValueError(
                    f"Scan a regular checkout without links or special files: {path.relative_to(root)}"
                )
            if name not in dirs:
                yield path


def owners(tree, dags):
    """Use the inventory's definition lines to separate DAGs in a shared file."""
    ranges = []
    by_line = defaultdict(list)
    for dag in dags:
        by_line[dag["line"]].append(dag)
    for node in ast.walk(tree):
        if (
            isinstance(
                node, ast.With | ast.FunctionDef | ast.AsyncFunctionDef | ast.Assign
            )
            and node.lineno in by_line
        ):
            decorators = getattr(node, "decorator_list", [])
            start = decorators[0].lineno if decorators else node.lineno
            ranges.extend((start, node, dag) for dag in by_line[node.lineno])
    return ranges


def finding(line, code, targets):
    if code == "gusty-factory":
        return {"line": line, "code": code}
    severity, action = RULES[code]
    return {
        "line": line,
        "code": code,
        "severity": severity,
        "action": action,
        "dags": targets,
    }


def missing_declarations(tree, recorded):
    """Detect Airflow declarations the planner skipped in an otherwise named file."""
    # Look only at declaration sites. Imports and references to DAG classes
    # alone do not establish that a workflow is missing.
    candidates = {}
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) in recorded:
            continue
        if isinstance(node, ast.Assign | ast.AnnAssign):
            calls = [node.value]
        elif isinstance(node, ast.With):
            calls = dag_calls(node)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            calls = node.decorator_list
        else:
            continue
        for call in calls:
            if isinstance(call, ast.Call):
                candidates[call] = (
                    "airflow.sdk.dag"
                    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                    else "airflow.DAG"
                )
    if candidates:
        for call, name in imported_calls(tree, candidates, equivalents=DAG_IMPORTS):
            if DAG_IMPORTS.get(name) == candidates[call]:
                yield call.lineno


def inspect_file(path, dags, parse_schedule, dates, diagnostics, recorded):
    source = path.read_text(encoding="utf-8-sig")
    if path.suffix == ".sql":
        dates.record_sql(path, source)
        return [
            finding(line, code, [])
            for line, code in sorted(set(template_hits(source)))
            if code == "removed-context"
        ]
    if path.suffix != ".py":
        return []  # The skill inventories YAML. Python checks don't apply to it.
    tree = ast.parse(source)
    # Keep the pinned planner's manifest unchanged. Only the readiness rules
    # need the schedule supplied through **options.
    dags = [dag.copy() for dag in dags]
    ranges = owners(tree, dags)
    missing = sorted(set(missing_declarations(tree, recorded)))
    # A finding outside an inventoried range can belong to the skipped DAG.
    generated = [unit for unit in recorded.values() if unit.get("dynamic_dag_id")]
    single_owner = len(dags) == 1 and not missing and not generated
    hits = [
        finding(line, code, targets)
        for line, code, targets in inspect_python(
            path, tree, dags, ranges, parse_schedule, dates, single_owner, generated
        )
    ]
    if diagnostics:
        ruff_checks.merge(diagnostics, tree, hits, ranges, dags, single_owner)
    for line in missing:
        hits.append({"line": line, "code": "unlisted-dag"})
    return hits


def inspect_python(
    path, tree, dags, ranges, parse_schedule, dates, single_owner, generated
):
    options = dag_options(tree)
    legacy = defaultdict(set)
    dag_ids = defaultdict(set)
    for _, node, dag in ranges:
        if dag["kind"] != "dag":
            continue
        for call in dag_calls(node):
            if call not in options:
                continue
            dag_ids[call].add(dag["dag_id"])
            fields, legacy_lines, unknown, _ = options[call]
            for line in legacy_lines:
                legacy[line].add(dag["dag_id"])
            if dag["schedule"]["kind"] == "unspecified":
                if fields:
                    expanded = ast.Call(
                        func=ast.Name(id="DAG", ctx=ast.Load()),
                        args=[],
                        keywords=fields,
                    )
                    dag["schedule"] = parse_schedule(expanded)
                elif unknown:
                    dag["schedule"] = {"kind": "unknown"}
                    if not legacy_lines:
                        yield dag["line"], "unknown-schedule", [dag["dag_id"]]
    # A generated decorator can have a known schedule but no reliable ID.
    # Keep its date warnings visible outside the per-workflow scores.
    generated_dates = []
    for start, node, dag in owners(tree, generated) if generated else ():
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for call in node.decorator_list:
            if call not in options:
                continue
            fields = options[call][0]
            schedule = dag["schedule"]
            if schedule["kind"] == "unspecified" and fields:
                schedule = parse_schedule(
                    ast.Call(func=call.func, args=[], keywords=fields)
                )
            generated_dates.append((start, node.end_lineno, schedule["kind"]))
    durations = list(delta_schedules(tree, options, dag_ids))
    window_lines = dates.record(path, tree, ranges, durations)
    for line in request_windows(tree, parse_schedule):
        # A configuration can be consumed by a factory elsewhere. Do not
        # attach the warning to an unrelated DAG that shares this file.
        yield line, "request-window", []
    for line, ids in legacy.items():
        yield line, "schedule-interval", sorted(ids)
    yield from durations
    for dag in dags:
        if (dag.get("default_args") or {}).get("sla") is not None:
            yield dag["line"], "sla", [dag["dag_id"]]
        if dag["kind"] == "dag" and dag["schedule"]["kind"] == "unspecified":
            yield dag["line"], "missing-schedule", [dag["dag_id"]]
    # A shared helper can belong to a generated DAG, even if the inventory
    # found only one static neighbor in this file.
    unresolved_loop = any(
        restart and call not in dag_ids for call, (_, _, _, restart) in options.items()
    )
    notices = Counter(notification_dates(tree))
    for (line, code), occurrences in sorted(Counter(python_hits(tree)).items()):
        targets = [d for start, node, d in ranges if start <= line <= node.end_lineno]
        if not targets and code == "date-key" and unresolved_loop:
            continue
        if not targets and (single_owner or code in SHARED_IMPORT_RULES):
            targets = dags
        if code == "date-key":
            if window_lines[line] == occurrences:
                continue  # The SQL window warning already covers these bounds.
            for kind in ("cron", "manual"):
                # A date printed in an alert does not select business data.
                # A manual trigger can still fail to render a missing key.
                if kind == "cron" and window_lines[line] + notices[line] == occurrences:
                    continue
                matched = sorted(
                    d["dag_id"] for d in targets if d["schedule"]["kind"] == kind
                )
                if matched or any(
                    start <= line <= end and schedule == kind
                    for start, end, schedule in generated_dates
                ):
                    yield line, f"{kind}-date", matched
            continue
        yield line, code, sorted(d["dag_id"] for d in targets)


def scan(root, inventory, planner, *, ruff=False, fix=False):
    sources = list(files(root, inventory.SKIP_DIRS))
    diagnostics, summary = {}, None
    if ruff or fix:
        diagnostics, summary = ruff_checks.run(root, sources, fix)
    manifest = resolve_ids(root, sources, inventory.build_manifest(root, set()))
    calls = factory_calls(root, sources, manifest)
    issues = set()
    definitions = defaultdict(list)
    recorded = defaultdict(dict)
    for unit in manifest["units"]:
        if unit["kind"] == "unparsed":
            issues.add(f"{unit['file']}: could not parse file")
        if unit["kind"] in planner.DAG_KINDS:
            recorded[unit["file"]][unit["line"]] = unit
            if (
                unit.get("factory")
                or unit.get("dynamic_dag_id")
                or unit["dag_id"].startswith("dag@")
            ):
                issues.add(
                    f"{unit['file']}:{unit['line']}: verify generated DAGs separately"
                )
            else:
                definitions[unit["file"]].append(unit)
    ids = Counter(d["dag_id"] for group in definitions.values() for d in group)
    duplicates = {key for key, n in ids.items() if n > 1}
    for key in duplicates:
        issues.add(f"Duplicate DAG ID {key!r}. Scan each definition separately.")
    if not ids:
        issues.add(
            "No static DAGs found. Check the directory and any dynamic DAG factories."
        )

    dates = ReportDates(root, sources)
    findings = []
    codes = defaultdict(dict)

    def add(rel, hit):
        if hit["code"] == "unlisted-dag":
            issues.add(
                f"{rel}:{hit['line']}: DAG declaration missing from inventory. "
                "Compare with the DAGs loaded by Airflow."
            )
            return
        if hit["code"] == "gusty-factory":
            issues.add(f"{rel}:{hit['line']}: verify Gusty-generated DAGs separately")
            return
        if summary:
            hit.setdefault("source", "checker")
            hit.setdefault("ruff", [])
        findings.append({"file": rel, **hit})
        for key in hit["dags"]:
            weight = 2 if hit["severity"] == "blocker" else 1
            codes[key][hit["code"]] = max(weight, codes[key].get(hit["code"], 0))

    for path in sources:
        rel = str(path.relative_to(root))
        try:
            hits = inspect_file(
                path,
                definitions.get(rel, []),
                inventory.parse_schedule,
                dates,
                diagnostics.get(path),
                recorded[rel],
            )
        except (SyntaxError, UnicodeError):
            issues.add(f"{rel}: could not parse file")
            continue
        for hit in hits:
            add(rel, hit)
    for rel, line, targets in dates.findings():
        add(rel, finding(line, "report-day", targets))
    for rel, line, targets in dates.window_findings():
        add(rel, finding(line, "empty-window", targets))

    rows = []
    static = planning_manifest(manifest, definitions, inventory.suggest)
    for estimate in planner.build(static, None, None)["dags"]:
        key = estimate["dag_id"]
        if key in duplicates or key not in ids:
            continue
        points = sum(codes[key].values())
        rows.append(
            {
                "dag_id": key,
                "file": estimate["file"],
                "upgrade_points": points if estimate["file"].endswith(".py") else None,
                "dagster": {
                    k: estimate[k]
                    for k in ("size", "effort_days", "path", "route", "tasks")
                },
            }
        )
    return {
        **({"ruff": summary} if summary else {}),
        **({"factory_calls": calls} if calls else {}),
        "target": "Airflow 3.4",
        "skill_revision": REVISION,
        "heuristic": True,
        "dags": sorted(
            rows, key=lambda row: (-(row["upgrade_points"] or 0), row["dag_id"])
        ),
        "findings": sorted(
            findings, key=lambda item: (item["file"], item["line"], item["code"])
        ),
        "incomplete": sorted(issues),
    }


def finding_counts(hits):
    counts = Counter(hit["severity"] for hit in hits)
    return ", ".join(
        f"{counts[key]} {key}" + ("" if counts[key] == 1 else "s")
        for key in ("blocker", "review")
    )


def dagster_steps(report):
    """Suggest a verification step without treating upgrade points as migration days."""
    rows = report["dags"]
    codes = {hit["code"] for hit in report["findings"]}
    paths = {row["dagster"]["path"] for row in rows}
    yield "Plan a Dagster migration"
    if report["incomplete"] or report.get("factory_calls") or not rows:
        yield "  Reconcile this list with the DAGs loaded by Airflow before choosing a pilot."
    elif any(not hit["dags"] for hit in report["findings"]):
        yield "  Identify which DAGs use the unassigned code before choosing a pilot."
    else:
        yield "  Confirm the listed DAGs in Airflow. Keep generated Dagster files outside the scan."
        if "native rewrite" in paths:
            yield "  Pilot one DAG marked for native migration. Compare its Dagster output with a known Airflow run."
        if "observe/bridge with airlift" in paths:
            yield "  Check Airlift compatibility to observe bridge candidates while they run on Airflow 2."
        if "defer" in paths:
            yield "  Leave deferred DAGs in Airflow until you review their design."

    if codes & {"empty-window", "request-window"}:
        yield "  Replay a known nonempty batch. Use a blocking Dagster asset check to catch a row count mismatch."
    if "restart-window" in codes:
        yield "  Simulate downtime. Compare the first Dagster batch after restart with both bounds of the Airflow interval."
    if codes & {"cron-date", "report-day", "delta-schedule"}:
        yield "  Model the batch as a Dagster asset partition. Check its date and interval against Airflow."
    yield (
        "  Airflow-to-Dagster migration skill: https://github.com/dagster-io/skills/tree/"
        f"{report['skill_revision']}/plugins/dagster/skills/migrating-airflow-to-dagster"
    )


def render(report):
    issues = report["incomplete"]
    hits = report["findings"]
    unassigned = [h for h in hits if not h["dags"]]
    coverage = "Partial inventory" if issues else "No inventory warnings"
    paths = Counter(row["dagster"]["path"] for row in report["dags"])
    lines = [
        "Dagster migration and Airflow 3 readiness checker",
        f"{report['target']} static scan | {coverage} | {len(report['dags'])} DAG rows",
        (
            f"Suggested Dagster routes | {paths['native rewrite']} native | "
            f"{paths['observe/bridge with airlift']} observe or bridge | {paths['defer']} deferred"
        ),
        f"All findings: {finding_counts(hits)}",
        f"Outside DAG scores: {finding_counts(unassigned)}",
    ]
    if info := report.get("ruff"):
        changed = info["files_changed"]
        lines.append(
            f"Ruff {info['version']} | {info['files_checked']} Python files checked | {len(changed)} changed"
        )
        lines.extend(f"Ruff edited: {name}" for name in changed)
    if calls := report.get("factory_calls"):
        known = [site for site in calls if site["dag_id"]]
        lines.append(
            f"Unscored factory calls: {len(calls)} ({len(known)} with a static ID). "
            "Verify generated DAGs with Airflow."
        )
        for site in (known or calls)[:5]:
            lines.append(
                f"  {site['file']}:{site['line']} | {site['dag_id'] or 'runtime ID'} "
                f"| {site['factory_file']}:{site['factory_line']}"
            )
        if len(calls) > min(5, len(known or calls)):
            lines.append("See --json for all factory call sites.")
    for issue in issues[:3]:
        lines.append(f"INCOMPLETE: {issue}")
    if len(issues) > 3:
        lines.append(f"{len(issues) - 3} more inventory warnings below.")
    for title, group in (
        ("No DAG ID attached", unassigned),
        ("Findings linked to DAGs", [h for h in hits if h["dags"]]),
    ):
        if group:
            lines.append(title)
            for hit in sorted(group, key=lambda h: h["severity"]):
                label = hit["code"]
                if hit.get("ruff"):
                    credit = "Ruff " + ", ".join(hit["ruff"])
                    label = credit if hit["source"] == "ruff" else f"{label} + {credit}"
                lines.append(
                    f"{hit['file']}:{hit['line']} [{hit['severity']}/{label}] {hit['action']}"
                )
    lines.append("DAG | Airflow 3 risk points | Dagster migration estimate and route")
    for row in report["dags"]:
        points = row["upgrade_points"]
        score = (
            "unscored"
            if points is None
            else f"{points} pt" + ("" if points == 1 else "s")
        )
        plan = row["dagster"]
        route = {"convert": "native conversion", "rewrite": "native rewrite"}.get(
            plan["route"], plan["path"]
        )
        lines.append(
            f"  {row['dag_id']} | {score} | {plan['size']} ~{plan['effort_days']:g} days, {route}"
        )
    for issue in issues[3:]:
        lines.append(f"INCOMPLETE: {issue}")
    lines.append(
        "Points prioritize upgrade risks (blocker 2, review 1). Days estimate Dagster migration effort. Verify with real runs."
    )
    lines.append("")
    lines.extend(dagster_steps(report))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Airflow project or DAG directory")
    parser.add_argument(
        "--skills-repo",
        type=Path,
        help="Local dagster-io/skills clone for an offline scan",
    )
    parser.add_argument(
        "--json", action="store_true", help="Write machine-readable output"
    )
    parser.add_argument(
        "--fail-on-blocker", action="store_true", help="Exit 1 for blocking findings"
    )
    parser.add_argument(
        "--ruff",
        action="store_true",
        help="Include Ruff AIR3 checks and obsolete unused Airflow imports (F401)",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="Apply safe Ruff fixes for Airflow 3 in place, then rescan (implies --ruff)",
    )
    args = parser.parse_args(argv)
    try:
        if not args.project.is_dir():
            raise ValueError("Pass a directory containing DAGs.")
        report = scan(
            args.project.resolve(),
            *load_skill(args.skills_repo),
            ruff=args.ruff,
            fix=args.fix,
        )
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2) if args.json else render(report))
    if report["incomplete"]:
        return 2
    if args.fail_on_blocker and any(
        h["severity"] == "blocker" for h in report["findings"]
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
