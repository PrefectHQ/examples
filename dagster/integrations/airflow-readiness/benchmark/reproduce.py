"""Compare two checker revisions on identical files, before and after Ruff AIR3."""

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = "2656c9c82f5fc677448e750ed963ff2716d46134"
SKILL = "d42e0aedd1e6fea0b008436a2cbcf097296e52db"
RUFF = "0.17.6"
FLAGS = ["check", "--isolated", "--preview", "--select", "AIR3", "--no-cache"]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=root, timeout=300
    )


def checkout(path, url, sha, fetch):
    if not path.exists() and fetch:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            staged = Path(tmp) / "snapshot"
            staged.mkdir()
            git(staged, "init", "--quiet")
            git(staged, "fetch", "--quiet", "--no-tags", "--depth=1", url, sha)
            git(staged, "checkout", "--quiet", "--detach", sha)
            staged.rename(path)
    require(
        path.is_dir(), f"Missing {path}. Pass --fetch or supply the pinned checkout."
    )
    require(
        git(path, "rev-parse", "HEAD").decode().strip() == sha,
        f"Wrong revision in {path}",
    )
    require(
        not git(path, "status", "--porcelain", "--untracked-files=all", "--ignored"),
        f"Use a clean checkout without generated files in {path}",
    )


def inside(root, name):
    path = root / name
    require(
        not Path(name).is_absolute()
        and ".." not in Path(name).parts
        and path.resolve().is_relative_to(root.resolve()),
        f"Invalid path {name}",
    )
    return path


def stage(p, args, dest):
    repo = inside(args.sources, p["key"])
    checkout(repo, p["url"], p["sha"], args.fetch)
    for name, sub in p.get("submodules", {}).items():
        if not any(Path(part).is_relative_to(name) for part in p["paths"]):
            continue
        target = inside(repo, name)
        if args.fetch and target.is_dir() and not any(target.iterdir()):
            # Git leaves an empty directory for uninitialized submodules.
            git(
                repo,
                "-c",
                "protocol.file.allow=never",
                "submodule",
                "update",
                "--init",
                "--depth=1",
                "--",
                name,
            )
        checkout(target, sub["url"], sub["commit"], False)
    for name in p["paths"]:
        scope = inside(repo, name)
        require(not scope.is_symlink() and scope.is_dir(), f"Invalid scope {scope}")
        shutil.copytree(
            scope,
            inside(dest, name),
            symlinks=True,
            ignore=shutil.ignore_patterns(".git"),
        )
    require(not any(p.is_symlink() for p in dest.rglob("*")), f"Symlink in {repo}")


def hashes(root):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.suffix in {".py", ".pyi", ".ipynb", ".yaml", ".yml", ".sql"}
        and p.is_file()
    }


def command(log, root, name, argv):
    result = subprocess.run(
        argv,
        check=False,
        cwd=root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=300,
    )
    (log / (name + ".stdout")).write_bytes(result.stdout)
    (log / (name + ".stderr")).write_bytes(result.stderr)
    (log / (name + ".meta.json")).write_text(
        json.dumps(
            {
                "argv": [str(a) for a in argv],
                "cwd": str(root),
                "exit": result.returncode,
            },
            indent=2,
        )
    )
    return result


def scan(p, root, log, phase, args, baseline):
    lint = command(
        log,
        root,
        phase + "-ruff",
        [args.ruff, *FLAGS, "--output-format", "json", *p["paths"]],
    )
    diagnostics = json.loads(lint.stdout)
    require(
        isinstance(diagnostics, list) and lint.returncode == int(bool(diagnostics)),
        f"Bad Ruff result in {log}",
    )
    row = {
        "group": p["group"],
        "project": p["repo"],
        "phase": phase,
        "ruff": len(diagnostics),
    }
    for tag, project in [("base", baseline), ("new", HERE.parent)]:
        result = command(
            log,
            root,
            phase + "-" + tag,
            [
                sys.executable,
                "-E",
                "-B",
                "-s",
                project / "main.py",
                ".",
                "--skills-repo",
                args.skills,
                "--json",
                "--fail-on-blocker",
            ],
        )
        report = json.loads(result.stdout)
        hits = report["findings"]
        blockers = [h for h in hits if h["severity"] == "blocker"]
        expected = 2 if report["incomplete"] else int(bool(blockers))
        require(
            result.returncode == expected and report["skill_revision"] == SKILL,
            f"Bad {tag} report in {log}",
        )
        values = {
            "dags": len(report["dags"]),
            "blockers": len(blockers),
            "reviews": len(hits) - len(blockers),
            "unassigned_blockers": sum(not h["dags"] for h in blockers),
            "notices": len(report["incomplete"]),
            "exit": expected,
        }
        row.update({f"{tag}_{k}": v for k, v in values.items()})
    return row


def project(p, args, baseline):
    log = args.output / p["key"]
    log.mkdir()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        stage(p, args, root)
        initial = hashes(root)
        first = scan(p, root, log, "before", args, baseline)
        require(hashes(root) == initial, "Original inputs changed")
        fix = command(
            log,
            root,
            "autofix",
            [args.ruff, *FLAGS, "--fix", "--unsafe-fixes", *p["paths"]],
        )
        require(fix.returncode in (0, 1), f"Ruff failed in {log}")
        edited = hashes(root)
        second = scan(p, root, log, "after", args, baseline)
        require(
            hashes(root) == edited and initial.keys() == edited.keys(),
            "Edited inputs changed",
        )
        (log / "inputs.json").write_text(
            json.dumps({"before": initial, "after": edited}, indent=2)
        )
        for row in (first, second):
            row["autofix_limit"] = int(
                b"failed to converge" in (fix.stdout + fix.stderr).lower()
            )
            print(
                f"{p['repo']}  {row['phase']}  |  Ruff {row['ruff']}  |  blockers {row['base_blockers']} -> {row['new_blockers']}  |  reviews {row['base_reviews']} -> {row['new_reviews']}  |  inventory warnings {row['new_notices']}",
                flush=True,
            )
        return first, second


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--skills", type=Path, required=True)
    parser.add_argument("--ruff", default="ruff")
    parser.add_argument("--only", help="One repository in owner/name form")
    parser.add_argument(
        "--group", choices=["original", "migration", "holdout", "independent"]
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Download missing public snapshots into --sources",
    )
    args = parser.parse_args()
    args.skills = args.skills.resolve()
    args.ruff = shutil.which(args.ruff)
    if args.ruff:
        args.ruff = str(Path(args.ruff).absolute())
    require(
        args.ruff
        and subprocess.check_output([args.ruff, "--version"], text=True).strip()
        == "ruff " + RUFF,
        f"Use Ruff {RUFF}",
    )
    records = json.loads((HERE / "projects.json").read_text())
    chosen = [
        p
        for p in records
        if (not args.only or args.only == p["repo"])
        and (not args.group or args.group == p["group"])
    ]
    require(chosen, "No matching projects")
    os.umask(0o077)
    args.output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        baseline = Path(tmp)
        for name in ("main.py", "checks.py", "skill.py"):
            (baseline / name).write_bytes(
                git(
                    HERE,
                    "show",
                    f"{BASE}:dagster/integrations/airflow-readiness/{name}",
                )
            )
        rows = []
        for p in chosen:
            rows.extend(project(p, args, baseline))
        with (args.output / "results.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
