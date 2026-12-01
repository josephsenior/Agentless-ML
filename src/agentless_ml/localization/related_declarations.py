"""Resolve source relationships for bounded, read-only repair context."""

import ast
import re
import symtable
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePosixPath

from agentless_ml.adapters.languages import get_language_adapter
from agentless_ml.localization.source_index import python_from_module, python_module_name
from agentless_ml.schemas import FileNode
from agentless_ml.structure.engine import parse


def _go_source(path: str, source: str):
    _, _, root = parse(get_language_adapter("go").spec, path, source)
    package = next(node for node in root.named_children if node.type == "package_clause")
    name = next(node for node in package.named_children if node.type == "package_identifier")
    return name.text, root


def render_related_declarations(
    sources: Mapping[str, str],
    edit_intervals: Mapping[str, Sequence[tuple[int, int]]],
    go_files: Sequence[FileNode],
    read_source: Callable[[str], str],
) -> str:
    """Follow unique, unqualified embedded types within the same Go package."""
    go_edits = [path for path in edit_intervals if path.endswith(".go")]
    if not go_edits:
        return ""

    entries = []
    seen = set()
    remaining = 4_000
    for path in go_edits:
        package, root = _go_source(path, sources[path])
        directory = PurePosixPath(path).parent
        package_files = [file for file in go_files if PurePosixPath(file.path).parent == directory]
        for declaration in root.named_children:
            if declaration.type != "type_declaration":
                continue
            for spec in declaration.named_children:
                go_type = spec.child_by_field_name("type")
                if go_type is None or go_type.type != "struct_type":
                    continue
                fields = next(
                    node for node in go_type.named_children if node.type == "field_declaration_list"
                )
                for field in fields.named_children:
                    target = field.child_by_field_name("type")
                    line = field.start_point.row + 1
                    if (
                        target is None
                        or field.child_by_field_name("name") is not None
                        or not any(start <= line <= end for start, end in edit_intervals[path])
                    ):
                        continue
                    if target.type == "generic_type":
                        target = target.child_by_field_name("type")
                    if target is not None and target.type == "type_identifier":
                        reference = (directory, package, target.text.decode("utf-8"))
                        if reference not in seen:
                            seen.add(reference)
                            entries.append((reference, package_files))

    excerpts = []
    source_cache = {}
    for (_, package, name), package_files in entries:
        definitions = [
            (file.path, symbol) for file in package_files for symbol in file.symbols
            if symbol.name == name and symbol.kind in {"struct", "type", "interface"}
        ]
        if len(definitions) != 1:
            continue
        definition_path, _ = definitions[0]
        if definition_path not in source_cache:
            source = sources[definition_path] if definition_path in sources else read_source(definition_path)
            source_cache[definition_path] = (_go_source(definition_path, source)[0], source.splitlines())
        if source_cache[definition_path][0] != package:
            continue
        methods = (
            (file.path, symbol) for file in package_files for symbol in file.symbols
            if symbol.kind == "method" and symbol.qualified_name.startswith(name + ".")
        )
        related = [*definitions, *methods]
        for path, symbol in related:
            start, end = symbol.start_line, symbol.end_line
            if any(first <= start and end <= last for first, last in edit_intervals.get(path, ())):
                continue
            if path not in source_cache:
                source = sources[path] if path in sources else read_source(path)
                source_cache[path] = (_go_source(path, source)[0], source.splitlines())
            source_package, lines = source_cache[path]
            if source_package != package:
                continue
            body = "\n".join(lines[start - 1:end]) if end - start < 25 else symbol.signature
            excerpt = f"### {path} (lines {start}–{end})\n{body}"
            if len(excerpt) + 2 <= remaining:
                excerpts.append(excerpt)
                remaining -= len(excerpt) + 2
    return "\n\n".join(excerpts)


def _visible_exports(tree: ast.Module, spans: Sequence[tuple[int, int]]) -> list[str]:
    assignments = [
        statement.value
        for statement in tree.body
        if isinstance(statement, (ast.Assign, ast.AnnAssign))
        and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in (
                statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            )
        )
    ]
    if len(assignments) != 1 or not isinstance(assignments[0], (ast.List, ast.Tuple)):
        return []
    return list(dict.fromkeys(
        entry.value for entry in assignments[0].elts
        if isinstance(entry, ast.Constant) and isinstance(entry.value, str)
        and any(start <= entry.lineno <= end for start, end in spans)
    ))


def _module_imports(tree: ast.Module):
    """Find imports that can bind names in the module, including conditional imports."""
    pending = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))


def _direct_python_imports(tree, scope):
    import_counts = Counter(
        alias.asname or alias.name.split(".", 1)[0]
        for statement in _module_imports(tree)
        for alias in statement.names
    )
    if import_counts["*"]:
        return {}
    return {
        name: (statement, alias)
        for statement in tree.body if isinstance(statement, ast.ImportFrom)
        for alias in statement.names
        if (name := alias.asname or alias.name) != "*"
        and import_counts[name] == 1 and not scope.lookup(name).is_assigned()
    }


