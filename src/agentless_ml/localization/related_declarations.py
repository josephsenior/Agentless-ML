"""Resolve direct Go embeddings for bounded, read-only repair context."""

from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePosixPath

from agentless_ml.adapters.languages import get_language_adapter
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
            if path in sources:
                continue
            if path not in source_cache:
                source = read_source(path)
                source_cache[path] = (_go_source(path, source)[0], source.splitlines())
            source_package, lines = source_cache[path]
            if source_package != package:
                continue
            start, end = symbol.start_line, symbol.end_line
            body = "\n".join(lines[start - 1:end]) if end - start < 25 else symbol.signature
            excerpt = f"### {path} (lines {start}–{end})\n{body}"
            if len(excerpt) + 2 <= remaining:
                excerpts.append(excerpt)
                remaining -= len(excerpt) + 2
    return "\n\n".join(excerpts)
