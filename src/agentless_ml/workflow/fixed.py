"""Fixed recorded localization, repair, validation and selection across languages."""

from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

import tiktoken

from agentless_ml.adapters.languages import source_adapter
from agentless_ml.localization import (
    construct_selected_context,
    extract_code_blocks,
    parse_file_locations,
    parse_locations_for_files,
    render_file_localization_prompt,
    render_symbol_localization_prompt,
)
from agentless_ml.localization.context import render_project_tree
from agentless_ml.localization.related_declarations import (
    render_python_constructor_declarations,
    render_python_export_declarations,
    render_related_declarations,
)
from agentless_ml.localization.source_index import build_declaration_index, walk_symbols
from agentless_ml.localization.locations import (
    DEFAULT_MAXIMUM_FILES,
    render_omitted_source_context,
    render_reference_declarations,
)
from agentless_ml.localization.edit import (
    parse_edit_locations,
    render_edit_localization_prompt,
)
from agentless_ml.repair import (
    EditApplicationError,
    EditParseError,
    apply_search_replace_edits,
    build_patch_candidate,
    build_repair_prompt,
    build_unified_diff,
    parse_search_replace_edits,
    select_candidate,
)
from agentless_ml.schemas import (
    FinalPrediction,
    PatchCandidate,
    RunRecord,
    TaskSpec,
    ValidationKind,
    ValidationStatus,
)
from agentless_ml.validation import (
    DockerTestRunner,
    PublicTestCommand,
    RegressionTest,
    validate_candidate,
)
from agentless_ml.validation.regression import (
    RegressionBaseline,
    parse_regression_exclusions,
    regression_baseline_ids,
    render_regression_selection_prompt,
    select_regression_commands,
)
from agentless_ml.validation.reproduction import (
    ReproductionSpec,
    parse_reproduction_source,
    render_reproduction_prompt,
    reproduction_file,
    select_reproduction_source,
)
from agentless_ml.workspace import LocalGitWorkspaceProvider
from agentless_ml.validation.reproduction_evidence import check_reproduction_result
from agentless_ml.validation.summary import build_validation_summary


class WorkflowError(RuntimeError):
    """A recorded fixed trajectory cannot produce an auditable prediction."""


@dataclass(frozen=True, slots=True)
class RecordedEditSample:
    edit_localization: str
    repairs: tuple[str, ...]

    def __post_init__(self):
        if not self.edit_localization.strip():
            raise ValueError("edit localization response must not be empty")
        if not self.repairs or any(not response.strip() for response in self.repairs):
            raise ValueError("each edit sample needs nonempty repair responses")


@dataclass(frozen=True, slots=True)
class RecordedStageResponses:
    file_localization: str
    symbol_localization: str
    repairs: tuple[str, ...] = ()
    source: str = "recorded"
    edit_localization: str | None = None
    edit_samples: tuple[RecordedEditSample, ...] = ()
    regression_exclusions: str | None = None
    reproduction_test: str | None = None
    reproduction_samples: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.file_localization.strip() or not self.symbol_localization.strip():
            raise ValueError("localization responses must not be empty")
        if self.reproduction_samples and self.reproduction_test is not None:
            raise ValueError("do not mix reproduction_samples with reproduction_test")
        if self.edit_samples and (self.repairs or self.edit_localization is not None):
            raise ValueError(
                "edit_samples cannot be mixed with legacy repair/edit fields"
            )
        if not self.edit_samples and (
            not self.repairs or any(not response.strip() for response in self.repairs)
        ):
            raise ValueError("at least one nonempty repair response is required")
        if not self.source.strip():
            raise ValueError("response source must not be empty")
        if self.edit_localization is not None and not self.edit_localization.strip():
            raise ValueError("edit localization response must not be empty")


@dataclass(frozen=True, slots=True)
class CandidateAttempt:
    candidate_id: str
    sample_index: int
    status: str
    message: str = ""
    candidate: PatchCandidate | None = None
    localization_rank: int = 0


@dataclass(frozen=True, slots=True)
class WorkflowResult:
    prediction: FinalPrediction
    run: RunRecord
    attempts: tuple[CandidateAttempt, ...]
    selected_files: tuple[str, ...]
    selection_reason: str
    artifact_directory: str


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(child) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(child) for child in value]
    return value


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(_jsonable(value), indent=2) + "\n", encoding="utf-8")


