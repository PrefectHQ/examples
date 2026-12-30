"""Run the locked Ruff on the inventory's Python files without importing project code."""

import ast
import json
import subprocess
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

# F401 also covers valid imports, side effects and re-exports. Only these
# removed Airflow symbols are relevant to the upgrade.
OBSOLETE = {
    "airflow.Dataset": ("dataset-root", "dataset-root-review"),
    "airflow.datasets.Dataset": ("datasets", "datasets-fallback"),
    "airflow.operators.subdag.SubDagOperator": ("subdag-import", "subdag-review"),
    "airflow.operators.subdag_operator.SubDagOperator": (
        "subdag-import",
        "subdag-review",
    ),
    "airflow.operators.dummy.DummyOperator": (),
    "airflow.operators.dummy_operator.DummyOperator": (),
    "airflow.utils.dates.days_ago": (),
}

# Same line is insufficient: one DAG call can have several removed arguments.
OVERLAP = {
    ("AIR301", "schedule_interval"): ("schedule-interval",),
    ("AIR301", "provide_context"): ("provide-context", "provide-context-review"),
    ("AIR311", "sla"): ("sla",),
    ("AIR311", "sla_miss_callback"): ("sla",),
}


def symbol(item):
    # Ruff 0.17.6 names the affected argument/import first in backticks.
    return item["message"].partition("`")[2].partition("`")[0]


def top_level(tree):
    return {
        (alias.lineno, f"{node.module}.{alias.name}"): node.lineno
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and not node.level
        for alias in node.names
    }


