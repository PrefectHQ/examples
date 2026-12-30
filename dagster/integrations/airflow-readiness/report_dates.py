"""Link scheduled workflows to date reads and potentially empty SQL windows."""

import ast
import re
from collections import Counter, defaultdict
from pathlib import Path

from checks import context_key, dag_calls
from legacy_checks import dotted, imported_calls
from runtime_checks import _body
from sql_windows import OPERATORS, query, windows
from task_windows import task_windows
from workflow_inventory import _string, _values


def _named_cron(tree, node, root, path, sources):
    """Resolve a schedule constant like 'from policy import CYCLE' statically."""
    # Only a top-level DAG can use the module bindings without local shadowing.
    if node not in tree.body:
        return False
    calls = dag_calls(node)
    if len(calls) != 1 or not isinstance(calls[0], ast.Call):
        return False
    fields = [
        kw.value
        for kw in calls[0].keywords
        if kw.arg in {"schedule", "schedule_interval"}
    ]
    if len(fields) != 1 or not isinstance(fields[0], (ast.Name, ast.Attribute)):
        return False
    value = _string(fields[0], _values(tree, root, path, sources, node.lineno))
    if not value:
        return False
    return value in {
        "@hourly",
        "@daily",
        "@weekly",
        "@monthly",
        "@quarterly",
        "@yearly",
    } or bool(re.fullmatch(r"[\d*/,-]+(?:[ \t]+[\w*/?,#-]+){4}", value.strip()))


def _day_reads(tree):
    decorators = {
        item.asname or item.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and not node.level
        and node.module in {"airflow.sdk", "airflow.decorators"}
        for item in node.names
        if item.name == "task"
    }
    if not decorators:
        return
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not any(
            dotted(d.func if isinstance(d, ast.Call) else d) in decorators
            for d in fn.decorator_list
        ):
            continue
        params = {p.arg for p in fn.args.args + fn.args.kwonlyargs}
        nodes = list(_body(fn))
        writes = {
            n.id
            for n in nodes
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        }
        for node in nodes:
            if not isinstance(node, ast.Call) or not isinstance(
                node.func, ast.Attribute
            ):
                continue
            if node.func.attr not in {"date", "strftime"}:
                continue
            value = node.func.value
            if isinstance(value, ast.Name):
                if value.id == "data_interval_start" and value.id in params - writes:
                    yield fn.name, value.lineno
            elif context_key(value) == "data_interval_start":
                obj = (
                    value.value
                    if isinstance(value, ast.Subscript)
                    else value.func.value
                )
                if isinstance(obj, ast.Call) or (
                    fn.args.kwarg
                    and dotted(obj) == fn.args.kwarg.arg
                    and dotted(obj) not in writes
                ):
                    yield fn.name, value.lineno


class ReportDates:
    """Collect small references, then join in either scan order without importing code."""

    def __init__(self, root, sources):
        self.root = root
        self.sources = set(sources)
        self.reads = defaultdict(set)
        self.callers = defaultdict(set)
        self.windows = defaultdict(set)
        self.sql_files = {}
        self.sql_callers = defaultdict(set)

    def record_sql(self, path, source):
        if "data_interval_start" in source:
            self.sql_files[path] = {line for line, _ in windows(source)}

    def record(self, path, tree, ranges, durations):
        for name, line in _day_reads(tree):
            self.reads[path, name].add(line)
        # One literal factory loop can expand to multiple DAGs on the same node.
        owners = defaultdict(set)
        duration_ids = {dag_id for _, _, ids in durations for dag_id in ids}
        cron_ids = set()
        for _, node, dag in ranges:
            kind = dag["schedule"]["kind"]
            if kind == "cron" or (
                kind == "expression"
                and _named_cron(tree, node, self.root, path, self.sources)
            ):
                # Use the same classification for inline template checks.
                # These dictionaries are copies, separate from the planner.
                if kind == "expression":
                    dag["schedule"] = {"kind": "cron"}
                cron_ids.add(dag["dag_id"])
                owners[node].add(dag["dag_id"])
            elif dag["dag_id"] in duration_ids:
                owners[node].add(dag["dag_id"])
        for line, dag_id in task_windows(tree, ranges, owners):
            self.windows[path, line].add(dag_id)
        calls = defaultdict(set)
        for node, ids in owners.items():
            for call in ast.walk(node):
                if isinstance(call, ast.Call):
                    calls[call].update(ids)
        inline = Counter()
        if not calls:
            return inline
        # Resolve only unique files in the scanned project or DAG directory.
        roots = {self.root, path.parent}
        roots.update(
            p for p in path.parents if p.name == "dags" and p.is_relative_to(self.root)
        )
        for call, qualified in imported_calls(tree, calls):
            if qualified in OPERATORS:
                value = query(call)
                if value is None:
                    continue
                if value.value.endswith(".sql"):
                    # Join only relative paths already read by the scanner.
                    if not Path(value.value).is_absolute():
                        self.sql_callers[path.parent / value.value].update(calls[call])
                else:
                    for line, end in windows(value.value, value.lineno):
                        self.windows[path, line].update(calls[call])
                        inline.update((line, end))
                continue
            module, _, task = qualified.rpartition(".")
            if not module or module.startswith("airflow."):
                continue
            source = Path(*module.split(".")).with_suffix(".py")
            matches = self.sources.intersection(base / source for base in roots)
            if len(matches) == 1:
                helper = matches.pop()
                if helper != path and (cron := calls[call] & cron_ids):
                    self.callers[helper, task].update(cron)

        return inline

    def window_findings(self):
        for path in self.sql_files.keys() & self.sql_callers.keys():
            for line in self.sql_files[path]:
                yield (
                    str(path.relative_to(self.root)),
                    line,
                    sorted(self.sql_callers[path]),
                )
        for (path, line), ids in self.windows.items():
            yield str(path.relative_to(self.root)), line, sorted(ids)

    def findings(self):
        for key in self.callers.keys() & self.reads.keys():
            for line in self.reads[key]:
                yield (
                    str(key[0].relative_to(self.root)),
                    line,
                    sorted(self.callers[key]),
                )
