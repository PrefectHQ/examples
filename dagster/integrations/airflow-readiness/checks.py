"""Airflow 3.4 risk signals. Inspect syntax only, never import a DAG."""

import ast
import re

# One weight per distinct rule per DAG. A review needs runtime or configuration evidence.
RULES = {
    "datasets": (
        "blocker",
        "Remove stale airflow.datasets imports. For Dataset, use airflow.sdk.Asset.",
    ),
    "datasets-fallback": (
        "review",
        "Check the Airflow 3 branch of this compatibility import.",
    ),
    "dagbag-import": (
        "review",
        "DagBag moved to airflow.dag_processing.dagbag. Check the deprecated import.",
    ),
    "dagbag-examples": (
        "blocker",
        "DagBag no longer accepts include_examples. Remove it and pass an explicit dag_folder.",
    ),
    "schedule-interval": (
        "blocker",
        "Replace schedule_interval with schedule and verify the timetable.",
    ),
    "missing-schedule": (
        "review",
        "An omitted schedule now defaults to None. Set the intended schedule explicitly.",
    ),
    "cron-date": (
        "review",
        "Compare the same scheduled run on both versions. A bare cron can shift the logical date and data interval.",
    ),
    "manual-date": (
        "review",
        "Test a manual trigger without a logical date. Date keys such as ds can be absent.",
    ),
    "removed-context": (
        "review",
        "Replace removed Airflow 2 context keys. Verify the intended logical date or interval in a rendered task.",
    ),
    "metadata-db": (
        "review",
        "If this runs in a task, replace direct Airflow metadata access with the SDK or REST API.",
    ),
    "rest-v1": (
        "review",
        "Check this Airflow REST client against /api/v2, including authentication and response fields.",
    ),
    "sla": (
        "review",
        "Verify alert coverage. Airflow 3 removed legacy SLAs. Evaluate Deadline Alerts.",
    ),
}
REMOVED = {
    "execution_date",
    "prev_execution_date",
    "next_execution_date",
    "prev_execution_date_success",
    "prev_ds",
    "next_ds",
    "prev_ds_nodash",
    "next_ds_nodash",
    "yesterday_ds",
    "tomorrow_ds",
    "yesterday_ds_nodash",
    "tomorrow_ds_nodash",
}
DATES = {
    "ds",
    "ds_nodash",
    "logical_date",
    "data_interval_start",
    "data_interval_end",
    "ts",
    "ts_nodash",
    "ts_nodash_with_tz",
}
TEMPLATE = re.compile(r"{{.*?}}|{%.*?%}", re.DOTALL)
BAG_MODULES = {
    "airflow.models",
    "airflow.models.dagbag",
    "airflow.dag_processing.dagbag",
}


def context_rules(keys):
    if REMOVED.intersection(keys):
        yield "removed-context"
    if DATES.intersection(keys):
        yield "date-key"


def template_hits(text, start=1):
    for match in TEMPLATE.finditer(text):
        # Only bare template keys count. params.ds and params["ds"] are user inputs.
        expr = re.sub(r"'[^']*'|\"[^\"]*\"", "", match.group())
        keys = re.findall(r"(?<![\w.])\w+", expr)
        if "dag_run.execution_date" in expr:
            keys.append("execution_date")
        for code in context_rules(keys):
            yield start + text.count("\n", 0, match.start()), code


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return ""


def guarded_lines(tree):
    """An import with an ImportError fallback may work across both versions."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        for handler in node.handlers:
            exceptions = (
                handler.type.elts
                if isinstance(handler.type, ast.Tuple)
                else [handler.type]
            )
            if any(
                dotted(exc) in {"ImportError", "ModuleNotFoundError"}
                for exc in exceptions
            ):
                yield from range(node.lineno, node.end_lineno + 1)
                break


def imports(tree, aliases):
    guarded = set(guarded_lines(tree))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        module = node.module if isinstance(node, ast.ImportFrom) else None
        for name in node.names:
            full = f"{module}.{name.name}" if module else name.name
            if module or name.asname:
                aliases[name.asname or name.name] = full
            if full == "airflow.datasets" or full.startswith("airflow.datasets."):
                yield (
                    node.lineno,
                    "datasets-fallback" if node.lineno in guarded else "datasets",
                )
            if full in {"airflow.models.DagBag", "airflow.models.dagbag.DagBag"}:
                yield node.lineno, "dagbag-import"


def context_key(node):
    if isinstance(node, ast.Subscript):
        obj, key = node.value, node.slice
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
    ):
        obj, key = node.func.value, node.args[0]
    else:
        return None
    from_call = (
        isinstance(obj, ast.Call)
        and dotted(obj.func).split(".")[-1] == "get_current_context"
    )
    if from_call or dotted(obj) in {"context", "kwargs", "ctx"}:
        return key.value if isinstance(key, ast.Constant) else None
    return None


def qualified(node, aliases):
    first, dot, rest = dotted(node).partition(".")
    return aliases.get(first, first) + dot + rest


def uses_metadata_db(call, name, aliases):
    # Match Airflow sessions and models, not ordinary application database queries.
    if name in {"airflow.settings.Session", "airflow.utils.session.create_session"}:
        return True
    if not name.endswith(".query") or not call.args:
        return False
    model = qualified(call.args[0], aliases)
    return model.startswith("airflow.models.") and model.split(".")[-1] in {
        "DagRun",
        "TaskInstance",
        "DagModel",
        "XCom",
        "Variable",
        "Connection",
    }


def python_hits(tree):
    aliases = {}
    yield from imports(tree, aliases)
    strings = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    has_dags_path = any("/dags/" in n.value for n in strings)
    for node in strings:
        yield from template_hits(node.value, node.lineno)
        if "/api/v1/dags" in node.value or (
            has_dags_path and node.value.rstrip("/").endswith("/api/v1")
        ):
            yield node.lineno, "rest-v1"

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = qualified(node.func, aliases)
            if uses_metadata_db(node, name, aliases):
                yield node.lineno, "metadata-db"
            kwargs = {kw.arg: kw.lineno for kw in node.keywords}
            if (
                name.rpartition(".")[0] in BAG_MODULES
                and name.endswith(".DagBag")
                and "include_examples" in kwargs
            ):
                yield kwargs["include_examples"], "dagbag-examples"
            if (
                name.startswith("airflow.")
                and name.split(".")[-1] in {"DAG", "dag"}
                and "schedule_interval" in kwargs
            ):
                yield kwargs["schedule_interval"], "schedule-interval"
            for key in ("sla", "sla_miss_callback"):
                if key in kwargs and name.startswith("airflow."):
                    yield kwargs[key], "sla"
        if isinstance(node, ast.FunctionDef) and any(
            dotted(d.func if isinstance(d, ast.Call) else d).split(".")[-1] == "task"
            for d in node.decorator_list
        ):
            for arg in node.args.args + node.args.kwonlyargs:
                for code in context_rules({arg.arg}):
                    yield arg.lineno, code
        key = context_key(node)
        if key in REMOVED or key in DATES:
            for code in context_rules({key}):
                yield node.lineno, code
