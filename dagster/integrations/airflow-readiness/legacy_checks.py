"""Detect obsolete Airflow operator imports and constructor arguments."""

import ast

LEGACY_RULES = {
    "provide-context": (
        "blocker",
        "Remove provide_context from the operator. Check that its Python callable accepts the context keys it needs.",
    ),
    "provide-context-review": (
        "review",
        "Check whether Airflow 3 reaches this operator. Remove provide_context on the Airflow 3 path.",
    ),
    "subdag-import": (
        "blocker",
        "Airflow 3 removed SubDagOperator. Replace the sub-DAG with a TaskGroup and verify task dependencies.",
    ),
    "subdag-review": (
        "review",
        "Check whether Airflow 3 reaches this SubDagOperator import. Use a TaskGroup on the Airflow 3 path.",
    ),
}

PYTHON_OPERATORS = {
    f"{module}.{name}"
    for module in (
        "airflow.operators.python",
        "airflow.operators.python_operator",
        "airflow.providers.standard.operators.python",
    )
    for name in ("PythonOperator", "BranchPythonOperator", "ShortCircuitOperator")
}
SUBDAG_MODULES = {"airflow.operators.subdag", "airflow.operators.subdag_operator"}


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return ""


def imported_calls(scope, calls, outer=None, *, equivalents=None):
    """Resolve calls and bare decorators only when their import is unambiguous."""
    bindings = {}
    nested = []
    candidates = []
    # Decorators run in the enclosing scope, before function parameters exist.
    decorators = getattr(scope, "decorator_list", ())
    pending = [n for n in ast.iter_child_nodes(scope) if n not in decorators]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bindings[node.name] = None
            pending.extend(node.decorator_list)
            nested.append(node)
            continue
        if isinstance(
            node,
            ast.Lambda | ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
        ):
            nested.append(node)
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            for item in node.names:
                local = item.asname or item.name.split(".")[0]
                if isinstance(node, ast.ImportFrom):
                    path = None if node.level else f"{node.module}.{item.name}"
                    if equivalents:
                        path = equivalents.get(path, path)
                else:
                    path = item.name if item.asname else local
                if bindings.setdefault(local, path) != path:
                    bindings[local] = None
        elif isinstance(node, ast.arg):
            bindings[node.arg] = None
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bindings[node.id] = None
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bindings[node.name] = None
        elif node in calls:
            candidates.append(node)
        pending.extend(ast.iter_child_nodes(node))

    visible = (outer or {}) | bindings
    for call in candidates:
        target = call.func if isinstance(call, ast.Call) else call
        first, dot, rest = dotted(target).partition(".")
        if visible.get(first):
            yield call, visible[first] + dot + rest
    for child in nested:
        yield from imported_calls(child, calls, visible, equivalents=equivalents)


def _subdag_import(node):
    if isinstance(node, ast.ImportFrom):
        if node.level:
            return False
        if node.module in SUBDAG_MODULES:
            return True
        return node.module == "airflow.operators" and any(
            item.name in {"subdag", "subdag_operator", "SubDagOperator"}
            for item in node.names
        )
    return isinstance(node, ast.Import) and any(
        item.name in SUBDAG_MODULES for item in node.names
    )


def legacy_hits(tree):
    """Flag a removed import once, even if several tasks use the operator."""
    top = set(tree.body)
    calls = {}
    for node in ast.walk(tree):
        if _subdag_import(node):
            yield node.lineno, "subdag-import" if node in top else "subdag-review"
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == "provide_context":
                    calls[node] = keyword.lineno
    if not calls:
        return

    # A version branch or a fallback may intentionally retain an Airflow 2 call.
    guarded = {
        child
        for branch in ast.walk(tree)
        if isinstance(branch, ast.If | ast.IfExp | ast.Try | ast.TryStar)
        for child in ast.walk(branch)
        if child in calls
    }
    for call, name in imported_calls(tree, calls):
        if name in PYTHON_OPERATORS:
            yield (
                calls[call],
                "provide-context-review" if call in guarded else "provide-context",
            )
