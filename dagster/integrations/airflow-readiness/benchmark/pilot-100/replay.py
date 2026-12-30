"""Replay the pinned 100-project comparison offline on disposable copies.

Python 3.12 + Ruff 0.17.6. See README.md for the required local inputs.
No project modules are executed. --details stores unsanitized JSON locally.
"""

import argparse
import ast
import csv
import gzip
import json
import subprocess
import sys
import tempfile
import warnings
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREVIOUS = "b9fc252e482af96d85d9131d253d2938686ae2f6"
UPDATED = "d2d545be6ba50ceea146d671e9ac6ef6e4117460"
RULES = ["check", "--isolated", "--preview", "--select", "AIR3", "--no-cache"]
TYPES = {".py", ".pyi", ".sql", ".yaml", ".yml", ".ipynb"}


def require(test, msg):
    if not test:
        raise ValueError(msg)


def digest(mapping):
    return sha256(
        json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def hashes(root):
    return {
        str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def scopes(row):
    return row["scopes"].split("|")


def stage(row, source, root):
    for name in scopes(row):
        path = source / name
        require(
            not name.startswith("-")
            and not Path(name).is_absolute()
            and ".." not in Path(name).parts
            and path.resolve().is_relative_to(source.resolve())
            and not path.is_symlink(),
            name,
        )
        for f in path.rglob("*") if path.is_dir() else (path,):
            require(not f.is_symlink(), f"Unexpected link {f}")
            if f.suffix in TYPES and f.is_file():
                dst = root / f.relative_to(source)
                dst.parent.mkdir(exist_ok=True, parents=True)
                dst.write_bytes(f.read_bytes())


def extract(repo, revision, dest):
    def git(*args):
        return subprocess.check_output(["git", "--no-lazy-fetch", *args], cwd=repo)

    dest.mkdir()
    prefix = "dagster/integrations/airflow-readiness"
    for name in (
        git("ls-tree", "--name-only", f"{revision}:{prefix}").decode().splitlines()
    ):
        if name.endswith(".py") and not name.startswith("test_"):
            (dest / name).write_bytes(git("show", f"{revision}:{prefix}/{name}"))
    return dest / "main.py"


def run(root, *args):
    result = subprocess.run(
        args,
        cwd=root,
        check=False,
        capture_output=True,
        timeout=240,
        stdin=subprocess.DEVNULL,
    )
    require(
        result.returncode in (0, 1, 2),
        f"Exit {result.returncode} {result.stderr[:300]}",
    )
    return result


class ConvergenceError(ValueError):
    """Expected protective stop when automated edits do not converge."""


def checker(root, main, skills, *flags):
    p = run(
        root,
        sys.executable,
        "-E",
        "-B",
        "-s",
        main,
        ".",
        "--json",
        "--fail-on-blocker",
        "--skills-repo",
        skills,
        *flags,
    )
    if not p.stdout:
        if (
            "--fix" in flags
            and p.returncode == 2
            and b"failed to converge" in p.stderr.lower()
        ):
            raise ConvergenceError
        raise ValueError(f"Missing checker JSON {p.stderr[:180]}")
    report = json.loads(p.stdout)
    expected = (
        2
        if report["incomplete"]
        else int(any(r["severity"] == "blocker" for r in report["findings"]))
    )
    require(p.returncode == expected, "Wrong checker exit")
    if flags:
        require(report["ruff"]["version"] == "0.17.6", "Unexpected Ruff version")
    return report


def inventory(report):
    return {(r["file"], r["dag_id"]) for r in report["dags"]}


def summarize(report):
    findings = report["findings"]
    return {
        "rows": len(report["dags"]),
        "notices": len(report["incomplete"]),
        "factories": len(report.get("factory_calls", [])),
        "blockers": sum(f["severity"] == "blocker" for f in findings),
        "reviews": sum(f["severity"] == "review" for f in findings),
        "f401": sum("F401" in f.get("ruff", []) for f in findings),
        "ruff": sum(bool(f.get("ruff")) for f in findings),
        "shared": sum(f.get("source") == "both" for f in findings),
    }


def inspect_symbol(root, row):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse((root / row["file"]).read_bytes())
    symbol = row["symbol"]
    if symbol == "schedule_interval":
        return any(
            isinstance(node, ast.Constant) and node.value == symbol
            for node in ast.walk(tree)
        ) and any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "dag"
            and any(
                kw.arg is None
                and isinstance(kw.value, ast.Name)
                and kw.value.id == "dag_config"
                for kw in node.keywords
            )
            for node in ast.walk(tree)
        )
    return any(
        isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("airflow")
        and any(a.name == symbol for a in node.names)
        for node in tree.body
    )


def target(root, row, report, after):
    schedule = row["symbol"] == "schedule_interval"
    require(
        inspect_symbol(root, row) == (schedule or not after),
        f"Unexpected symbol in {row}",
    )
    if not after or schedule:
        hits = [
            f
            for f in report["findings"]
            if f["file"] == row["file"] and (after or f["line"] == int(row["line"]))
        ]
        require(
            any(
                (f["code"] == "schedule-interval")
                if schedule
                else ("F401" in f.get("ruff", []))
                for f in hits
            ),
            f"Missing target {row}",
        )


def confirm_fixes(root, main, skills):
    inputs = hashes(root)
    fixed = checker(root, main, skills, "--fix")
    edited = hashes(root)
    changed = {k for k in inputs if inputs[k] != edited.get(k)}
    require(
        inputs.keys() == edited.keys()
        and changed == set(fixed["ruff"]["files_changed"]),
        "Unexpected edits",
    )

    def comparable(rep):
        return {k: v for k, v in rep.items() if k != "ruff"}

    require(
        comparable(checker(root, main, skills, "--ruff")) == comparable(fixed),
        "Stale --fix report",
    )
    repeated = checker(root, main, skills, "--fix")
    require(
        hashes(root) == edited
        and not repeated["ruff"]["files_changed"]
        and comparable(repeated) == comparable(fixed),
        "Non-idempotent --fix",
    )
    return fixed


def test_cases(root, main, skills, targets):
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        selected = Path(tmp)
        for row in targets:
            path = Path(row["file"])
            require(not path.is_absolute() and ".." not in path.parts, str(path))
            dest = selected / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((root / path).read_bytes())
        snapshot = hashes(selected)
        combined = checker(selected, main, skills, "--ruff")
        require(hashes(selected) == snapshot, "Read-only targeted scan edited files")
        for row in targets:
            target(selected, row, combined, False)
        fixed = confirm_fixes(selected, main, skills)
        for row in targets:
            target(selected, row, fixed, True)


def summary(row, raw, files, limit, targets):
    metrics = {
        "n": row["n"],
        "project": row["project"],
        "inputs": files,
        "python_checked": raw["after_updated_combined"]["ruff"]["files_checked"],
        "convergence_limit": limit,
    }
    for phase in ("before", "after"):
        metrics[phase + "_air3"] = len(raw[phase + "_air3"])
        for rev in ["previous", "updated"]:
            for mode in ["standalone", "combined"]:
                key = f"{phase}_{rev}_{mode}"
                metrics.update(
                    {key + "_" + k: v for k, v in summarize(raw[key]).items()}
                )
        prev = inventory(raw[phase + "_previous_standalone"])
        now = inventory(raw[phase + "_updated_standalone"])
        metrics[phase + "_added"] = len(now - prev)
        metrics[phase + "_removed"] = len(prev - now)
    metrics["import_cases"] = sum(t["symbol"] != "schedule_interval" for t in targets)
    metrics["schedule_cases"] = len(targets) - metrics["import_cases"]
    fixed = raw["fixed"]
    metrics["fix_status"] = "completed" if fixed else "refused"
    metrics["files_edited"] = len(fixed["ruff"]["files_changed"]) if fixed else 0
    metrics.update(
        {
            "fixed_" + k: v if fixed else ""
            for k, v in summarize(fixed or raw["after_updated_combined"]).items()
        }
    )
    return metrics


def replay(row, source, root, skills, ruff, checkers, targets, details):
    n = row["n"]
    stage(row, source, root)
    raw = {}

    def scan(main, *flags):
        return checker(root, main, skills, *flags)

    for phase in ("before", "after"):
        if phase == "after":
            fix = run(root, ruff, *RULES, "--fix", "--unsafe-fixes", *scopes(row))
            require(fix.returncode in (0, 1), f"Ruff preprocessing {n} failed")
            limit = int(
                b"failed to converge" in fix.stderr.lower() + fix.stdout.lower()
            )
        inputs = hashes(root)
        require(digest(inputs) == row[phase + "_sha256"], f"{n} {phase} files differ")
        lint = run(root, ruff, *RULES, "--output-format", "json", *scopes(row))
        diagnostics = json.loads(lint.stdout)
        require(lint.returncode == int(bool(diagnostics)), f"Ruff status {n}")
        raw[phase + "_air3"] = [
            [
                str(Path(d["filename"]).relative_to(root)),
                d["location"]["row"],
                d["location"]["column"],
                d["code"],
                d["message"],
            ]
            for d in diagnostics
        ]
        for label, main in checkers.items():
            old = scan(main)
            require(hashes(root) == inputs, f"Standalone scan wrote files {n}")
            combined = scan(main, "--ruff")
            require(hashes(root) == inputs, f"Read-only scan wrote files {n}")
            require(
                inventory(old) == inventory(combined)
                and old["incomplete"] == combined["incomplete"]
                and old.get("factory_calls") == combined.get("factory_calls"),
                f"Inconsistent inventories {n}",
            )
            for method, report in [("standalone", old), ("combined", combined)]:
                prefix = f"{phase}_{label}_{method}"
                raw[prefix] = report
    main = checkers["updated"]
    for t in targets:
        target(root, t, combined, False)
    if targets:
        test_cases(root, main, skills, targets)
    try:
        fixed = confirm_fixes(root, main, skills)
    except ConvergenceError:
        require(hashes(root) == inputs, f"Partial edits on failed run {n}")
        fixed = None
    raw["fixed"] = fixed
    if fixed:
        for t in targets:
            target(root, t, fixed, True)
    metrics = summary(row, raw, len(inputs), limit, targets)
    if details:
        with gzip.open(details / f"{n}.json.gz", "wt") as f:
            json.dump(raw, f)
    return metrics


def read(name):
    with (HERE / name).open() as f:
        return list(csv.DictReader(f))


def main(*, locate=None):
    import ruff

    ap = argparse.ArgumentParser(description=__doc__)
    if locate is None:
        ap.add_argument("--sources", type=Path, required=True)
    ap.add_argument("--skills", type=Path, required=True)
    ap.add_argument("--examples", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--details", action="store_true")
    args = ap.parse_args()
    require(sys.version_info[:2] == (3, 12), "Run with Python 3.12")
    ruff_bin = ruff.find_ruff_bin()
    require(
        subprocess.check_output([ruff_bin, "--version"]).strip() == b"ruff 0.17.6",
        "Use Ruff 0.17.6",
    )
    skills = args.skills.resolve()
    require(skills.is_dir(), "Missing skills clone")
    args.output.mkdir(exist_ok=True, parents=True)
    details = (args.output / "private") if args.details else None
    if details:
        details.mkdir(exist_ok=True)
    records = read("sources.csv")
    require(
        len(records) == len({p["project"] for p in records}) == 100, "Wrong manifest"
    )
    targets = defaultdict(list)
    for t in read("targets.csv"):
        targets[t["n"]].append(t)
    require(
        len(targets) == 11 and sum(map(len, targets.values())) == 108, "Wrong targets"
    )
    require(
        len({(t["n"], t["file"]) for cases in targets.values() for t in cases}) == 108,
        "Duplicate targets",
    )
    with tempfile.TemporaryDirectory(dir=args.output) as scratch:
        checkers = {
            label: extract(args.examples, ref, Path(scratch) / label)
            for label, ref in [("previous", PREVIOUS), ("updated", UPDATED)]
        }

        def process(row):
            src = (
                locate(row)
                if locate
                else args.sources / row["project"].replace("/", "_")
            )
            with tempfile.TemporaryDirectory(dir=scratch) as stage_dir:
                return replay(
                    row,
                    src,
                    Path(stage_dir).resolve(),
                    skills,
                    ruff_bin,
                    checkers,
                    targets.get(row["n"], []),
                    details,
                )

        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(process, p): p for p in records}
            for finished in as_completed(futures):
                try:
                    result = finished.result()
                    results.append(result)
                    print(f"{len(results)} complete, project {result['n']}", flush=True)
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    print(f"FAILED {futures[finished]['n']}: {error}", flush=True)
        require(len(results) == 100, "Incomplete run")
        with (args.output / "metrics.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(results[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(sorted(results, key=lambda r: int(r["n"])))


if __name__ == "__main__":
    main()
