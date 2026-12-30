"""Recover static DAG IDs and locate direct factory calls without running project code."""

import ast
from collections import Counter, defaultdict
from pathlib import Path

from legacy_checks import imported_calls
from runtime_checks import _body


def _string(node, values):
    """String literals and unformatted substitutions only. Never evaluate an expression."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return values.get(node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return values.get((node.value.id, node.attr))
    if isinstance(node, ast.JoinedStr):
        text = ""
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                if (
                    part.conversion != -1
                    or part.format_spec
                    or not isinstance(part.value, ast.Name)
                ):
                    return None
                part = part.value
            value = _string(part, values)
            if value is None or len(text) + len(value) > 250:
                return None
            text += value
        return text


def _single_bindings(tree):
    """Exclude conditional reassignments, shadowed imports and ambiguous names."""
    names = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            names[node.id] += 1
        elif isinstance(node, ast.alias):
            if node.name == "*":
                return set()
            names[node.asname or node.name.split(".")[0]] += 1
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names[node.name] += 1
    return {key for key, count in names.items() if count == 1}


def _target(stmt):
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        return stmt.targets[0]
    if isinstance(stmt, ast.AnnAssign):
        return stmt.target


def _literals(root, path, module, sources):
    roots = {root, path.parent}
    roots.update(p for p in path.parents if p.name == "dags" and p.is_relative_to(root))
    source = Path(*module.split("."))
    matches = sources.intersection(
        candidate
        for base in roots
        for candidate in (
            base / source.with_suffix(".py"),
            base / source / "__init__.py",
        )
    )
    if len(matches) != 1 or path in matches:
        return {}
    try:
        imported = ast.parse(matches.pop().read_text(encoding="utf-8-sig"))
    except (UnicodeError, SyntaxError):
        return {}
    bindings = _single_bindings(imported)
    return {
        name.id: _string(s.value, {})
        for s in imported.body
        if isinstance(name := _target(s), ast.Name) and name.id in bindings
    }


def _values(tree, root, path, sources, before):
    known = {}
    single = _single_bindings(tree)
    # A module can be patched through attributes, aliases or setattr. Only
    # accept an imported name if every use is an attribute read.
    reads = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.value, ast.Name)
    }
    modules = {n.id for n in reads} - {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n not in reads
    }
    for stmt in tree.body:
        if stmt.lineno >= before:
            break
        target = _target(stmt)
        if isinstance(target, ast.Name) and target.id in single:
            known[target.id] = _string(stmt.value, known)
        if isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module:
            package = stmt.module
            literals = _literals(root, path, package, sources)
        elif isinstance(stmt, ast.Import):
            package, literals = "", {}
        else:
            continue
        for alias in stmt.names:
            name = alias.asname or alias.name
            if name not in single:
                continue
            if alias.name in literals:
                known[name] = literals[alias.name]
            elif name in modules:
                module = f"{package}.{alias.name}" if package else alias.name
                attrs = _literals(root, path, module, sources)
                known.update({(name, attr): value for attr, value in attrs.items()})
    return known


def _dag_call(stmt):
    if isinstance(stmt, ast.With) and len(stmt.items) == 1:
        return stmt.items[0].context_expr
    if isinstance(stmt, ast.Assign):
        return stmt.value
    if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
        for deco in stmt.decorator_list:
            if isinstance(deco, ast.Call) and ast.unparse(deco.func) in {
                "dag",
                "airflow.decorators.dag",
                "airflow.sdk.dag",
            }:
                return deco


def _id_expr(call):
    if isinstance(call, ast.Call):
        return next(
            (k.value for k in call.keywords if k.arg == "dag_id"),
            call.args[0] if call.args else None,
        )


def _fallback_id(tree, unit):
    # The skill can substitute "as dag" or the decorated function name for
    # an explicit ID. Decorators can also take a literal positional ID.
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) != unit["line"]:
            continue
        arg = _id_expr(_dag_call(node))
        if arg is None:
            continue
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if isinstance(arg, ast.Constant) and (
                not isinstance(arg.value, str) or arg.value == unit["dag_id"]
            ):
                return False
            return node in tree.body and node.name == unit["dag_id"]
        if isinstance(arg, ast.Constant):
            continue
        name = (
            node.items[0].optional_vars if isinstance(node, ast.With) else _target(node)
        )
        if isinstance(name, ast.Name) and name.id == unit["dag_id"]:
            return True
        if unit["dag_id"].startswith("dag@"):
            return True
    return False


def _resolve(tree, line, values):
    for stmt in tree.body:
        if stmt.lineno == line:
            return [_string(_id_expr(_dag_call(stmt)), values)]
        if not (
            isinstance(stmt, ast.For)
            and isinstance(stmt.target, ast.Name)
            and isinstance(stmt.iter, ast.Tuple | ast.List)
            and len(stmt.body) == 1
            and stmt.body[0].lineno == line
            and isinstance(stmt.body[0], ast.With)
            and not any(
                isinstance(
                    node,
                    ast.Break
                    | ast.Continue
                    | ast.If
                    | ast.IfExp
                    | ast.Match
                    | ast.For
                    | ast.While
                    | ast.Try
                    | ast.comprehension
                    | ast.BoolOp,
                )
                for node in ast.walk(stmt.body[0])
            )
        ):
            continue
        arg = _id_expr(_dag_call(stmt.body[0]))
        ids = [
            _string(arg, {**values, stmt.target.id: _string(item, {})})
            for item in stmt.iter.elts
        ]
        if len(set(ids)) == len(ids):
            return ids
    return []


def dagster_assets(tree):
    """Identify Dagster definitions by import, even alongside real Airflow assets."""
    decorators = {
        decorator: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        for decorator in node.decorator_list
    }
    if decorators:
        for decorator, name in imported_calls(tree, decorators):
            if name == "dagster.asset":
                yield decorators[decorator]


def _airflow_units(root, units):
    """The pinned skill treats any @asset in a file mentioning airflow as a DAG.

    It emits both a DAG and a task at the function definition. Match that
    pair by location before grouping by ID, since a real DAG can share the ID.
    """
    candidates = defaultdict(set)
    for unit in units:
        if unit.get("operator") == "@asset":
            candidates[unit["file"]].add(unit["line"])

    excluded = set()
    for rel, lines in candidates.items():
        try:
            tree = ast.parse((root / rel).read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeError):
            continue  # The scanner reports the file as incomplete.
        for node in dagster_assets(tree):
            if node.lineno in lines:
                excluded.add((rel, node.lineno))
    if not excluded:
        return units
    return [
        unit
        for unit in units
        if unit["kind"] not in {"dag", "task"}
        or (unit["file"], unit["line"]) not in excluded
    ]


def resolve_ids(root, sources, manifest):
    """Relabel each recovered DAG and its tasks together before handing them to the planner."""
    units = _airflow_units(root, manifest["units"])
    counts = Counter((u["file"], u["dag_id"]) for u in units if u["kind"] == "dag")
    resolved = {}
    paths = set(sources)
    candidates = defaultdict(list)
    for unit in units:
        if unit["kind"] == "dag" and not unit.get("factory"):
            candidates[unit["file"]].append(unit)
    for rel, dags in candidates.items():
        path = root / rel
        if path not in paths:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeError):
            continue
        for unit in dags:
            key = (rel, unit["dag_id"])
            if not unit.get("dynamic_dag_id") and not _fallback_id(tree, unit):
                continue
            resolved[key] = []
            if counts[key] != 1:
                continue
            values = _values(tree, root, path, paths, unit["line"])
            ids = _resolve(tree, unit["line"], values)
            if ids and all(name and "PLACEHOLDER" not in name for name in ids):
                resolved[key] = ids
    # Deployment templates can repeat the same literal placeholder in dozens
    # of files. Don't treat their IDs or linked tasks as one workflow.
    frequency = Counter(name for names in resolved.values() for name in names)
    expanded = []
    for unit in units:
        if unit["kind"] not in {"dag", "task"}:
            expanded.append(unit)
            continue
        key = unit["file"], unit["dag_id"]
        ids = resolved.get(key, [])
        if not ids or any(frequency[name] > 1 for name in ids):
            if key in resolved and unit["kind"] == "dag":
                unit = {**unit, "dynamic_dag_id": True}
            expanded.append(unit)
            continue
        for key in ids:
            resolved_unit = {**unit, "dag_id": key}
            if unit["kind"] == "dag":
                resolved_unit.update(dynamic_dag_id=False)
            expanded.append(resolved_unit)
    return {**manifest, "units": expanded}


def planning_manifest(manifest, definitions, classify):
    """The planner groups by ID alone. Keep unresolved builders' tasks out."""
    owners = {(path, d["dag_id"]) for path, group in definitions.items() for d in group}
    units = []
    for unit in manifest["units"]:
        if (
            unit["kind"] in {"task", "dag"}
            and (unit["file"], unit["dag_id"]) not in owners
        ):
            continue
        if unit["kind"] == "dag":
            # The skill may have aggregated classes under a formerly shared
            # expression. Recompute the DAG class and let the planner add tasks.
            unit = {**unit, "task_classes": {}}
            unit["classification"], _ = classify(unit)
        units.append(unit)
    return {**manifest, "units": units}


