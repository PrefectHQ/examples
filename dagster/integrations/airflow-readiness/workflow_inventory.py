"""Recover static DAG IDs and locate direct factory calls without running project code."""

import ast
from collections import Counter, defaultdict
from pathlib import Path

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
                if part.conversion != -1 or part.format_spec:
                    return None
                part = part.value
            if isinstance(part, ast.Call):
                if not (
                    isinstance(part.func, ast.Attribute)
                    and part.func.attr == "lower"
                    and isinstance(part.func.value, ast.Name)
                    and not part.args
                    and not part.keywords
                ):
                    return None
                raw = values.get(part.func.value.id)
                value = raw.lower() if raw is not None else None
            elif isinstance(part, ast.Name | ast.Constant):
                value = _string(part, values)
            else:
                return None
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


def _module_tree(root, path, module, sources):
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
        return None
    try:
        return ast.parse(matches.pop().read_text(encoding="utf-8-sig"))
    except (UnicodeError, SyntaxError):
        return None


def _literals(root, path, module, sources):
    imported = _module_tree(root, path, module, sources)
    if imported is None:
        return {}
    bindings = _single_bindings(imported)
    return {
        name.id: _string(s.value, {})
        for s in imported.body
        if isinstance(name := _target(s), ast.Name) and name.id in bindings
    }


def _constructor_id(tree, name, call):
    """Trace a single direct self.dag_id assignment in a plain local class."""
    if not tree or name not in _single_bindings(tree) or call.args:
        return None
    cls = next(
        (s for s in tree.body if isinstance(s, ast.ClassDef) and s.name == name), None
    )
    if not cls or cls.bases or cls.keywords or cls.decorator_list:
        return None
    methods = [
        s for s in cls.body if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    if any(
        s.name in {"__new__", "__getattribute__", "__setattr__", "dag_id"}
        for s in methods
    ):
        return None
    inits = [s for s in methods if s.name == "__init__"]
    if len(inits) != 1 or inits[0].decorator_list:
        return None
    init = inits[0]
    if not init.args.args or init.args.args[0].arg != "self":
        return None
    params = {p.arg for p in init.args.args[1:] + init.args.kwonlyargs}
    supplied = {k.arg: _string(k.value, {}) for k in call.keywords if k.arg in params}
    if any(k.arg is None for k in call.keywords):
        return None
    # Reject rebinding, conditional or repeated attribute writes and overrides.
    writes = []
    for node in ast.walk(init):
        if (
            isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and not isinstance(_target(node), ast.Subscript)
        ):
            return None  # An alias can overwrite the ID without mentioning self.

        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Store | ast.Del)
            and (node.id in supplied or node.id == "self")
        ):
            return None
        if isinstance(
            node, ast.Return | ast.Yield | ast.YieldFrom | ast.Import | ast.ImportFrom
        ):
            return None
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
        ):
            if node.attr == "dag_id" and not isinstance(node.ctx, ast.Load):
                writes.append(node)
            if node.attr == "__dict__":
                return None
        if isinstance(node, ast.Call) and any(
            isinstance(a, ast.Name) and a.id == "self" for a in ast.walk(node)
        ):
            return None
    if len(writes) == 1:
        for stmt in init.body:
            if _target(stmt) is writes[0]:
                return _string(stmt.value, supplied)
    return None