def render_python_export_declarations(
    sources: Mapping[str, str],
    edit_intervals: Mapping[str, Sequence[tuple[int, int]]],
    python_files: Sequence[FileNode],
) -> str:
    """Show the origins of visible literal exports backed by explicit local imports."""
    initializers = [path for path in edit_intervals if PurePosixPath(path).name == "__init__.py"]
    if not initializers:
        return ""

    modules: dict[str, list[FileNode]] = {}
    for file in python_files:
        modules.setdefault(python_module_name(file.path), []).append(file)

    excerpts = []
    remaining = 4_000
    for path in initializers:
        source = sources[path]
        try:
            tree = ast.parse(source, filename=path)
            scope = symtable.symtable(source, path, "exec")
        except SyntaxError:
            continue
        names = _visible_exports(tree, edit_intervals[path])
        bindings = _direct_python_imports(tree, scope)
        for name in names:
            if name not in bindings:
                continue
            statement, alias = bindings[name]
            module = python_from_module(path, statement)
            targets = modules.get(module, ()) if module else ()
            if len(targets) != 1 or targets[0].path == path:
                continue
            target = targets[0]
            definitions = [symbol for symbol in target.symbols if symbol.qualified_name == alias.name]
            if len(definitions) != 1:
                continue
            symbol = definitions[0]
            origin = "." * statement.level + (statement.module or "")
            imported = alias.name if alias.asname is None else f"{alias.name} as {alias.asname}"
            excerpt = (
                f"### {target.path} (line {symbol.start_line})\n"
                f"Re-export in {path} (line {statement.lineno}): from {origin} import {imported}\n"
                f"{symbol.signature}"
            )
            if len(excerpt) + 2 <= remaining:
                excerpts.append(excerpt)
                remaining -= len(excerpt) + 2

    return "\n\n".join(excerpts)


def render_python_constructor_declarations(
    problem_statement: str,
    python_files: Sequence[FileNode],
    sources: Mapping[str, str],
) -> str:
    """Find named Python constructors and statically linked direct factories."""
    names = tuple(dict.fromkeys(re.findall(r"\b[^\W\d]\w*\b", problem_statement)))
    definitions: dict[str, list[str]] = {}
    for file in python_files:
        for symbol in file.symbols:
            if symbol.kind == "class":
                definitions.setdefault(symbol.name, []).append(file.path)
    targets = {
        name: definitions[name][0]
        for name in names if len(definitions.get(name, ())) == 1
    }
    files_by_path = {file.path: file for file in python_files}
    targets = dict([
        (name, path) for name, path in targets.items()
        if sum(symbol.qualified_name == name for symbol in files_by_path[path].symbols) == 1
    ][:8])
    if not targets:
        return ""

    constructors: dict[str, str] = {}
    factories: dict[str, list[str]] = {name: [] for name in targets}
    modules = Counter(python_module_name(file.path) for file in python_files)
    class_name = re.compile(r"\b(?:" + "|".join(map(re.escape, targets)) + r")\b")
    for file in python_files:
        source = sources[file.path]
        if not class_name.search(source):
            continue
        try:
            tree = ast.parse(source, filename=file.path)
            scope = symtable.symtable(source, file.path, "exec")
        except SyntaxError:
            continue
        imports = _direct_python_imports(tree, scope)
        local_targets = {name: name for name, path in targets.items() if path == file.path}
        for local, (statement, alias) in imports.items():
            if alias.name not in targets:
                continue
            module = python_from_module(file.path, statement)
            if modules[module] == 1 and module == python_module_name(targets[alias.name]):
                local_targets[local] = alias.name

        for node in tree.body:
            if isinstance(node, ast.ClassDef) and targets.get(node.name) == file.path:
                methods = [
                    method for method in node.body
                    if isinstance(method, ast.FunctionDef) and method.name == "__init__"
                ]
                if len(methods) == 1:
                    method = methods[0]
                    constructors[node.name] = (
                        f"### {file.path} (line {method.lineno})\n"
                        f"{node.name} constructor: def __init__({ast.unparse(method.args)})"
                    )
            if (
                not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                or node.name.startswith("_")
                or not isinstance(last := node.body[-1], ast.Return)
                or not isinstance(call := last.value, ast.Call)
                or not isinstance(call.func, ast.Name)
                or call.func.id not in local_targets
            ):
                continue
            name = local_targets[call.func.id]
            function_scope = next((
                child for child in scope.get_children()
                if child.get_name() == node.name and child.get_lineno() == node.lineno
            ), None)
            if (
                function_scope is None
                or call.func.id not in function_scope.get_identifiers()
                or not function_scope.lookup(call.func.id).is_global()
                or len(factories[name]) >= 2
            ):
                continue
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            factories[name].append(
                f"### {file.path} (lines {node.lineno}–{last.lineno})\n"
                f"Factory for {name}: {prefix} {node.name}({ast.unparse(node.args)})\n"
                f"    {ast.unparse(last)}"
            )

    excerpts = []
    remaining = 4_000
    for name in targets:
        for excerpt in (constructors.get(name), *factories[name]):
            if excerpt and len(excerpt) + 2 <= remaining:
                excerpts.append(excerpt)
                remaining -= len(excerpt) + 2
    return "\n\n".join(excerpts)
