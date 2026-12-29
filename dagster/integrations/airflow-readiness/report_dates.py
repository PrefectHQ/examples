"""Link cron workflows to calendar-day reads and potentially empty SQL windows."""

import ast
from collections import Counter, defaultdict
from pathlib import Path

from checks import context_key
from legacy_checks import dotted, imported_calls
from runtime_checks import _body
from sql_windows import OPERATORS, query, windows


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

    def record(self, path, tree, ranges):
        for name, line in _day_reads(tree):
            self.reads[path, name].add(line)
        # One literal factory loop can expand to multiple DAGs on the same node.
        owners = defaultdict(set)
        for _, node, dag in ranges:
            if dag["schedule"]["kind"] == "cron":
                owners[node].add(dag["dag_id"])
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
                if helper != path:
                    self.callers[helper, task].update(calls[call])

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