def _config_id(tree, root, path, sources, line, values):
    """Accept only read-only dictionary keys or an immediately consumed config."""
    stmt = next((s for s in tree.body if s.lineno == line), None)
    arg = _id_expr(_dag_call(stmt))
    if not isinstance(arg, ast.Attribute | ast.Subscript) or not isinstance(
        arg.value, ast.Name
    ):
        return None
    name = arg.value.id
    single = _single_bindings(tree)
    if name not in single:
        return None
    prior = tree.body[: tree.body.index(stmt)]
    for index, assignment in enumerate(prior):
        target = _target(assignment)
        if not isinstance(target, ast.Name) or target.id != name:
            continue
        value = assignment.value
        if isinstance(arg, ast.Subscript) and isinstance(value, ast.Dict):
            key = _string(arg.slice, {})
            keys = [_string(k, {}) for k in value.keys]
            if None in keys or keys.count(key) != 1:
                return None
            reads = {
                s.value
                for s in ast.walk(tree)
                if isinstance(s, ast.Subscript) and isinstance(s.ctx, ast.Load)
            }
            if any(
                isinstance(s, ast.Name)
                and s.id == name
                and s not in reads
                and s is not target
                for s in ast.walk(tree)
            ):
                return None
            return _string(value.values[keys.index(key)], values)
        if not (
            isinstance(arg, ast.Attribute)
            and arg.attr == "dag_id"
            and assignment is prior[-1]
            and isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id in single
        ):
            return None
        cls = value.func.id
        for source in prior[:index]:
            if isinstance(source, ast.ClassDef) and source.name == cls:
                return _constructor_id(tree, cls, value)
            if (
                isinstance(source, ast.ImportFrom)
                and source.module
                and not source.level
            ):
                for alias in source.names:
                    if (alias.asname or alias.name) == cls:
                        module = _module_tree(root, path, source.module, sources)
                        return _constructor_id(module, alias.name, value)
    return None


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
    has_os = False
    for stmt in tree.body:
        if stmt.lineno >= before:
            break
        target = _target(stmt)
        if isinstance(target, ast.Name) and target.id in single:
            known[target.id] = _string(stmt.value, known)
            # Recognize the basename idiom in annotated assignments and names
            # reused inside f-strings. Never execute a path operation from a DAG.
            if (
                has_os
                and isinstance(stmt.value, ast.Call)
                and ast.unparse(stmt.value)
                in {
                    "os.path.basename(__file__).replace('.py', '')",
                    "os.path.basename(__file__).replace('.pyc', '').replace('.py', '')",
                }
                and not any(
                    isinstance(n, ast.Name)
                    and n.id == "__file__"
                    and not isinstance(n.ctx, ast.Load)
                    for n in ast.walk(tree)
                )
            ):
                known[target.id] = path.name.replace(".pyc", "").replace(".py", "")
        if isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module:
            package = stmt.module
            literals = _literals(root, path, package, sources)
        elif isinstance(stmt, ast.Import):
            package, literals = "", {}
            if "os" in single and any(
                a.name == "os" and not a.asname for a in stmt.names
            ):
                has_os = True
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
            # A decorator in a runtime loop can register a different ID
            # for each config. Its Python function name is not a fallback ID.
            return node.name == unit["dag_id"]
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


def _loop_items(tree, loop):
    # After the context block only allow unconditional task declarations
    # bound to that DAG, and dependency edges between them.
    for stmt in loop.body[1:]:
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.BinOp)
            and isinstance(stmt.value.op, ast.LShift | ast.RShift)
        ):
            continue
        owner = loop.body[0].items[0].optional_vars
        if not (
            isinstance(owner, ast.Name)
            and isinstance(_target(stmt), ast.Name)
            and isinstance(stmt.value, ast.Call)
            and any(
                k.arg == "dag"
                and isinstance(k.value, ast.Name)
                and k.value.id == owner.id
                for k in stmt.value.keywords
            )
        ):
            return []
    if isinstance(loop.iter, ast.List | ast.Tuple):
        return loop.iter.elts
    if not isinstance(loop.iter, ast.Name):
        return []
    # A named list can be changed through an alias or a method. Accept
    # only one assignment followed by exactly one use, as the iterable.
    name = loop.iter.id
    if name not in _single_bindings(tree) or any(
        isinstance(n, ast.Name)
        and n.id == name
        and isinstance(n.ctx, ast.Load)
        and n is not loop.iter
        for n in ast.walk(tree)
    ):
        return []
    for stmt in tree.body:
        if stmt is loop:
            break
        target = _target(stmt)
        if (
            isinstance(target, ast.Name)
            and target.id == name
            and isinstance(stmt.value, ast.List | ast.Tuple)
        ):
            return stmt.value.elts
    return []


def _resolve(tree, line, values):
    for stmt in tree.body:
        if stmt.lineno == line:
            return [_string(_id_expr(_dag_call(stmt)), values)]
        if not (
            isinstance(stmt, ast.For)
            and isinstance(stmt.target, ast.Name)
            and stmt.body[0].lineno == line
            and isinstance(stmt.body[0], ast.With)
            and len(stmt.body[0].items) == 1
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
                for child in stmt.body
                for node in ast.walk(child)
            )
        ):
            continue
        arg = _id_expr(_dag_call(stmt.body[0]))
        ids = [
            _string(arg, {**values, stmt.target.id: _string(item, {})})
            for item in _loop_items(tree, stmt)
        ]
        if len(set(ids)) == len(ids):
            return ids
    return []


def resolve_ids(root, sources, manifest):
    """Relabel each recovered DAG and its tasks together before handing them to the planner."""
    units = manifest["units"]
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
            if ids == [None]:
                ids = [_config_id(tree, root, path, paths, unit["line"], values)]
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
