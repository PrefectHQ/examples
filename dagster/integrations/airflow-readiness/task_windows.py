"""Follow a local Python task's interval bounds to a direct SQL execution."""

import ast

from checks import DAG_IMPORTS, context_key
from legacy_checks import PYTHON_OPERATORS, imported_calls
from runtime_checks import _body
from sql_windows import windows
from workflow_inventory import _dag_call, _single_bindings, _target

_BOUNDS = {"data_interval_start", "data_interval_end"}
_EXECUTORS = {"execute", "query", "command", "get_pandas_df", "get_records"}


def _bound(value, origins, context):
    if isinstance(value, ast.Name):
        return origins.get(value.id)
    if (
        isinstance(value, ast.Subscript)
        and isinstance(value.value, ast.Name)
        and value.value.id == context
    ):
        return context_key(value)


def _sql(value, origins, context):
    """Normalize only known f-string substitutions for the literal SQL matcher."""
    parts = []
    for part in value.values:
        if isinstance(part, ast.Constant):
            if "{{" in part.value:
                return
            parts.append(part.value)
            continue
        if part.conversion != -1:
            return
        key = _bound(part.value, origins, context)
        if key not in _BOUNDS:
            return
        if part.format_spec:
            items = part.format_spec.values
            if len(items) != 1 or not isinstance(items[0], ast.Constant):
                return
            key += f'.strftime("{items[0].value}")'
        parts.append("{{ " + key + " }}")
    return "".join(parts)


def _queries(fn):
    nodes = list(_body(fn))
    writes = {
        n.id
        for n in nodes
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)
    }
    params = {p.arg for p in fn.args.args + fn.args.kwonlyargs}
    origins = {k: k for k in _BOUNDS & (params - writes)}
    context = fn.args.kwarg and fn.args.kwarg.arg
    if context in writes or any(
        isinstance(n, (ast.Attribute, ast.Subscript))
        and isinstance(n.value, ast.Name)
        and n.value.id == context
        and (isinstance(n, ast.Attribute) or not isinstance(n.ctx, ast.Load))
        for n in nodes
    ):
        context = None
    # Only single, unconditional local bindings. A reassigned or computed
    # bound (e.g. end minus a lookback) is deliberately outside this rule.
    single = _single_bindings(fn) - params
    strings = {}
    for stmt in fn.body:
        name = _target(stmt)
        if not isinstance(name, ast.Name) or name.id not in single:
            continue
        value = stmt.value
        if isinstance(value, ast.JoinedStr):
            strings[name.id] = (value.lineno, _sql(value, origins, context))
        elif (key := _bound(value, origins, context)) in _BOUNDS:
            origins[name.id] = key
    for call in nodes:
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr in _EXECUTORS
            and call.args
        ):
            continue
        sql = call.args[0]
        if isinstance(sql, ast.Name) and sql.id in strings:
            start, text = strings[sql.id]
        elif isinstance(sql, ast.JoinedStr):
            start, text = sql.lineno, _sql(sql, origins, context)
        else:
            continue
        if text and start <= sql.lineno:
            for line, _ in windows(text, start):
                yield line


def task_windows(tree, ranges, owners):
    """Bind a bare local task invocation or PythonOperator to a scheduled DAG."""
    if not ranges:
        return
    nodes = list(ast.walk(tree))
    if not any(isinstance(n, ast.JoinedStr) for n in nodes):
        return
    imports = dict(imported_calls(tree, {n for n in nodes if isinstance(n, ast.Call)}))
    single = _single_bindings(tree)
    tasks = {
        alias.asname or alias.name
        for s in tree.body
        if isinstance(s, ast.ImportFrom)
        and not s.level
        and s.module in {"airflow.sdk", "airflow.decorators"}
        for alias in s.names
        if alias.name == "task"
    } & single
    top = [n.value for n in tree.body if isinstance(n, (ast.Assign, ast.Expr))]
    for _, node, dag in ranges:
        constructor = _dag_call(node)
        if imports.get(constructor) not in DAG_IMPORTS:
            continue
        # A pre-Ruff legacy duration is still an interval risk after rename.
        if dag["dag_id"] not in owners.get(node, ()) and not any(
            k.arg == "schedule_interval"
            and imports.get(k.value) == "datetime.timedelta"
            for k in constructor.keywords
        ):
            continue
        body = getattr(node, "body", [])
        functions = {
            f.name: f
            for f in tree.body + body
            if isinstance(f, ast.FunctionDef) and f.name in single
        }
        assigned = _target(node)
        if isinstance(assigned, ast.Name) and assigned.id in single:
            candidates = top
        else:
            assigned = None
            candidates = [
                s.value for s in body if isinstance(s, (ast.Assign, ast.Expr))
            ]
        for call in candidates:
            if not isinstance(call, ast.Call):
                continue
            kws = {k.arg: k.value for k in call.keywords}
            if assigned:
                if (
                    not isinstance(kws.get("dag"), ast.Name)
                    or kws["dag"].id != assigned.id
                ):
                    continue
            elif "dag" in kws:
                continue
            if imports.get(call) in PYTHON_OPERATORS and not (
                {None, "op_kwargs", "op_args"} & kws.keys()
            ):
                ref = kws.get("python_callable")
                fn = functions.get(ref.id) if isinstance(ref, ast.Name) else None
                if not fn or fn.decorator_list:
                    continue
            elif (
                not assigned
                and not kws
                and not call.args
                and isinstance(call.func, ast.Name)
            ):
                fn = functions.get(call.func.id)
                if not fn or len(fn.decorator_list) != 1:
                    continue
                deco = fn.decorator_list[0]
                ref = deco.func if isinstance(deco, ast.Call) else deco
                if not isinstance(ref, ast.Name) or ref.id not in tasks:
                    continue
            else:
                continue
            for line in _queries(fn):
                yield line, dag["dag_id"]
