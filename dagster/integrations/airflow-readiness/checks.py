"""Airflow 3.4 risk signals. Inspect syntax only, never import a DAG."""

import ast
import re
from collections import defaultdict

from legacy_checks import LEGACY_RULES, dotted, imported_calls, legacy_hits
from orm_checks import ORM_RULES, orm_hits
from runtime_checks import RUNTIME_RULES, runtime_hits

# One weight per distinct rule per DAG. A review needs runtime or configuration evidence.
RULES = {
    **LEGACY_RULES,
    **ORM_RULES,
    **RUNTIME_RULES,
    "invalid-sdk-import": (
        "blocker",
        "This import failed on Airflow 3.4. Use from airflow.sdk import DAG, task and apply @task directly.",
    ),
    "invalid-sdk-review": (
        "review",
        "Check whether Airflow 3.4 reaches this fallback or deferred import. DAG and task are available from airflow.sdk.",
    ),
    "datasets": (
        "blocker",
        "Remove stale airflow.datasets imports. For Dataset, use airflow.sdk.Asset.",
    ),
    "datasets-fallback": (
        "review",
        "Check the Airflow 3 branch of this compatibility import.",
    ),
    "dataset-root": (
        "blocker",
        "Remove Dataset from the airflow import, even if unused. Replace remaining uses with airflow.sdk.Asset.",
    ),
    "dataset-root-review": (
        "review",
        "Check whether Airflow 3 reaches this Dataset import. Use airflow.sdk.Asset on the Airflow 3 path.",
    ),
    "mappedoperator-import": (
        "blocker",
        "Airflow 3.4 removed airflow.models.mappedoperator. Check the required symbols in airflow.sdk.definitions.mappedoperator.",
    ),
    "mappedoperator-review": (
        "review",
        "Check whether Airflow 3 reaches this import. airflow.models.mappedoperator is missing in 3.4.",
    ),
    "dagbag-import": (
        "review",
        "DagBag moved to airflow.dag_processing.dagbag. Check the deprecated import.",
    ),
    "dagbag-examples": (
        "blocker",
        "DagBag no longer accepts include_examples. Remove it and pass an explicit dag_folder.",
    ),
    "marker-execution-date": (
        "blocker",
        "Replace execution_date with logical_date on ExternalTaskMarker. Verify the rendered date selects the intended downstream run.",
    ),
    "schedule-interval": (
        "blocker",
        "Replace schedule_interval with schedule. For a timedelta, compare the first run time and consider DeltaDataIntervalTimetable to preserve the interval.",
    ),
    "missing-schedule": (
        "review",
        "An omitted schedule now defaults to None. Set the intended schedule explicitly. To preserve a daily interval anchored to start_date, check DeltaDataIntervalTimetable(timedelta(days=1)) and compare the output date.",
    ),
    "delta-schedule": (
        "review",
        "A duration schedule can trigger one interval early or shift data_interval_start to the trigger time. Compare the first run and output date. To preserve interval boundaries, check DeltaDataIntervalTimetable with the same duration.",
    ),
    "restart-window": (
        "review",
        (
            "For generated workflows with catchup=False, simulate a restart between scheduled runs. "
            "Compare data_interval_start and data_interval_end for the first batch after downtime. "
            "A historical replay can pass while the live window shifts."
        ),
    ),
    "unknown-schedule": (
        "review",
        "Check the unpacked DAG arguments for schedule or the removed schedule_interval key.",
    ),
    "request-window": (
        "review",
        "This cron configuration uses both interval bounds as request parameters. They can coincide on Airflow 3. Check the rendered request and expected records for the same trigger time.",
    ),
    "empty-window": (
        "review",
        "Equal interval bounds select zero rows in this range. Compare counts and totals at the same trigger time. To keep the preceding interval, check CronDataIntervalTimetable for a cron or DeltaDataIntervalTimetable for a duration.",
    ),
    "report-day": (
        "review",
        "This imported task reads or formats data_interval_start. A cron upgrade can shift it to the trigger day. Verify the report date and time for the same scheduled run on both versions.",
    ),
    "cron-date": (
        "review",
        "Compare the same scheduled run on both versions. A bare cron can shift the logical date and data interval. Verify catchup if missed runs matter.",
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
MARKERS = {
    "airflow.sensors.external_task.ExternalTaskMarker",
    "airflow.providers.standard.sensors.external_task.ExternalTaskMarker",
}

# Exact module and symbol pairs seen in generated upgrades and tested
# against Airflow 3.4. A similar-looking path can be a valid re-export.
INVALID_SDK_IMPORTS = {
    ("airflow.dag", "DAG"),
    ("airflow.operators.dag", "DAG"),
    ("airflow.task", "task"),
    ("airflow.decorators", "task_decorator"),
    ("airflow.decorators", "taskflow"),
    ("airflow.decorators.task", "task"),
    ("airflow.decorators.python", "task"),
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


def notification_dates(tree):
    """Count literal Slack message dates separately from business-date uses."""
    fields = {
        "airflow.providers.slack.operators.slack_webhook.SlackWebhookOperator": "message",
        "airflow.providers.slack.notifications.slack.send_slack_notification": "text",
    }
    calls = {
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(kw.arg in {"message", "text"} for kw in node.keywords)
    }
    if not calls:
        return
    for call, name in imported_calls(tree, calls):
        if name not in fields:
            continue
        for kw in call.keywords:
            value = kw.value
            if (
                kw.arg == fields[name]
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                for line, code in template_hits(value.value, value.lineno):
                    if code == "date-key":
                        yield line


def request_windows(tree, parse_schedule):
    """Look for paired API bounds in literal cron configurations used by DAG factories."""
    if not any(
        isinstance(stmt, ast.ImportFrom)
        and stmt.module in {"airflow", "airflow.sdk", "airflow.decorators"}
        and any(alias.name in {"dag", "DAG"} for alias in stmt.names)
        for stmt in tree.body
    ):
        return
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        options = {kw.arg: kw.value for kw in call.keywords}
        if not {"dag_id", "endpoint", "schedule"} <= options.keys():
            continue
        params = options.get("templated_params") or options.get("query_params")
        if not isinstance(params, ast.Dict) or parse_schedule(call)["kind"] != "cron":
            continue
        if not all(isinstance(key, ast.Constant) for key in params.keys):
            continue  # **overrides can replace either bound.
        fields = {key.value: value for key, value in zip(params.keys, params.values)}
        for first, last in (("startDate", "endDate"), ("start", "end"), ("from", "to")):
            pair = (fields.get(first), fields.get(last))
            if not all(
                isinstance(v, ast.Constant) and isinstance(v.value, str) for v in pair
            ):
                continue
            start, end = (
                re.fullmatch(
                    r"{{\s*data_interval_" + bound + r"(\.isoformat\(\))?\s*}}",
                    value.value.strip(),
                )
                for value, bound in zip(pair, ("start", "end"))
            )
            if start and end and start[1] == end[1]:
                yield pair[0].lineno
                break


def option_dicts(tree):
    """A dictionary may be mutated unless all its reads are **kwargs expansions."""
    expansions = {
        kw.value
        for kw in ast.walk(tree)
        if isinstance(kw, ast.keyword) and kw.arg is None
    }
    return _module_values(tree, ast.Dict, expansions) if expansions else {}


def _module_values(tree, kind, allowed_reads=None):
    """Single module-level bindings without shadowing or reassignment."""
    bindings = {}
    definitions = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
        elif isinstance(stmt, ast.AnnAssign):
            target = stmt.target
        else:
            continue
        if (
            isinstance(target, ast.Name)
            and isinstance(stmt.value, kind)
            and target.id not in bindings
        ):
            bindings[target.id] = stmt.value
            definitions.add(target)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node not in definitions:
            if not isinstance(node.ctx, ast.Load) or (
                allowed_reads is not None and node not in allowed_reads
            ):
                bindings.pop(node.id, None)
        elif isinstance(node, ast.ExceptHandler):
            bindings.pop(node.name, None)
        elif isinstance(node, ast.alias):
            bindings.pop(node.asname or node.name.split(".")[0], None)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bindings.pop(node.name, None)
        elif isinstance(node, ast.arg):
            bindings.pop(node.arg, None)
    return bindings


def dag_calls(node):
    if isinstance(node, ast.With):
        return [item.context_expr for item in node.items]
    if isinstance(node, ast.Assign):
        return [node.value]
    return node.decorator_list


def schedule_options(call, mappings):
    """Resolve schedule keys without evaluating the rest of the DAG arguments."""
    fields = []
    legacy_lines = set()
    unknown = False
    for kw in call.keywords:
        if kw.arg == "schedule":
            fields.append(kw)
        if kw.arg is not None:
            continue
        options = kw.value
        if isinstance(options, ast.Name):
            options = mappings.get(options.id)
            if options is None or options.end_lineno >= kw.lineno:
                unknown = True
                continue
        if not isinstance(options, ast.Dict):
            unknown = True
            continue
        resolved = {}
        for key, value in zip(options.keys, options.values):
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                # A later **mapping can replace values, but cannot remove
                # an incompatible keyword that is already present.
                resolved.clear()
                unknown = True
            elif key.value in {"schedule", "schedule_interval", "timetable"}:
                resolved[key.value] = ast.keyword(arg=key.value, value=value)
                if key.value == "schedule_interval":
                    legacy_lines.add(key.lineno)
        fields.extend(resolved.values())
    return fields, legacy_lines, unknown


# A cross-version fallback can bind the same constructor through two imports.
DAG_IMPORTS = {
    "airflow.DAG": "airflow.DAG",
    "airflow.models.DAG": "airflow.DAG",
    "airflow.models.dag.DAG": "airflow.DAG",
    "airflow.sdk.DAG": "airflow.DAG",
    "airflow.sdk.definitions.dag.DAG": "airflow.DAG",
    "airflow.decorators.dag": "airflow.sdk.dag",
    "airflow.sdk.dag": "airflow.sdk.dag",
}


def _loop_options(tree):
    """Bind a fresh literal to its adjacent DAG call only, never to the whole file."""
    for loop in ast.walk(tree):
        if not isinstance(loop, ast.For):
            continue
        variables = {n.id for n in ast.walk(loop.target) if isinstance(n, ast.Name)}
        for stmt, use in zip(loop.body, loop.body[1:]):
            if not (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and isinstance(stmt.value, ast.Dict)
                and isinstance(use, ast.With)
                and len(use.items) == 1
            ):
                continue
            call = use.items[0].context_expr
            if not isinstance(call, ast.Call):
                continue
            name = stmt.targets[0].id
            reads = [
                n for n in ast.walk(call) if isinstance(n, ast.Name) and n.id == name
            ]
            if len(reads) != 1 or not any(
                kw.arg is None and kw.value is reads[0] for kw in call.keywords
            ):
                continue  # Another argument might mutate the mapping.
            if not all(
                isinstance(k, ast.Constant) and isinstance(k.value, str)
                for k in stmt.value.keys
            ):
                continue  # A computed key or **override could change the schedule.
            fields = {k.value: v for k, v in zip(stmt.value.keys, stmt.value.values)}
            policy = fields.get("catchup")
            restart = (isinstance(policy, ast.Constant) and policy.value is False) or (
                isinstance(policy, ast.Name) and policy.id in variables
            )
            yield call, {name: stmt.value}, restart


def dag_options(tree):
    """A schedule can be visible even when a generated DAG ID cannot be resolved."""
    names = {"DAG", "dag"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level:
            names.update(
                item.asname
                for item in node.names
                if item.asname and f"{node.module}.{item.name}" in DAG_IMPORTS
            )
    calls = [
        call
        for call in ast.walk(tree)
        if isinstance(call, ast.Call) and dotted(call.func).split(".")[-1] in names
    ]
    if not calls:
        return {}
    mappings = option_dicts(tree)
    local = {call: (values, restart) for call, values, restart in _loop_options(tree)}
    result = {}
    for call in calls:
        values, restart = local.get(call, ({}, False))
        fields, legacy, unknown = schedule_options(call, mappings | values)
        result[call] = fields, legacy, unknown, restart
    return result


def delta_schedules(tree, options, dag_ids):
    """Match the outer schedule value only. A duration inside a timetable is explicit."""
    constants = None
    candidates = {}
    for dag, (fields, _, _, restart) in options.items():
        for field in fields:
            if field.arg != "schedule" and not (
                restart and field.arg == "schedule_interval"
            ):
                continue
            value = field.value
            if isinstance(value, ast.Name):
                if constants is None:
                    constants = _module_values(tree, ast.Call)
                value = constants.get(value.id)
                if value is None or value.end_lineno >= field.value.lineno:
                    continue
            if isinstance(value, ast.Call):
                candidates[dag, field.value.lineno, restart] = value
    if not candidates:
        return

    calls = {dag for dag, _, _ in candidates} | set(candidates.values())
    imports = dict(imported_calls(tree, calls, equivalents=DAG_IMPORTS))
    owners = defaultdict(set)
    for (dag, line, restart), value in candidates.items():
        if imports.get(dag) in DAG_IMPORTS and imports.get(value) in {
            "datetime.timedelta",
            "dateutil.relativedelta.relativedelta",
        }:
            code = "restart-window" if restart else "delta-schedule"
            owners[line, code].update(dag_ids.get(dag, ()))
    for (line, code), ids in owners.items():
        yield line, code, sorted(ids)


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
    # A function, version check or fallback can keep an old import off the 3.4 path.
    top_level = set(tree.body)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if isinstance(node, ast.ImportFrom) and node.level:
            continue
        module = node.module if isinstance(node, ast.ImportFrom) else None
        mapped = (
            "mappedoperator-import" if node in top_level else "mappedoperator-review"
        )
        if module == "airflow.models.mappedoperator":
            yield node.lineno, mapped
        for name in node.names:
            full = f"{module}.{name.name}" if module else name.name
            if (module, name.name) in INVALID_SDK_IMPORTS:
                yield (
                    name.lineno,
                    "invalid-sdk-import" if node in top_level else "invalid-sdk-review",
                )
            if module or name.asname:
                aliases[name.asname or name.name] = full
            if full == "airflow.models.mappedoperator":
                yield name.lineno, mapped
            if module == "airflow" and name.name == "Dataset":
                yield (
                    name.lineno,
                    "dataset-root" if node in top_level else "dataset-root-review",
                )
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
    dated_calls = {}
    yield from imports(tree, aliases)
    yield from legacy_hits(tree)
    yield from runtime_hits(tree)
    yield from orm_hits(tree)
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
            if name in {"gusty.create_dag", "gusty.create_dags"}:
                yield node.lineno, "gusty-factory"
            if uses_metadata_db(node, name, aliases):
                yield node.lineno, "metadata-db"
            kwargs = {kw.arg: kw.lineno for kw in node.keywords}
            if "execution_date" in kwargs:
                dated_calls[node] = kwargs["execution_date"]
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
    if dated_calls:
        for call, name in imported_calls(tree, dated_calls):
            if name in MARKERS:
                yield dated_calls[call], "marker-execution-date"