def invoke(binary, rules, *args, data=None):
    try:
        result = subprocess.run(
            [
                binary,
                "check",
                "--isolated",
                "--no-cache",
                "--preview",
                "--select",
                rules,
                *args,
            ],
            check=False,
            input=data,
            capture_output=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Ruff timed out. Try a smaller scan.") from exc
    # Exit 1 means findings. Refuse incomplete scans and non-converging edits.
    if (
        result.returncode not in (0, 1)
        or b"failed to converge" in result.stderr.lower()
    ):
        raise ValueError(
            f"Ruff failed: {result.stderr.decode(errors='replace').strip()}"
        )
    return result.stdout


def lint(binary, paths):
    by_file = defaultdict(list)
    # Pass only validated files. Directory discovery could include skipped
    # folders or follow paths outside the inventory. Bound command length.
    for start in range(0, len(paths), 64):
        batch = paths[start : start + 64]
        raw = invoke(binary, "AIR3,F401,E902", "--output-format", "json", *batch)
        for item in json.loads(raw):
            path = Path(item["filename"])
            if path not in batch or item["code"] == "E902":
                raise ValueError(f"Ruff could not inspect {path}")
            by_file[path].append(item)
    return by_file


def fix_source(binary, path, data, items):
    """Let Ruff edit stdin. Only the caller writes back completed changes."""
    stdin = ["--stdin-filename", path, "-"]
    safe = ["--fix", "--no-unsafe-fixes"]
    if any(
        i["code"] != "F401" and (i["fix"] or {}).get("applicability") == "safe"
        for i in items
    ):
        changed = invoke(binary, "AIR3", *safe, *stdin, data=data)
        if changed != data:
            data = changed
            # An AIR3 rewrite can leave a previously used import behind.
            items = json.loads(
                invoke(binary, "F401", "--output-format", "json", *stdin, data=data)
            )

    return clean_imports(binary, path, data, items)


def clean_imports(binary, path, data, items):
    """Keep unrelated F401 fixes out of the user's migration diff."""
    unused = [i for i in items if i["code"] == "F401"]
    if not unused or path.name == "__init__.py":
        return data
    tree = ast.parse(data.decode("utf-8-sig"))
    imports = top_level(tree)
    remove = set()
    protect = set()
    for item in unused:
        name = symbol(item)
        key = (item["location"]["row"], name)
        if name in OBSOLETE and key in imports:
            remove.add(key)
        else:
            protect.add(name)
    if not remove:
        return data
    # A single Ruff edit can remove multiple names on one import statement.
    # Protect the other names before asking Ruff to calculate the edit.
    config = "lint.pyflakes.allowed-unused-imports=" + json.dumps(
        sorted(protect), ensure_ascii=False
    )
    updated = invoke(
        binary,
        "F401",
        "--fix",
        "--no-unsafe-fixes",
        "--config",
        config,
        "--stdin-filename",
        path,
        "-",
        data=data,
    )
    # Ruff's exclusion setting can miss relative imports. Accept cleanup only
    # when the resulting syntax exactly matches the intended removals.
    for node in list(tree.body):
        if not isinstance(node, ast.ImportFrom) or node.level:
            continue
        node.names = [
            alias
            for alias in node.names
            if (alias.lineno, f"{node.module}.{alias.name}") not in remove
        ]
        if not node.names:
            tree.body.remove(node)
    if ast.dump(tree) != ast.dump(ast.parse(updated.decode("utf-8-sig"))):
        return data
    return updated


def run(root, sources, fix):
    try:
        from ruff import find_ruff_bin
    except ImportError as exc:
        raise ValueError(
            "Ruff is missing. Run with uv run --locked python main.py ..."
        ) from exc

    binary = find_ruff_bin()
    paths = [path for path in sources if path.suffix == ".py"]
    results = lint(binary, paths)
    edits = {}
    if fix:
        for path, items in results.items():
            if any(i["name"] == "invalid-syntax" for i in items):
                continue
            data = path.read_bytes()
            try:
                updated = fix_source(binary, path, data, items)
                if updated != data:
                    ast.parse(updated.decode("utf-8-sig"))
                    edits[path] = (data, updated)
            except (SyntaxError, UnicodeError) as exc:
                raise ValueError(f"Cannot safely edit {path}: {exc}") from exc
        for path, (original, _) in edits.items():
            if (
                path.is_symlink()
                or path.stat().st_nlink != 1
                or path.read_bytes() != original
            ):
                raise ValueError(f"Refusing to modify a linked or changed file: {path}")
        for path, (_, updated) in edits.items():
            # Replace each regular file atomically and preserve its mode.
            with TemporaryDirectory(dir=path.parent) as temp:
                replacement = Path(temp) / path.name
                replacement.write_bytes(updated)
                replacement.chmod(path.stat().st_mode & 0o777)
                replacement.replace(path)
        if edits:
            results = lint(binary, paths)
    return results, {
        "version": version("ruff"),
        "files_checked": len(paths),
        "files_changed": sorted(str(path.relative_to(root)) for path in edits),
    }


def merge(items, tree, hits, ranges, dags, single_owner):
    """Credit the native finding on overlap and append Ruff-only diagnostics."""
    imports = top_level(tree)
    native = {(hit["line"], hit["code"]): hit for hit in hits}
    for item in items:
        rule = item["code"] or ""
        line = item["location"]["row"]
        name = symbol(item)
        if rule == "F401":
            if name not in OBSOLETE:
                continue
            overlap = OBSOLETE[name]
            blocker = (line, name) in imports
        elif rule.startswith("AIR3"):
            overlap = OVERLAP.get((rule, name), ())
            blocker = rule.startswith("AIR30")
        else:
            continue
        # A multiline import can be reported on the statement or the alias.
        statement = imports.get((line, name), line)
        shared = next(
            (
                native[row, code]
                for code in overlap
                for row in (line, statement)
                if (row, code) in native
            ),
            None,
        )
        if shared:
            shared["source"] = "both"
            if rule not in shared.setdefault("ruff", []):
                shared["ruff"].append(rule)
            continue
        targets = [
            d["dag_id"] for start, node, d in ranges if start <= line <= node.end_lineno
        ]
        if not targets and (single_owner or (line, name) in imports):
            targets = [d["dag_id"] for d in dags]
        hits.append(
            {
                "code": rule,
                "line": line,
                "column": item["location"]["column"],
                "severity": "blocker" if blocker else "review",
                "action": item["message"],
                "dags": sorted(targets),
                "source": "ruff",
                "ruff": [rule],
            }
        )