def _returned_id(function, stmt, call):
    """Require one named DAG returned unchanged, with a literal or forwarded ID."""
    target = (
        stmt.items[0].optional_vars if isinstance(stmt, ast.With) else _target(stmt)
    )
    if not isinstance(target, ast.Name) or function.decorator_list:
        return None
    body = list(_body(function))
    returns = [node.value for node in body if isinstance(node, ast.Return)]
    if not returns or any(
        not isinstance(v, ast.Name) or v.id != target.id for v in returns
    ):
        return None
    writes = Counter(
        n.id for n in body if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    )
    if writes[target.id] != 1 or any(
        isinstance(n, ast.Attribute)
        and n.attr == "dag_id"
        and isinstance(n.ctx, ast.Store)
        for n in body
    ):
        return None
    arg = _id_expr(_dag_call(stmt))
    if isinstance(arg, ast.Name) and not writes[arg.id]:
        params = function.args.args + function.args.kwonlyargs
        if arg.id in {p.arg for p in params}:
            return next(
                (_string(k.value, {}) for k in call.keywords if k.arg == arg.id), None
            )
    return _string(arg, {})


def _builders(tree, unit):
    for owner in [tree, *(s for s in tree.body if isinstance(s, ast.ClassDef))]:
        for fn in owner.body:
            if not isinstance(fn, ast.FunctionDef) or fn.name != unit["factory"]:
                continue
            for stmt in fn.body:
                if stmt.lineno == unit["line"] and isinstance(
                    _dag_call(stmt), ast.Call
                ):
                    yield owner.name if owner is not tree else None, fn, stmt


