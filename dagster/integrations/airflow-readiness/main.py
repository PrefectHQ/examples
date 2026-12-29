"""Check a local Airflow project and estimate the work to migrate to Dagster."""

import argparse
import ast
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

from checks import RULES, option_dicts, python_hits, template_hits, unpacked_options
from report_dates import ReportDates
from skill import REVISION, load_skill

SHARED_IMPORT_RULES = {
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
    by_line = {dag["line"]: dag for dag in dags}
    for node in ast.walk(tree):
        if (
            isinstance(
                node, ast.With | ast.FunctionDef | ast.AsyncFunctionDef | ast.Assign
            )
            and node.lineno in by_line
        ):
            decorators = getattr(node, "decorator_list", [])
            start = decorators[0].lineno if decorators else node.lineno
            ranges.append((start, node, by_line[node.lineno]))
    return ranges


def inspect_file(path, dags, parse_schedule, dates):
    source = path.read_text(encoding="utf-8-sig")
    if path.suffix == ".sql":
        for line, code in sorted(set(template_hits(source))):
            if code == "removed-context":
                yield line, code, []
        return
    if path.suffix != ".py":
        return  # The skill inventories YAML. Python checks don't apply to it.
    tree = ast.parse(source)
    # Keep the pinned planner's manifest unchanged. Only the readiness rules
    # need the schedule supplied through **options.
    dags = [dag.copy() for dag in dags]
    ranges = owners(tree, dags)
    mappings = option_dicts(tree) if ranges else {}
    legacy = defaultdict(set)
    for _, node, dag in ranges:
        if dag["kind"] != "dag":
            continue
        fields, legacy_lines, unknown = unpacked_options(node, mappings)
        for line in legacy_lines:
            legacy[line].add(dag["dag_id"])
        if dag["schedule"]["kind"] == "unspecified":
            if fields:
                expanded = ast.Call(
                    func=ast.Name(id="DAG", ctx=ast.Load()), args=[], keywords=fields
                )
                dag["schedule"] = parse_schedule(expanded)
            elif unknown:
                dag["schedule"] = {"kind": "unknown"}
                if not legacy_lines:
                    yield dag["line"], "unknown-schedule", [dag["dag_id"]]
    dates.record(path, tree, ranges)
    for line, ids in legacy.items():
        yield line, "schedule-interval", sorted(ids)
    for dag in dags:
        if (dag.get("default_args") or {}).get("sla") is not None:
            yield dag["line"], "sla", [dag["dag_id"]]
        if dag["kind"] == "dag" and dag["schedule"]["kind"] == "unspecified":
            yield dag["line"], "missing-schedule", [dag["dag_id"]]
    for line, code in sorted(set(python_hits(tree))):
        targets = [d for start, node, d in ranges if start <= line <= node.end_lineno]
        if not targets and (len(dags) == 1 or code in SHARED_IMPORT_RULES):
            targets = dags
        if code == "date-key":
            for kind in ("cron", "manual"):
                matched = sorted(
                    d["dag_id"] for d in targets if d["schedule"]["kind"] == kind
                )
                if matched:
                    yield line, f"{kind}-date", matched
            continue
        yield line, code, sorted(d["dag_id"] for d in targets)


def scan(root, inventory, planner):
    sources = list(files(root, inventory.SKIP_DIRS))
    manifest = inventory.build_manifest(root, set())
    issues = set()
    definitions = defaultdict(list)
    for unit in manifest["units"]:
        if unit["kind"] == "unparsed":
            issues.add(f"{unit['file']}: could not parse file")
        if unit["kind"] in planner.DAG_KINDS:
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
    codes = defaultdict(set)

    def add(rel, line, code, targets):
        severity, action = RULES[code]
        findings.append(
            {
                "file": rel,
                "line": line,
                "code": code,
                "severity": severity,
                "action": action,
                "dags": targets,
            }
        )
        for key in targets:
            codes[key].add(code)

    for path in sources:
        rel = str(path.relative_to(root))
        try:
            hits = list(
                inspect_file(
                    path, definitions.get(rel, []), inventory.parse_schedule, dates
                )
            )
        except (SyntaxError, UnicodeError):
            issues.add(f"{rel}: could not parse file")
            continue
        for line, code, targets in hits:
            if code == "gusty-factory":
                issues.add(f"{rel}:{line}: verify Gusty-generated DAGs separately")
                continue
            add(rel, line, code, targets)
    for rel, line, targets in dates.findings():
        add(rel, line, "report-day", targets)

    rows = []
    for estimate in planner.build(manifest, None, None)["dags"]:
        key = estimate["dag_id"]
        if key in duplicates or key not in ids:
            continue
        points = sum(2 if RULES[code][0] == "blocker" else 1 for code in codes[key])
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


def render(report):
    issues = report["incomplete"]
    hits = report["findings"]
    unassigned = [h for h in hits if not h["dags"]]
    coverage = "Partial inventory" if issues else "No inventory warnings"
    lines = [
        f"Airflow 3.4 static scan | {coverage} | {len(report['dags'])} DAG rows",
        f"All findings: {finding_counts(hits)}",
        f"Outside DAG scores: {finding_counts(unassigned)}",
    ]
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
                lines.append(
                    f"{hit['file']}:{hit['line']} [{hit['severity']}/{hit['code']}] {hit['action']}"
                )
    lines.append("Upgrade points | estimated Dagster migration")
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
        "Count each rule once per DAG (blocker 2, review 1). Estimates are heuristic. Verify with real runs."
    )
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
    args = parser.parse_args(argv)
    try:
        if not args.project.is_dir():
            raise ValueError("Pass a directory containing DAGs.")
        report = scan(args.project.resolve(), *load_skill(args.skills_repo))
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
