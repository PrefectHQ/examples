"""Review task code that expects ORM fields on Airflow 3 SDK runtime objects."""

import ast
from collections import Counter

RUNTIME_RULES = {
    "task-dag-id": (
        "review",
        "If this run came from task context, use dag_run.dag_id directly. The SDK run has no nested DAG.",
    ),
    "task-instance-lookup": (
        "review",
        "SDK runs lack get_task_instance and get_task_instances. Check ti.get_task_states for state or pass task outputs via XCom.",
    ),
    "ti-dag-run": (
        "review",
        "Read dag_run from task context or an injected dag_run parameter. The runtime task instance lacks ti.dag_run.",
    ),
}


def _body(function):
    """Walk one local scope. Nested tasks get their own pass."""
    pending = list(reversed(function.body))
    while pending:
        node = pending.pop()
        if isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            continue
        yield node
        pending.extend(reversed(list(ast.iter_child_nodes(node))))


def _source(node, origins, getters):
    if isinstance(node, ast.Name):
        return origins.get(node.id)
    if isinstance(node, ast.Subscript):
        obj, key = node.value, node.slice
    elif isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in getters:
            return "context"
        if not isinstance(node.func, ast.Attribute):
            return None
        obj = node.func.value
        if node.func.attr == "get_dagrun" and _source(obj, origins, getters) == "ti":
            return "dag_run"
        if node.func.attr != "get" or not node.args:
            return None
        key = node.args[0]
    else:
        return None
    if isinstance(key, ast.Constant) and _source(obj, origins, getters) == "context":
        return {"dag_run": "dag_run", "ti": "ti", "task_instance": "ti"}.get(key.value)
    return None


def _is_task(decorator, decorators):
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    if isinstance(target, ast.Attribute):
        target = target.value
    return isinstance(target, ast.Name) and target.id in decorators


def _function_hits(fn, decorators, getters):
    task = any(_is_task(d, decorators) for d in fn.decorator_list)
    params = fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
    origins = {}
    if task:
        for arg in params:
            if arg.arg in {"ti", "task_instance", "dag_run"}:
                origins[arg.arg] = "dag_run" if arg.arg == "dag_run" else "ti"
    # Undecorated sensor callables and helpers can also accept **context.
    if fn.args.kwarg and fn.args.kwarg.arg in {"context", "ctx", "kwargs"}:
        origins[fn.args.kwarg.arg] = "context"
    nodes = list(_body(fn))
    writes = Counter(
        n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    )
    getters = getters.difference(writes, (arg.arg for arg in params))
    for name in writes:
        origins.pop(name, None)
    for node in nodes:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and writes[target.id] == 1:
                    origins[target.id] = _source(node.value, origins, getters)
        elif isinstance(node, ast.Attribute):
            if node.attr == "dag_run" and _source(node.value, origins, getters) == "ti":
                yield node.lineno, "ti-dag-run"
            if (
                node.attr == "dag_id"
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "dag"
                and _source(node.value.value, origins, getters) == "dag_run"
            ):
                yield node.lineno, "task-dag-id"
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"get_task_instance", "get_task_instances"}
            and _source(node.func.value, origins, getters) == "dag_run"
        ):
            yield node.lineno, "task-instance-lookup"


def runtime_hits(tree):
    decorators, getters = set(), set()
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.level:
            continue
        for item in node.names:
            if (
                node.module in {"airflow.sdk", "airflow.decorators"}
                and item.name == "task"
            ):
                decorators.add(item.asname or item.name)
            if (
                node.module
                in {
                    "airflow.sdk",
                    "airflow.operators.python",
                    "airflow.providers.standard.operators.python",
                }
                and item.name == "get_current_context"
            ):
                getters.add(item.asname or item.name)
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and (
            decorators or getters or fn.args.kwarg
        ):
            yield from _function_hits(fn, decorators, getters)
