"""Check for an SDK connection passed to a SQLAlchemy query after migration."""

import ast

ORM_RULES = {
    "sdk-orm-query": (
        "review",
        "SQLAlchemy cannot query airflow.sdk.Connection. In tasks, use Connection.get() for reads and the REST API for writes.",
    ),
}

SDK_CONNECTIONS = {
    "airflow.sdk.Connection",
    "airflow.sdk.definitions.connection.Connection",
}
SESSIONS = {"sqlalchemy.orm.Session", "sqlalchemy.orm.session.Session"}


def _path(node, names):
    if isinstance(node, ast.Name):
        return names.get(node.id, "")
    if isinstance(node, ast.Attribute):
        return f"{_path(node.value, names)}.{node.attr}"
    return ""


def _scope(body):
    """Don't carry a session parameter into a different function."""
    pending = list(body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            pending.extend(ast.iter_child_nodes(node))


def _bindings(nodes):
    names = {}
    for node in nodes:
        if isinstance(node, ast.Import | ast.ImportFrom):
            for item in node.names:
                local = item.asname or item.name.split(".")[0]
                if isinstance(node, ast.ImportFrom):
                    path = "" if node.level else f"{node.module}.{item.name}"
                else:
                    path = item.name if item.asname else local
                if names.setdefault(local, path) != path:
                    names[local] = ""
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names[node.id] = ""
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names[node.name] = ""
    return names


def orm_hits(tree):
    """Limit advice to typed or Airflow-injected sessions and explicit SDK imports."""
    if not any(
        isinstance(n, ast.Attribute) and n.attr == "query" for n in ast.walk(tree)
    ):
        return
    imports = _bindings(_scope(tree.body))
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        args = fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
        provided = any(
            _path(d, imports) == "airflow.utils.session.provide_session"
            for d in fn.decorator_list
        )
        sessions = {
            arg.arg
            for arg in args
            if _path(arg.annotation, imports) in SESSIONS
            or (provided and arg.arg == "session")
        }
        if not sessions:
            continue
        local = _bindings(_scope(fn.body))
        sessions.difference_update(local)
        names = imports | local | {arg.arg: "" for arg in args}
        for call in _scope(fn.body):
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "query"
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id in sessions
                and any(_path(arg, names) in SDK_CONNECTIONS for arg in call.args)
            ):
                yield call.lineno, "sdk-orm-query"
