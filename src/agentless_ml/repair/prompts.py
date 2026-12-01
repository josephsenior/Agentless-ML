"""Repair prompts with an explicit Agentless v1.5 compatibility boundary."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agentless_ml.adapters.languages import get_language_adapter

_RELEVANT_FILE_INSTRUCTION = """
Below are some code segments, each from a relevant file. One or more of these files may contain bugs.
"""

_SEARCH_REPLACE_PROMPT = """
We are currently solving the following issue within our repository. Here is the issue text:
--- BEGIN ISSUE ---
{problem_statement}
--- END ISSUE ---

{repair_relevant_file_instruction}
--- BEGIN FILE ---
```
{content}
```
--- END FILE ---{edit_scope}{constructor_guidance}{reference_section}

Please first localize the bug based on the issue statement, and then generate *SEARCH/REPLACE* edits to fix the issue.

Every *SEARCH/REPLACE* edit must use this format:
1. The file path
2. The start of search block: <<<<<<< SEARCH
3. A contiguous chunk of lines to search for in the existing source code
4. The dividing line: =======
5. The lines to replace into the source code
6. The end of the replace block: >>>>>>> REPLACE

{file_creation_instruction}

{file_operation_instruction}

Here is an example:

```{language}
### {example_path}
{search_marker}
{example_search}
{divider_marker}
{example_replace}
{replace_marker}
```

Please note that the *SEARCH/REPLACE* edit REQUIRES PROPER INDENTATION. If you would like to add the line '{indented_line}', you must fully write that out, with all those spaces before the code!
Wrap the *SEARCH/REPLACE* edit in blocks ```{language}...```.
"""


# Not in Agentless v1.5.0: its repair post-processing cannot create files, and
# this workflow can. Everything else in the Python prompt is the published text.
FILE_CREATION_INSTRUCTION = (
    "To create a new file, write the new file's path and leave the SEARCH block "
    "empty (nothing between the search line and the dividing line); the replace "
    "block is then the whole content of the new file."
)

FILE_OPERATION_INSTRUCTION = (
    "To delete an existing selected file entirely, write '### path' followed by "
    "'DELETE FILE' on its own line. To rename an existing selected file, write "
    "'### old/path' followed by 'RENAME FILE TO new/path' on its own line. "
    "The destination must not already exist. These operations affect the whole "
    "file, even when only a segment is shown. A rename preserves contents and "
    "permissions; subsequent SEARCH/REPLACE edits may use the new path and the "
    "same localized lines. Use at most one delete or rename per existing file. "
    "An empty REPLACE block removes text, not the file. Put file operations "
    "inside the same fenced blocks as other edits."
)


def build_repair_prompt(
    problem_statement: str,
    selected_context: str,
    *,
    language: str = "python",
    mixed_languages: bool = False,
    reference_declarations: str = "",
    editable_intervals: Mapping[str, Sequence[tuple[int, int]]] | None = None,
    constructor_references: bool = False,
) -> str:
    """Build the fixed repair-stage prompt.

    Python output is the v1.5.0 ``--cot --diff_format`` template plus the file
    creation and deletion/rename instructions, plus writable-range guidance
    when the controller supplies edit-line intervals. Each language supplies
    its own example edit.
    """
    if not problem_statement.strip():
        raise ValueError("problem_statement must not be empty")
    if not selected_context.strip():
        raise ValueError("selected_context must not be empty")
    adapter = get_language_adapter(language)
    example = adapter.prompts.repair_example
    template = _SEARCH_REPLACE_PROMPT
    if mixed_languages:
        template = template.replace(
            "Wrap the *SEARCH/REPLACE* edit in blocks ```{language}...```.",
            "Wrap edits in fenced blocks. Use each file's language for its code.",
        )
    edit_scope = ""
    if editable_intervals is not None:
        ranges = "\n".join(
            f"- {path}: " + ", ".join(f"{start}-{end}" for start, end in spans)
            for path, spans in editable_intervals.items()
        )
        edit_scope = (
            "\n\nWritable ranges in the original source (inclusive):\n"
            f"{ranges}\n"
            "For an existing-file text edit, copy SEARCH verbatim from the editable "
            "source above, preserving comments, whitespace, and indentation. Every "
            "line of a SEARCH block must fit in one writable range. Never copy an omitted "
            "line marker into SEARCH. For an insertion, "
            "copy a nearby existing anchor within that range and put the new text "
            "in REPLACE. Use read-only excerpts to understand behavior. "
            "Put new or rewritten text only in REPLACE. If a later edit overlaps an "
            "earlier edit in the same response, match the source as changed by that edit."
        )
    return template.format(
        problem_statement=problem_statement,
        repair_relevant_file_instruction=_RELEVANT_FILE_INSTRUCTION,
        file_creation_instruction=FILE_CREATION_INSTRUCTION,
        file_operation_instruction=FILE_OPERATION_INSTRUCTION,
        content=selected_context.rstrip(),
        edit_scope=edit_scope,
        constructor_guidance=(
            "\n\nWhen instantiating a referenced class, check its constructor arguments. "
            "Use an existing factory shown below when it supplies the required arguments."
            if constructor_references else ""
        ),
        reference_section=(
            "\n\nThe following source excerpts are read-only reference material. They do not "
            "grant permission to edit additional files or lines.\n"
            "--- BEGIN REFERENCE ---\n"
            f"{reference_declarations}\n"
            "--- END REFERENCE ---"
            if reference_declarations else ""
        ),
        language=adapter.language,
        example_path=example.path,
        example_search=example.search,
        example_replace=example.replace,
        indented_line=example.indented_line,
        search_marker="<" * 7 + " SEARCH",
        divider_marker="=" * 7,
        replace_marker=">" * 7 + " REPLACE",
    ).strip()