class FixedWorkflowController:
    """Execute the same fixed stages with recorded or requested text responses.

    Live sampling is predetermined. Validation feedback never triggers another
    model request, and the response provider receives only the stage prompt.
    """

    def __init__(
        self,
        *,
        task: TaskSpec,
        source_repository: Path,
        workspace_root: Path,
        artifact_root: Path,
        runner: DockerTestRunner,
        public_commands: tuple[PublicTestCommand, ...],
        implementation_revision: str,
        harness_revision: str,
        model_name: str,
        regression_tests: tuple[RegressionTest, ...] = (),
        reproduction_spec: ReproductionSpec | None = None,
    ):
        if not public_commands and not regression_tests and reproduction_spec is None:
            raise ValueError("public test schedule must not be empty")
        if len({test.test_id for test in regression_tests}) != len(regression_tests):
            raise ValueError("regression test IDs must be unique")
        if regression_tests and any(
            command.kind == ValidationKind.REGRESSION for command in public_commands
        ):
            raise ValueError(
                "use the regression inventory instead of mixing fixed regression commands"
            )
        if any(
            not value.strip()
            for value in (implementation_revision, harness_revision, model_name)
        ):
            raise ValueError(
                "implementation, harness, and model provenance are required"
            )
        if runner.image_reference != task.container_image:
            raise ValueError("runner image reference does not match the task")
        if task.container_digest and runner.image_id != task.container_digest:
            raise ValueError("resolved container image does not match the task digest")
        self.task = task
        self.provider = LocalGitWorkspaceProvider(
            source_repository, task.base_commit, workspace_root
        )
        self.artifact_root = Path(artifact_root).resolve()
        source = self.provider.source_repository
        workspace = self.provider.workspace_root
        if (
            self.artifact_root == source
            or self.artifact_root.is_relative_to(source)
            or source.is_relative_to(self.artifact_root)
            or self.artifact_root == workspace
            or self.artifact_root.is_relative_to(workspace)
            or workspace.is_relative_to(self.artifact_root)
        ):
            raise ValueError("source, workspace, and artifact roots must be separate")
        self.runner = runner
        self.public_commands = public_commands
        self.regression_tests = regression_tests
        self.reproduction_spec = reproduction_spec
        if reproduction_spec is not None and any(
            command.kind == ValidationKind.REPRODUCTION for command in public_commands
        ):
            raise ValueError("do not mix generated and fixed reproduction commands")
        self.implementation_revision = implementation_revision
        self.harness_revision = harness_revision
        self.model_name = model_name

    def _prepare_reproduction_samples(
        self, samples: tuple[str, ...], directory: Path
    ) -> str:
        spec = self.reproduction_spec
        assert spec is not None  # only called when the caller guarded on this
        prompt = render_reproduction_prompt(
            self.task.problem_statement, self.task.language, spec
        )
        (directory / "reproduction-generation.txt").write_text(prompt, encoding="utf-8")
        verified = {}
        attempts = []
        for index, response in enumerate(samples):
            sample_directory = directory / "reproduction-samples" / str(index)
            sample_directory.mkdir(parents=True)
            try:
                source = parse_reproduction_source(response, self.task.language)
            except ValueError as exc:
                attempts.append(
                    {
                        "sample_index": index,
                        "status": "parse_error",
                        "message": str(exc),
                    }
                )
                _write_json(directory / "reproduction-attempts.json", attempts)
                continue
            _write_json(
                sample_directory / "source.json",
                {
                    "source": source,
                    "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
                    "spec": asdict(spec),
                },
            )
            with self.provider.create() as workspace:
                with reproduction_file(workspace.path, spec, source):
                    execution = self.runner.run(
                        workspace.path,
                        spec.command,
                        artifact_root=sample_directory / "reproduction-baseline",
                    )
                _write_json(
                    sample_directory / "baseline.json",
                    {
                        "result": asdict(execution.result),
                        "checked_result": asdict(
                            check_reproduction_result(
                                execution.result,
                                report_declared=spec.command.report is not None,
                            )
                        ),
                        "workspace": asdict(workspace.provenance),
                        "artifact_directory": execution.artifact_directory,
                    },
                )
            status = check_reproduction_result(
                execution.result,
                report_declared=spec.command.report is not None,
            ).status
            attempts.append({"sample_index": index, "status": status.value})
            _write_json(directory / "reproduction-attempts.json", attempts)
            if status == ValidationStatus.FAIL:
                verified[index] = source
            elif status != ValidationStatus.PASS:
                raise WorkflowError(
                    f"reproduction sample {index} has an infrastructure failure"
                )
        try:
            selected_index, votes = select_reproduction_source(verified)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        source = verified[selected_index]
        _write_json(
            directory / "reproduction-selection.json",
            {
                "selected_sample_index": selected_index,
                "vote_count": votes,
                "eligible_sample_indices": list(verified),
                "voting_key": "exact-source-v1",
                "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            },
        )
        _write_json(
            directory / "reproduction-source.json",
            {
                "spec": asdict(spec),
                "source": source,
                "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            },
        )
        return source

    def run_live(
        self,
        provider,
        *,
        repair_samples=1,
        edit_samples=1,
        reproduction_samples=1,
        budget=None,
        repair_concurrency=1,
    ):
        """Use predetermined sample counts; model responses never choose actions."""
        if any(
            not isinstance(n, int) or n < 1
            for n in (repair_samples, edit_samples, reproduction_samples, repair_concurrency)
        ):
            raise ValueError("sample counts must be positive integers")
        responses = RecordedStageResponses(
            file_localization="pending",
            symbol_localization="pending",
            source=getattr(provider, "provider_name", "provider") + "/live",
            edit_samples=tuple(
                RecordedEditSample("pending", ("pending",) * repair_samples)
                for _ in range(edit_samples)
            ),
            regression_exclusions="pending" if self.regression_tests else None,
            reproduction_samples=("pending",) * reproduction_samples
            if self.reproduction_spec
            else (),
        )
        return self.run(
            responses, response_provider=provider, budget=budget,
            repair_concurrency=repair_concurrency,
        )

    def run(
        self, responses: RecordedStageResponses, *, response_provider=None, budget=None,
        repair_concurrency=1, expected_edit_intervals=None,
    ) -> WorkflowResult:
        if type(repair_concurrency) is not int or repair_concurrency < 1:
            raise ValueError('repair_concurrency must be a positive integer')
        if expected_edit_intervals is not None and (
            response_provider is not None or len(responses.edit_samples) != 1
        ):
            raise ValueError("Expected edit intervals require one recorded edit sample")
        started_at = datetime.now(UTC)
        started = time.monotonic()
        run_id = "run-" + uuid.uuid4().hex
        directory = self.artifact_root / run_id
        directory.mkdir(parents=True)
        calls = input_tokens = output_tokens = 0
        original_runner = self.runner
        if budget is not None:
            from agentless_ml.budget_runner import BudgetRunner

            self.runner = BudgetRunner(self.runner, budget)

        def prepare_call(stage, prompt):
            nonlocal calls
            if budget is not None:
                budget.start()
                budget.check()
            calls += 1
            call_dir = directory / "model-calls" / str(calls)
            call_dir.mkdir(parents=True)
            _write_json(
                call_dir / "request.json",
                {
                    "stage": stage,
                    "prompt": prompt,
                    "provider_settings": getattr(response_provider, "settings", {}),
                },
            )
            if budget is not None:
                budget.observe_request({"input": [{"role": "user", "content": prompt}]})
            return call_dir

        def complete_call(prompt):
            return (
                response_provider.complete(prompt, remaining_seconds=budget.remaining)
                if budget is not None
                else response_provider.complete(prompt)
            )

        def finish_call(stage, call_dir, response):
            nonlocal input_tokens, output_tokens
            _write_json(call_dir / "response.json", response)
            usage = response.get("usage")
            if not isinstance(usage, dict) or any(
                not isinstance(usage.get(k), int) or usage[k] < 0
                for k in ("input_tokens", "output_tokens")
            ):
                if budget is not None:
                    budget.charge(None, None)
                raise WorkflowError("completed response lacks usable token accounting")
            input_tokens += usage["input_tokens"]
            output_tokens += usage["output_tokens"]
            if budget is not None:
                _write_json(
                    directory / "budget.json",
                    {**budget.snapshot(), "pending_charge": usage},
                )
                try:
                    try:
                        budget.charge(usage["input_tokens"], usage["output_tokens"])
                    finally:
                        # Retain output accounting even if an in-flight response
                        # completes after the shared budget has been exhausted.
                        budget.observe_response([{
                            "role": "assistant", "content": response.get("text", ""),
                        }])
                finally:
                    _write_json(directory / "budget.json", budget.snapshot())
            text = response.get("text", "")
            expected_model = getattr(response_provider, "model", None)
            if expected_model and response.get("model") != expected_model:
                raise WorkflowError("response model differs from requested model")
            if not isinstance(text, str) or (
                not text.strip() and stage != "regression-selection"
            ):
                raise WorkflowError("empty model response")
            return text

        def ask(stage, prompt):
            call_dir = prepare_call(stage, prompt)
            return finish_call(stage, call_dir, complete_call(prompt))

        def ask_repairs(prompt, count):
            if repair_concurrency == 1:
                return tuple(ask("repair", prompt) for _ in range(count))
            call_dirs = [prepare_call("repair", prompt) for _ in range(count)]
            answers = [None] * count
            errors = {}
            with ThreadPoolExecutor(max_workers=min(repair_concurrency, count)) as pool:
                futures = {
                    pool.submit(complete_call, prompt): index for index in range(count)
                }
                for future in as_completed(futures):
                    index = futures[future]
                    try:
                        answers[index] = finish_call(
                            "repair", call_dirs[index], future.result()
                        )
                    except Exception as exc:
                        errors[index] = exc
                        _write_json(call_dirs[index] / "failure.json", {
                            "type": type(exc).__name__, "message": str(exc),
                        })
            # Every already-started response is retained and charged. A failed
            # batch ends the workflow before candidate validation.
            if errors:
                raise errors[min(errors)]
            return tuple(answers)

        try:
            _write_json(directory / "responses.json", asdict(responses))
            if bool(self.regression_tests) != (
                responses.regression_exclusions is not None
            ):
                raise WorkflowError(
                    "regression inventory and recorded exclusions must be supplied together"
                )
            public_commands = self.public_commands
            reproduction = None
            if (self.reproduction_spec is not None) != (
                responses.reproduction_test is not None
                or bool(responses.reproduction_samples)
            ):
                raise WorkflowError(
                    "reproduction specification and recorded source must be supplied together"
                )
            if response_provider is not None and self.reproduction_spec is not None:
                prompt = render_reproduction_prompt(
                    self.task.problem_statement,
                    self.task.language,
                    self.reproduction_spec,
                )
                responses = replace(
                    responses,
                    reproduction_samples=tuple(
                        ask("reproduction", prompt)
                        for _ in responses.reproduction_samples
                    ),
                )
            if self.reproduction_spec is not None and responses.reproduction_samples:
                source = self._prepare_reproduction_samples(
                    responses.reproduction_samples, directory
                )
                reproduction = (self.reproduction_spec, source)
                public_commands += (self.reproduction_spec.command,)
            elif self.reproduction_spec is not None:
                spec = self.reproduction_spec
                # Guaranteed by the XOR check above: reproduction_spec is set
                # and reproduction_samples is empty, so reproduction_test must
                # be the one supplied.
                assert responses.reproduction_test is not None
                prompt = render_reproduction_prompt(
                    self.task.problem_statement, self.task.language, spec
                )
                (directory / "reproduction-generation.txt").write_text(
                    prompt, encoding="utf-8"
                )
                try:
                    source = parse_reproduction_source(
                        responses.reproduction_test, self.task.language
                    )
                    _write_json(
                        directory / "reproduction-source.json",
                        {
                            "spec": asdict(spec),
                            "source": source,
                            "source_sha256": hashlib.sha256(
                                source.encode("utf-8")
                            ).hexdigest(),
                        },
                    )
                    with self.provider.create() as workspace:
                        with reproduction_file(workspace.path, spec, source):
                            execution = self.runner.run(
                                workspace.path,
                                spec.command,
                                artifact_root=directory / "reproduction-baseline",
                            )
                        _write_json(
                            directory / "reproduction-baseline.json",
                            {
                                "result": asdict(execution.result),
                                "checked_result": asdict(
                                    check_reproduction_result(
                                        execution.result,
                                        report_declared=spec.command.report is not None,
                                    )
                                ),
                                "workspace": asdict(workspace.provenance),
                                "artifact_directory": execution.artifact_directory,
                            },
                        )
                except ValueError as exc:
                    raise WorkflowError(str(exc)) from exc
                if (
                    check_reproduction_result(
                        execution.result,
                        report_declared=spec.command.report is not None,
                    ).status
                    != ValidationStatus.FAIL
                ):
                    raise WorkflowError(
                        "generated reproduction must fail on the original revision without infrastructure errors"
                    )
                reproduction = (spec, source)
                public_commands += (spec.command,)
            if self.regression_tests:
                baseline = []
                baselines: list[RegressionBaseline] = []
                seen_ids: set[str] = set()
                # Every check starts from the same unpatched revision, without
                # filesystem state left by another baseline check.
                for index, test in enumerate(self.regression_tests):
                    with self.provider.create() as workspace:
                        execution = self.runner.run(
                            workspace.path,
                            test.command,
                            artifact_root=directory
                            / "regression-baseline"
                            / str(index),
                        )
                        baseline.append(
                            {
                                "test_id": test.test_id,
                                "command": asdict(test.command),
                                "result": asdict(execution.result),
                                "artifact_directory": execution.artifact_directory,
                                "workspace": asdict(workspace.provenance),
                            }
                        )
                    ids = regression_baseline_ids(test, execution.result)
                    colliding = seen_ids & set(ids)
                    if colliding:
                        raise WorkflowError(
                            "duplicate regression test IDs across commands: "
                            + ", ".join(sorted(colliding))
                        )
                    seen_ids.update(ids)
                    baselines.append(
                        RegressionBaseline(
                            test, ids, from_report=bool(execution.result.test_cases)
                        )
                    )
                _write_json(directory / "regression-baseline.json", baseline)
                if any(
                    item["result"]["status"]
                    not in {ValidationStatus.PASS, ValidationStatus.FAIL}
                    for item in baseline
                ):
                    raise WorkflowError(
                        "regression baseline has an infrastructure failure"
                    )
                passing_ids = tuple(
                    test_id for entry in baselines for test_id in entry.passing_ids
                )
                prompt = render_regression_selection_prompt(
                    self.task.problem_statement, passing_ids
                )
                (directory / "regression-selection.txt").write_text(
                    prompt + "\n", encoding="utf-8"
                )
                if response_provider is not None:
                    responses = replace(
                        responses,
                        regression_exclusions=ask("regression-selection", prompt),
                    )
                try:
                    # Guaranteed by the check above: self.regression_tests is
                    # truthy here, so regression_exclusions must be supplied.
                    assert responses.regression_exclusions is not None
                    excluded = parse_regression_exclusions(
                        responses.regression_exclusions, passing_ids
                    )
                except ValueError as exc:
                    raise WorkflowError(str(exc)) from exc
                public_commands = (
                    select_regression_commands(baselines, excluded) + public_commands
                )
                _write_json(
                    directory / "regression-selection.json",
                    {
                        "passing_ids": passing_ids,
                        "excluded_ids": excluded,
                        "selected_ids": tuple(
                            test_id
                            for test_id in passing_ids
                            if test_id not in excluded
                        ),
                        "response": responses.regression_exclusions,
                    },
                )
                if not public_commands:
                    raise WorkflowError(
                        "regression selection left no public validation commands"
                    )
            _write_json(
                directory / "task.json",
                {
                    "benchmark": self.task.benchmark,
                    "benchmark_revision": self.task.benchmark_revision,
                    "instance_id": self.task.instance_id,
                    "language": self.task.language,
                    "repository_url": self.task.repository_url,
                    "base_commit": self.task.base_commit,
                    "problem_statement": self.task.problem_statement,
                    "container_image": self.task.container_image,
                    "container_digest": self.task.container_digest,
                    "timeout_seconds": self.task.timeout_seconds,
                    "memory_megabytes": self.task.memory_megabytes,
                    "visible_metadata": self.task.visible_metadata,
                },
            )
            _write_json(
                directory / "controller.json",
                {
                    "implementation_revision": self.implementation_revision,
                    "harness_revision": self.harness_revision,
                    "model_name": self.model_name,
                    "model_calls": calls,
                    "repair_concurrency": repair_concurrency,
                    "maximum_files": DEFAULT_MAXIMUM_FILES,
                    "retain_declarations": True,
                    "file_localization_context": "declaration-index-v1",
                    "localization_mode": "edit-samples"
                    if responses.edit_samples
                    else "edit-lines"
                    if responses.edit_localization is not None or responses.edit_samples
                    else "symbols-only",
                    "resolved_container_digest": self.runner.image_id,
                    "public_commands": [asdict(command) for command in public_commands],
                },
            )
            with self.provider.create() as visible_workspace:
                repository_name = Path(self.provider.source_repository).name
                file_adapters = {
                    path: adapter
                    for path in sorted(self.provider.file_modes)
                    if (adapter := source_adapter(path)) is not None
                }
                source_paths = tuple(file_adapters)
                adapters_by_language = {
                    adapter.language: adapter for adapter in file_adapters.values()
                }
                extensions = tuple(dict.fromkeys(
                    extension
                    for adapter in adapters_by_language.values()
                    for extension in adapter.extensions
                ))
                if not source_paths:
                    raise WorkflowError(
                        "pinned repository has no supported source files"
                    )
                project_tree = render_project_tree(
                    tuple(f"{repository_name}/{path}" for path in source_paths),
                    file_adapters=file_adapters,
                )
                index_sources = {}
                read_errors = []
                for path, adapter in file_adapters.items():
                    if adapter.is_test_path(path):
                        continue
                    try:
                        index_sources[path] = (visible_workspace.path / path).read_bytes().decode("utf-8-sig")
                    except UnicodeDecodeError as exc:
                        read_errors.append({"path": path, "kind": "encoding-error", "detail": str(exc)})
                declaration_index = build_declaration_index(index_sources)
                index_text = declaration_index.render_declarations()
                for error in read_errors:
                    index_text += f"\n! {error['path']}: encoding-error: declarations unavailable\n"
                file_structure = project_tree + "\n### Repository Declaration Index ###\n" + index_text
                file_prompt = render_file_localization_prompt(
                    self.task.problem_statement,
                    file_structure,
                    extension=None,
                )
                encoding = tiktoken.get_encoding("o200k_base")
                (directory / "file-localization-index.txt").write_text(
                    index_text, encoding="utf-8", newline="\n"
                )
                _write_json(directory / "file-localization-index.json", {
                    "policy": "declaration-index-v1",
                    "base_commit": self.task.base_commit,
                    "base_tree": self.provider.base_tree,
                    "files": len(declaration_index.files),
                    "declarations": sum(
                        1 for file in declaration_index.files for _ in walk_symbols(file.symbols)
                    ),
                    "index_sha256": hashlib.sha256(index_text.encode("utf-8")).hexdigest(),
                    "token_encoding": "o200k_base",
                    "index_tokens": len(encoding.encode(index_text, disallowed_special=())),
                    "file_prompt_tokens": len(encoding.encode(file_prompt, disallowed_special=())),
                    "diagnostics": [asdict(item) for item in declaration_index.diagnostics] + read_errors,
                    "dependency_map": False,
                    "truncated": False,
                })
                # Keep the declaration metadata needed by the repair prompt.
                go_declarations = tuple(file for file in declaration_index.files if file.language == "go")
                python_declarations = tuple(file for file in declaration_index.files if file.language == "python")
                python_constructors = render_python_constructor_declarations(
                    self.task.problem_statement, python_declarations, index_sources
                )
                del index_sources, declaration_index
                if response_provider is not None:
                    responses = replace(
                        responses,
                        file_localization=ask("file-localization", file_prompt),
                    )
                selected_files = parse_file_locations(
                    responses.file_localization,
                    source_paths,
                    repository_name=repository_name,
                    extension=extensions,
                )
                if not selected_files:
                    raise WorkflowError(
                        "file localization selected no known source files"
                    )
                sources = {
                    path: (visible_workspace.path / path).read_bytes().decode("utf-8")
                    for path in selected_files
                }
                # Context rendering uses split("\n"), including a displayed
                # trailing blank line. Validation must use the same boundary.
                context_line_counts = {
                    path: len(source.split("\n")) for path, source in sources.items()
                }
                selected_adapters = {
                    path: file_adapters[path] for path in selected_files
                }
                nodes = {
                    path: selected_adapters[path].parse_file(path, source)
                    for path, source in sources.items()
                }
                symbol_prompt = render_symbol_localization_prompt(
                    self.task.problem_statement,
                    sources,
                    file_adapters=selected_adapters,
                    guide_insertions=True,
                )
                if response_provider is not None:
                    responses = replace(
                        responses,
                        symbol_localization=ask("symbol-localization", symbol_prompt),
                    )
                locations = parse_locations_for_files(
                    extract_code_blocks(responses.symbol_localization),
                    selected_files,
                    extension=extensions,
                )
                selected_context, intervals = construct_selected_context(
                    locations, nodes, sources
                )
                intervals = {
                    path: [(max(1, start), end) for start, end in spans]
                    for path, spans in intervals.items()
                }
                if not selected_context.strip():
                    raise WorkflowError(
                        "symbol localization produced no valid repair context"
                    )

                symbol_locations = locations
                visible_intervals = {
                    path: [(start, min(context_line_counts[path], end)) for start, end in spans]
                    for path, spans in intervals.items()
                }
                has_edit_localization = bool(responses.edit_samples) or responses.edit_localization is not None

                def repair_prompt_for(
                    context: str, spans: dict[str, list[tuple[int, int]]]
                ) -> str:
                    languages = tuple(dict.fromkeys(
                        selected_adapters[path].language for path in spans
                    ))
                    references = render_reference_declarations(
                        symbol_locations, nodes, sources, spans
                    )
                    if has_edit_localization:
                        nearby_source = render_omitted_source_context(
                            sources, visible_intervals, spans
                        )
                        references = "\n\n".join(filter(None, (references, nearby_source)))
                    related = render_related_declarations(
                        sources, spans, go_declarations,
                        lambda path: (visible_workspace.path / path).read_bytes().decode("utf-8-sig"),
                    )
                    exports = render_python_export_declarations(sources, spans, python_declarations)
                    constructors = python_constructors if "python" in languages else ""
                    references = "\n\n".join(filter(None, (references, related, constructors, exports)))
                    return build_repair_prompt(
                        self.task.problem_statement,
                        context,
                        language=languages[0] if languages else self.task.language,
                        mixed_languages=len(languages) > 1,
                        reference_declarations=references,
                        editable_intervals=spans if has_edit_localization else None,
                        constructor_references=bool(constructors),
                    )

                def fine_context_for(edit_locations, *, complete=True):
                    context, spans = construct_selected_context(
                        edit_locations, nodes, sources,
                        declaration_visibility=visible_intervals if complete else None,
                    )
                    return context, {
                        path: [
                            (max(1, start), min(context_line_counts[path], end))
                            for start, end in intervals
                        ]
                        for path, intervals in spans.items()
                    }

                edit_prompt = None
                repair_plan = []
                if responses.edit_samples:
                    numbered_context, _ = construct_selected_context(
                        locations, nodes, sources, no_line_number=False
                    )
                    edit_prompt = render_edit_localization_prompt(
                        self.task.problem_statement, numbered_context
                    )
                    _write_json(
                        directory / "symbol-context.json",
                        {
                            "locations": locations,
                            "intervals": visible_intervals,
                            "context": numbered_context,
                            "edit_prompt": edit_prompt,
                        },
                    )
                    generated_samples = []
                    for rank, sample in enumerate(responses.edit_samples):
                        if response_provider is not None:
                            sample = replace(
                                sample,
                                edit_localization=ask("edit-localization", edit_prompt),
                            )
                        sample_directory = directory / "localizations" / str(rank)
                        sample_directory.mkdir(parents=True)
                        try:
                            sample_locations = parse_edit_locations(
                                sample.edit_localization, visible_intervals
                            )
                        except ValueError as exc:
                            raise WorkflowError(f"edit sample {rank}: {exc}") from exc
                        context, sample_intervals = fine_context_for(sample_locations)
                        if expected_edit_intervals is not None and sample_intervals != expected_edit_intervals:
                            # Recovery also accepts an exact match to the earlier fixed windows.
                            context, sample_intervals = fine_context_for(sample_locations, complete=False)
                            if sample_intervals != expected_edit_intervals:
                                raise WorkflowError("Recovered edit intervals differ from the original batch")
                        _write_json(
                            sample_directory / "selected-context.json",
                            {
                                "localization_rank": rank,
                                "locations": sample_locations,
                                "intervals": sample_intervals,
                                "context": context,
                            },
                        )
                        sample_prompt = repair_prompt_for(context, sample_intervals)
                        (sample_directory / "repair.txt").write_text(
                            sample_prompt + "\n",
                            encoding="utf-8",
                        )
                        if response_provider is not None:
                            sample = replace(
                                sample,
                                repairs=ask_repairs(sample_prompt, len(sample.repairs)),
                            )
                            generated_samples.append(sample)
                        repair_plan.extend(
                            (rank, index, response, sample_intervals)
                            for index, response in enumerate(sample.repairs)
                        )
                    if response_provider is not None:
                        responses = replace(
                            responses, edit_samples=tuple(generated_samples)
                        )
                if responses.edit_localization is not None:
                    numbered_context, _ = construct_selected_context(
                        locations, nodes, sources, no_line_number=False
                    )
                    edit_prompt = render_edit_localization_prompt(
                        self.task.problem_statement, numbered_context
                    )
                    # Retain the coarse evidence even when the fine response fails.
                    _write_json(
                        directory / "symbol-context.json",
                        {
                            "locations": locations,
                            "intervals": intervals,
                            "context": numbered_context,
                            "edit_prompt": edit_prompt,
                            "edit_response": responses.edit_localization,
                        },
                    )
                    try:
                        locations = parse_edit_locations(
                            responses.edit_localization,
                            visible_intervals,
                        )
                    except ValueError as exc:
                        raise WorkflowError(str(exc)) from exc
                    selected_context, intervals = fine_context_for(locations)
                repair_prompt = repair_prompt_for(selected_context, intervals)
                if not responses.edit_samples:
                    repair_plan = [
                        (0, index, response, intervals)
                        for index, response in enumerate(responses.repairs)
                    ]

            prompts = directory / "prompts"
            prompts.mkdir()
            if edit_prompt is not None:
                (prompts / "edit-localization.txt").write_text(
                    edit_prompt + "\n", encoding="utf-8"
                )
            for name, content in (
                ("file-localization.txt", file_prompt),
                ("symbol-localization.txt", symbol_prompt),
                ("repair.txt", repair_prompt),
            ):
                if responses.edit_samples and name == "repair.txt":
                    continue
                (prompts / name).write_text(content + "\n", encoding="utf-8")
            _write_json(directory / "responses.json", asdict(responses))
            _write_json(
                directory
                / (
                    "coarse-context.json"
                    if responses.edit_samples
                    else "selected-context.json"
                ),
                {
                    "files": selected_files,
                    "locations": locations,
                    "intervals": intervals,
                    "context": selected_context,
                },
            )

            attempts: list[CandidateAttempt] = []
            candidates: list[PatchCandidate] = []
            for rank, index, response, candidate_intervals in repair_plan:
                if budget is not None:
                    budget.check()
                candidate_id = (
                    f"loc-{rank}-repair-{index}"
                    if responses.edit_samples
                    else f"repair-{index}"
                )
                try:
                    edits = parse_search_replace_edits(response)
                    applied = apply_search_replace_edits(
                        sources,
                        edits,
                        allowed_intervals=candidate_intervals,
                        existing_paths=self.provider.paths
                        | self.provider.symlink_paths,
                    )
                    candidate = build_patch_candidate(
                        candidate_id=candidate_id,
                        raw_response=response,
                        diff=build_unified_diff(
                            applied.original_sources,
                            applied.updated_sources,
                            renamed_paths=applied.renamed_paths,
                            source_modes=self.provider.file_modes,
                        ),
                        localization_rank=rank,
                        sample_index=index,
                        language=None,
                        original_sources=applied.original_sources,
                        updated_sources=applied.updated_sources,
                    )
                except (
                    EditApplicationError,
                    EditParseError,
                    UnicodeError,
                    ValueError,
                ) as exc:
                    attempts.append(
                        CandidateAttempt(
                            candidate_id,
                            index,
                            "repair_error",
                            str(exc)[:2000],
                            localization_rank=rank,
                        )
                    )
                    continue
                candidate = validate_candidate(
                    candidate,
                    self.provider,
                    self.runner,
                    public_commands,
                    artifact_root=directory / "executions" / candidate_id,
                    reproduction=reproduction,
                )
                candidates.append(candidate)
                attempts.append(
                    CandidateAttempt(
                        candidate_id,
                        index,
                        "validated",
                        candidate=candidate,
                        localization_rank=rank,
                    )
                )
            # Written before selection can fail: when no candidate is selectable,
            # each attempt's status and message is the only record of why.
            _write_json(
                directory / "attempts.json", [asdict(attempt) for attempt in attempts]
            )
            _write_json(directory / "validation-summary.json", build_validation_summary(directory))
            if not candidates:
                raise WorkflowError("no repair response produced a patch candidate")
            try:
                selection = select_candidate(candidates)
            except ValueError as exc:
                raise WorkflowError(str(exc)) from exc
            if budget is not None:
                budget.check()
            selected = selection.candidate
            prediction = FinalPrediction(
                instance_id=self.task.instance_id,
                model_patch=selected.diff,
                selected_candidate_id=selected.candidate_id,
                model_name=self.model_name,
            )
            final_digest = hashlib.sha256(selected.diff.encode("utf-8")).hexdigest()
            duration = time.monotonic() - started
            if not math.isfinite(duration):
                raise WorkflowError("run duration is not finite")
            record = RunRecord(
                run_id=run_id,
                condition="agentless-ml-live"
                if response_provider is not None
                else "agentless-ml-recorded",
                instance_id=self.task.instance_id,
                started_at=started_at,
                implementation_revision=self.implementation_revision,
                benchmark_revision=self.task.benchmark_revision,
                harness_revision=self.harness_revision,
                container_digest=self.runner.image_id,
                model_name=self.model_name,
                model_calls=calls,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                wall_time_seconds=duration,
                final_patch_sha256=final_digest,
            )
            controller_path = directory / "controller.json"
            controller_data = json.loads(controller_path.read_text(encoding="utf-8"))
            controller_data["model_calls"] = calls
            _write_json(controller_path, controller_data)
            _write_json(directory / "prediction.json", asdict(prediction))
            _write_json(directory / "run.json", asdict(record))
            if budget is not None:
                _write_json(directory / "budget.json", budget.snapshot())
            _write_json(
                directory / "selection.json",
                {
                    "reason": selection.reason,
                    "vote_count": selection.vote_count,
                    "considered_candidate_ids": selection.considered_candidate_ids,
                    "selected_candidate_id": selected.candidate_id,
                },
            )
            return WorkflowResult(
                prediction,
                record,
                tuple(attempts),
                selected_files,
                selection.reason,
                str(directory),
            )
        except Exception as exc:
            if budget is not None:
                _write_json(directory / "budget.json", budget.snapshot())
            _write_json(
                directory / "failure.json",
                {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "model_calls": calls,
                },
            )
            raise

        finally:
            self.runner = original_runner