def factory_calls(root, sources, manifest):
    """The skill matches by short name. Require an actual module or class binding."""
    calls = defaultdict(set)
    definitions = defaultdict(list)
    for unit in manifest["units"]:
        if unit["kind"] == "factory_call":
            calls[unit["file"]].add(unit["line"])
        elif unit["kind"] == "dag" and unit.get("factory"):
            definitions[unit["file"]].append(unit)
    if not calls:
        return []
    paths = set(sources)
    by_name = defaultdict(list)
    for path in paths:
        by_name[path.name].append(path.relative_to(root))
    modules = {}
    for rel in calls.keys() | definitions.keys():
        path = root / rel
        if path in paths:
            try:
                modules[rel] = ast.parse(path.read_text(encoding="utf-8-sig"))
            except (SyntaxError, UnicodeError):
                continue

    builders = defaultdict(list)
    for rel, units in definitions.items():
        if rel in modules:
            for unit in units:
                for cls, fn, stmt in _builders(modules[rel], unit):
                    builders[rel, cls, fn.name].append((fn, stmt))

    found = []
    for rel, lines in calls.items():
        if rel not in modules:
            continue
        tree = modules[rel]
        single = _single_bindings(tree)
        imported = {}
        instances = {}
        for stmt in tree.body:
            if isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module:
                suffix = Path(*stmt.module.split(".")).with_suffix(".py")
                matches = [
                    f
                    for f in by_name[suffix.name]
                    if f.parts[-len(suffix.parts) :] == suffix.parts
                ]
                if len(matches) == 1:
                    for alias in stmt.names:
                        imported[alias.asname or alias.name] = (
                            str(matches[0]),
                            alias.name,
                        )
            if not isinstance(stmt, ast.Expr | ast.Assign | ast.AnnAssign):
                continue
            call = stmt.value
            if not isinstance(call, ast.Call):
                continue
            if isinstance(call.func, ast.Name) and call.func.id in single:
                name = call.func.id
                module, factory = imported.get(name, (rel, name))
                target = _target(stmt)
                if isinstance(target, ast.Name) and target.id in single:
                    instances[target.id] = (module, factory)
                key = (module, None, factory)
            elif isinstance(call.func, ast.Attribute):
                obj = call.func.value
                if isinstance(obj, ast.Name) and obj.id in instances:
                    instance = instances[obj.id]
                elif (
                    isinstance(obj, ast.Call)
                    and isinstance(obj.func, ast.Name)
                    and obj.func.id in single
                ):
                    name = obj.func.id
                    instance = imported.get(name, (rel, name))
                else:
                    continue
                key = (*instance, call.func.attr)
            else:
                continue
            if call.lineno not in lines or len(builders[key]) != 1:
                continue
            fn, node = builders[key][0]
            found.append(
                {
                    "file": rel,
                    "line": call.lineno,
                    "factory": fn.name,
                    "factory_file": key[0],
                    "factory_line": node.lineno,
                    "dag_id": _returned_id(fn, node, call),
                }
            )
    return sorted(found, key=lambda row: (row["file"], row["line"]))
