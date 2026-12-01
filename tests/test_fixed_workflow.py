import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from agentless_ml.localization import parse_file_locations
from agentless_ml.schemas import (
    Benchmark, TaskSpec, TestCaseResult, TestCaseStatus, ValidationResult, ValidationStatus,
)
from agentless_ml.validation.reproduction import python_reproduction_command
from agentless_ml.validation import (
    DockerTestRunner,
    PublicTestCommand,
)
from agentless_ml.validation import (
    TestExecution as ExecutionRecord,
)
from agentless_ml.workflow import (
    FixedWorkflowController,
    RecordedEditSample,
    RecordedStageResponses,
)
from agentless_ml.workflow.fixed import WorkflowError

ORIGINAL = "def add(a, b):\n    return a - b\n"
TEST_SOURCE = (
    "import unittest\nfrom calculator import add\n"
    "class TestAdd(unittest.TestCase):\n"
    "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
)


def git(repository: Path, *args: str) -> str:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("GIT_")
    }
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return (
        subprocess.run(
            [
                "git",
                "-c",
                "core.autocrlf=false",
                "-c",
                "core.hooksPath=" + os.devnull,
                "-c",
                "user.name=Workflow Tests",
                "-c",
                "user.email=tests@example.invalid",
                *args,
            ],
            cwd=repository,
            env=env,
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )


@pytest.fixture
def source(tmp_path):
    repository = tmp_path / "source"
    repository.mkdir()
    (repository / "calculator.py").write_bytes(ORIGINAL.encode())
    (repository / "test_public.py").write_bytes(TEST_SOURCE.encode())
    git(repository, "init")
    git(repository, "add", ".")
    git(repository, "commit", "-m", "pinned fixture")
    return repository, git(repository, "rev-parse", "HEAD")


def responses():
    def repair(operator):
        return (
            "```python\n### calculator.py\n<<<<<<< SEARCH\n"
            "    return a - b\n=======\n"
            f"    return a {operator} b\n>>>>>>> REPLACE\n```"
        )

    return RecordedStageResponses(
        file_localization="```\ncalculator.py\n```",
        symbol_localization="```\ncalculator.py\nfunction: add\n```",
        repairs=("malformed recorded sample", repair("*"), repair("+")),
        source="controlled fixture",
    )


class FakeRunner:
    image_reference = "python:fixture"
    image_id = "sha256:fixture"

    def run(self, source, command, *, artifact_root=None):
        destination = Path(artifact_root) / "fake-execution"
        destination.mkdir(parents=True)
        passed = "return a + b" in (Path(source) / "calculator.py").read_text()
        result = ValidationResult(
            status=ValidationStatus.PASS if passed else ValidationStatus.FAIL,
            command=command.argv,
            duration_seconds=0.01,
            exit_code=0 if passed else 1,
            kind=command.kind,
        )
        return ExecutionRecord(
            result, self.image_id, "fake-container", str(destination)
        )


def task(commit, image="python:fixture", digest="sha256:fixture"):
    return TaskSpec(
        benchmark=Benchmark.CONTROLLED_FIXTURE,
        benchmark_revision="controlled-fixture-v1",
        instance_id="controlled__python-addition",
        language="python",
        repository_url="https://example.invalid/controlled.git",
        base_commit=commit,
        problem_statement="Make add return the sum of its arguments.",
        container_image=image,
        container_digest=digest,
    )


def controller(tmp_path, source, runner):
    repository, commit = source
    return FixedWorkflowController(
        task=task(commit, runner.image_reference, runner.image_id),
        source_repository=repository,
        workspace_root=tmp_path / "workspaces",
        artifact_root=tmp_path / "runs",
        runner=runner,
        public_commands=(
            PublicTestCommand(("python", "-m", "unittest", "test_public")),
        ),
        implementation_revision="implementation-sha",
        harness_revision="harness-v1",
        model_name="recorded/test-model",
    )


def test_file_localization_sees_pinned_declarations_without_expanding_edit_access(tmp_path, source):
    import hashlib
    import tiktoken

    repository, _ = source
    (repository / "helper.ts").write_text(
        "Number.prototype.changed = function () { return 'BODY_ONLY'; };\n", encoding="utf-8"
    )
    (repository / "settings.py").write_text("GLOBAL_SETTING = 42\n", encoding="utf-8")
    (repository / "test_hidden.py").write_text("SECRET_TEST_NAME = 1\n", encoding="utf-8")
    (repository / "broken.py").write_text("def invalid(:\n", encoding="utf-8")
    (repository / "binary.py").write_bytes(b"\xff\xfe")
    git(repository, "add", ".")
    git(repository, "commit", "-m", "declaration visibility fixture")
    commit = git(repository, "rev-parse", "HEAD")
    (repository / "helper.ts").write_text("export const DIRTY_NAME = 0;\n", encoding="utf-8")
    result = controller(tmp_path, (repository, commit), FakeRunner()).run(responses())
    directory = Path(result.artifact_directory)
    text = (directory / "file-localization-index.txt").read_text(encoding="utf-8")
    prompt = (directory / "prompts/file-localization.txt").read_text(encoding="utf-8")
    assert "Number.prototype.changed" in text and "GLOBAL_SETTING" in text
    assert "BODY_ONLY" not in text and "DIRTY_NAME" not in text
    assert "SECRET_TEST_NAME" not in text and "test_hidden.py" not in text
    assert "parse-error" in text and "binary.py: encoding-error" in text
    assert text in prompt and "at most 10 files" in prompt
    metadata = json.loads((directory / "file-localization-index.json").read_text())
    assert {item["kind"] for item in metadata["diagnostics"]} == {"parse-error", "encoding-error"}
    assert metadata["base_commit"] == commit and metadata["dependency_map"] is False
    assert metadata["truncated"] is False
    assert metadata["index_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert metadata["index_sha256"] == hashlib.sha256(
        (directory / "file-localization-index.txt").read_bytes()
    ).hexdigest()
    assert metadata["index_tokens"] == len(tiktoken.get_encoding("o200k_base").encode(text))
    assert result.selected_files == ("calculator.py",)
    assert "helper.ts" not in result.prediction.model_patch
    assert json.loads((directory / "controller.json").read_text())["file_localization_context"] == "declaration-index-v1"


def test_reference_context_can_show_a_sixth_file_without_authorizing_edits(tmp_path, source):
    repository, _ = source
    paths = [f"helper_{index}.py" for index in range(1, 11)]
    for path in paths:
        (repository / path).write_text("DEFAULT_LIMIT = 10\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "-m", "add helper files")
    source = repository, git(repository, "rev-parse", "HEAD")
    bundle = replace(
        responses(),
        file_localization="\n".join(["calculator.py", *paths]),
        symbol_localization=(
            "```\ncalculator.py\nfunction: add\nhelper_5.py\nvariable: DEFAULT_LIMIT\n```"
        ),
        edit_localization="```\ncalculator.py\nline: 2\n```",
        repairs=(
            "```python\n### helper_5.py\n<<<<<<< SEARCH\nDEFAULT_LIMIT = 10\n"
            "=======\nDEFAULT_LIMIT = 20\n>>>>>>> REPLACE\n```",
            responses().repairs[-1],
        ),
    )

    result = controller(tmp_path, source, FakeRunner()).run(bundle)

    directory = Path(result.artifact_directory)
    assert "at most 10 files" in (directory / "prompts/file-localization.txt").read_text(
        encoding="utf-8"
    )
    context = json.loads((directory / "selected-context.json").read_bytes())
    assert context["files"] == ["calculator.py", *paths[:9]]
    repair = (directory / "prompts/repair.txt").read_text(encoding="utf-8")
    reference = repair.split("--- BEGIN REFERENCE ---", 1)[1]
    assert "helper_5.py" in reference and "DEFAULT_LIMIT = 10" in reference
    assert result.attempts[0].status == "repair_error"
    assert "no authorized interval" in result.attempts[0].message
    assert result.prediction.selected_candidate_id == "repair-1"


@pytest.mark.parametrize("obsolete_content", [b"old = True\n", b"old = True\r\n"])
def test_file_operations_reach_validation_and_prediction(tmp_path, source, obsolete_content):
    """Recorded responses, real Git workspaces, and an actual Python check."""
    import sys

    repository, _ = source
    (repository / "obsolete.py").write_bytes(obsolete_content)
    git(repository, "add", ".")
    git(repository, "commit", "-m", "obsolete module")
    source = repository, git(repository, "rev-parse", "HEAD")

    class OperationRunner(FakeRunner):
        calls = 0

        def run(self, source, command, *, artifact_root=None):
            self.calls += 1
            directory = Path(artifact_root) / "actual-python-check"
            directory.mkdir(parents=True)
            check = subprocess.run(
                [sys.executable, "-c", (
                    "from pathlib import Path; from arithmetic import add; "
                    "assert add(2, 3) == 5; "
                    "assert not Path('calculator.py').exists(); "
                    "assert not Path('obsolete.py').exists()"
                )], cwd=source, capture_output=True, timeout=10,
            )
            return ExecutionRecord(ValidationResult(
                status=ValidationStatus.PASS if check.returncode == 0 else ValidationStatus.FAIL,
                command=command.argv, duration_seconds=0.01,
                exit_code=check.returncode, kind=command.kind,
            ), self.image_id, "local-python-check", str(directory))

    runner = OperationRunner()
    bundle = RecordedStageResponses(
        file_localization="```\ncalculator.py\nobsolete.py\n```",
        symbol_localization="```\ncalculator.py\nfunction: add\nobsolete.py\nline: 1\n```",
        edit_localization="```\ncalculator.py\nline: 2\nobsolete.py\nline: 1\n```",
        repairs=("### calculator.py\nRENAME FILE", (
            "```python\n### calculator.py\nRENAME FILE TO arithmetic.py\n"
            "### arithmetic.py\n<<<<<<< SEARCH\n    return a - b\n"
            "=======\n    return a + b\n>>>>>>> REPLACE\n"
            "### obsolete.py\nDELETE FILE\n```"
        )), source="controlled file-operation fixture",
    )
    result = controller(tmp_path, source, runner).run(bundle)
    assert [attempt.status for attempt in result.attempts] == ["repair_error", "validated"]
    assert runner.calls == 1
    assert result.prediction.selected_candidate_id == "repair-1"
    assert result.run.model_calls == 0
    patch = result.prediction.model_patch
    assert "rename from calculator.py\nrename to arithmetic.py" in patch
    assert "deleted file mode 100644" in patch
    exported = json.loads((Path(result.artifact_directory) / "prediction.json").read_text())
    assert exported["model_patch"] == patch
    assert (repository / "calculator.py").read_text() == ORIGINAL
    assert (repository / "obsolete.py").exists()


def test_file_location_parser_validates_and_limits_paths():
    response = "```\nrepo/a.py\n../secret.py\nunknown.py\nb.py\na.py\nc.py\n```"
    assert parse_file_locations(
        response,
        ("a.py", "b.py", "c.py", "notes.txt"),
        repository_name="repo",
        maximum_files=2,
    ) == ("a.py", "b.py")


def test_recorded_edit_stage(tmp_path, source):
    bundle = replace(responses(), edit_localization="```\ncalculator.py\nline: 2\n```")
    result = controller(tmp_path, source, FakeRunner()).run(bundle)
    directory = Path(result.artifact_directory)
    assert result.prediction.selected_candidate_id == "repair-2"
    assert result.run.model_calls == 0
    assert (
        "2|    return a - b"
        in (directory / "prompts/edit-localization.txt").read_text()
    )
    assert json.loads((directory / "selected-context.json").read_text())[
        "locations"
    ] == {"calculator.py": ["line: 2"]}
    assert (
        json.loads((directory / "controller.json").read_text())["localization_mode"]
        == "edit-lines"
    )
    assert (directory / "symbol-context.json").exists()


def test_multiple_edit_samples_share_selection(tmp_path, source):
    recorded = responses()
    bundle = replace(
        recorded,
        repairs=(),
        edit_samples=(
            RecordedEditSample(
                "```\ncalculator.py\nline: 1\n```", recorded.repairs[:2]
            ),
            RecordedEditSample(
                "```\ncalculator.py\nline: 2\n```",
                (recorded.repairs[2], recorded.repairs[2]),
            ),
        ),
    )
    result = controller(tmp_path, source, FakeRunner()).run(bundle)
    assert result.prediction.selected_candidate_id == "loc-1-repair-0"
    assert [
        (a.localization_rank, a.sample_index, a.status) for a in result.attempts
    ] == [
        (0, 0, "repair_error"),
        (0, 1, "validated"),
        (1, 0, "validated"),
        (1, 1, "validated"),
    ]
    assert result.attempts[2].candidate.localization_rank == 1
    directory = Path(result.artifact_directory)
    assert json.loads((directory / "selection.json").read_text())["vote_count"] == 2
    assert (
        json.loads((directory / "controller.json").read_text())["localization_mode"]
        == "edit-samples"
    )
    assert (directory / "localizations/0/repair.txt").exists()
    assert (directory / "localizations/1/selected-context.json").exists()
    assert not (directory / "prompts/repair.txt").exists()
    assert result.run.model_calls == 0
    assert (source[0] / "calculator.py").read_text() == ORIGINAL
    assert not list((tmp_path / "workspaces").iterdir())


@pytest.mark.parametrize("sampled", [False, True])
def test_displayed_trailing_blank_line_can_be_localized(tmp_path, source, sampled):
    recorded = responses()
    location = "```\ncalculator.py\nline: 3\n```"
    bundle = (
        replace(recorded, repairs=(), edit_samples=(
            RecordedEditSample(location, (recorded.repairs[2],)),
        ))
        if sampled else replace(recorded, edit_localization=location)
    )
    result = controller(tmp_path, source, FakeRunner()).run(bundle)
    directory = Path(result.artifact_directory)
    context = json.loads((directory / "symbol-context.json").read_text())
    assert "3|" in context["context"]
    assert "return a + b" in result.prediction.model_patch


def test_line_beyond_displayed_trailing_blank_is_still_rejected(tmp_path, source):
    with pytest.raises(WorkflowError, match="edit location was not shown"):
        controller(tmp_path, source, FakeRunner()).run(
            replace(responses(), edit_localization="```\ncalculator.py\nline: 4\n```")
        )


def test_edit_samples_do_not_share_allowed_lines(tmp_path, source):
    repository, _ = source
    long_source = (
        "def add(a, b):\n" + "    # padding\n" * 13
        + "    subtotal = a + b\n" + "    # padding\n" * 26 + "    return a - b\n"
    )
    (repository / "calculator.py").write_bytes(long_source.encode())
    git(repository, "add", ".")
    git(repository, "commit", "-m", "separated line contexts")
    recorded = responses()
    reference_only_edit = (
        "```python\n### calculator.py\n<<<<<<< SEARCH\n    subtotal = a + b\n"
        "=======\n    subtotal = a * b\n>>>>>>> REPLACE\n```"
    )
    bundle = replace(
        recorded,
        repairs=(),
        edit_samples=(
            RecordedEditSample(
                "```\ncalculator.py\nline: 2\n```", (recorded.repairs[2], reference_only_edit)
            ),
            RecordedEditSample(
                "```\ncalculator.py\nline: 42\n```", (recorded.repairs[2],)
            ),
        ),
    )
    result = controller(
        tmp_path, (repository, git(repository, "rev-parse", "HEAD")), FakeRunner()
    ).run(bundle)
    repair_prompt = (Path(result.artifact_directory) / "localizations/0/repair.txt").read_text(
        encoding="utf-8"
    )
    editable, reference = repair_prompt.split("--- BEGIN REFERENCE ---", 1)
    assert "Writable ranges in the original source (inclusive):\n- calculator.py: 1-12" in editable
    assert "copy SEARCH verbatim" in editable
    assert "every distinct edit or insertion site" in (
        Path(result.artifact_directory) / "prompts" / "edit-localization.txt"
    ).read_text(encoding="utf-8")
    assert "subtotal = a + b" not in editable
    assert "subtotal = a + b" in reference
    assert [a.status for a in result.attempts] == ["repair_error", "repair_error", "validated"]
    assert "outside authorized intervals" in result.attempts[1].message
    assert result.prediction.selected_candidate_id == "loc-1-repair-0"


def test_invalid_sample_stops_before_validation(tmp_path, source):
    recorded = responses()
    bundle = replace(
        recorded,
        repairs=(),
        edit_samples=(
            RecordedEditSample(
                "```\ncalculator.py\nline: 2\n```", (recorded.repairs[2],)
            ),
            RecordedEditSample(
                "```\ncalculator.py\nline: 999\n```", (recorded.repairs[2],)
            ),
        ),
    )
    with pytest.raises(WorkflowError, match="edit sample 1"):
        controller(tmp_path, source, FakeRunner()).run(bundle)
    directory = next((tmp_path / "runs").iterdir())
    assert (directory / "responses.json").exists()
    assert not (directory / "executions").exists()


def test_edit_sample_input_contract():
    sample = RecordedEditSample("recorded location", ("repair",))
    with pytest.raises(ValueError, match="mixed"):
        replace(responses(), edit_samples=(sample,))
    with pytest.raises(ValueError, match="mixed"):
        replace(
            responses(), repairs=(), edit_localization="line", edit_samples=(sample,)
        )
    with pytest.raises(ValueError, match="nonempty"):
        RecordedEditSample("line", ())


def test_identical_repairs_vote_across_groups(tmp_path, source):
    good_repair = responses().repairs[2]
    bundle = replace(
        responses(),
        repairs=(),
        edit_samples=(
            RecordedEditSample("```\ncalculator.py\nline: 1\n```", (good_repair,)),
            RecordedEditSample("```\ncalculator.py\nline: 2\n```", (good_repair,)),
        ),
    )
    result = controller(tmp_path, source, FakeRunner()).run(bundle)
    assert result.prediction.selected_candidate_id == "loc-0-repair-0"
    selection = json.loads(
        (Path(result.artifact_directory) / "selection.json").read_text()
    )
    assert selection["vote_count"] == 2
    assert selection["considered_candidate_ids"] == ["loc-0-repair-0", "loc-1-repair-0"]


class RegressionRunner:
    image_reference = "python:fixture"
    image_id = "sha256:fixture"

    def __init__(self, broken=False):
        self.calls = []
        self.broken = broken

    def run(self, source, command, *, artifact_root=None):
        content = (Path(source) / "calculator.py").read_text()
        self.calls.append((content, command.argv[0]))
        baseline = "regression-baseline" in str(artifact_root)
        if baseline:
            assert content == ORIGINAL
            status = (
                ValidationStatus.FAIL
                if command.argv[0] == "already-failing"
                else ValidationStatus.PASS
            )
            if self.broken:
                status = ValidationStatus.HARNESS_ERROR
        else:
            assert command.argv[0] == "keep"
            status = (
                ValidationStatus.PASS if "a + b" in content else ValidationStatus.FAIL
            )
        destination = Path(artifact_root) / "execution"
        destination.mkdir(parents=True)
        return ExecutionRecord(
            ValidationResult(
                status=status,
                command=command.argv,
                duration_seconds=0,
                kind=command.kind,
                exit_code=0 if status == ValidationStatus.PASS else 1,
            ),
            self.image_id,
            "fixture",
            str(destination),
        )


def regression_controller(tmp_path, source, runner):
    from agentless_ml.validation import RegressionTest

    repository, commit = source
    return FixedWorkflowController(
        task=task(commit),
        source_repository=repository,
        workspace_root=tmp_path / "workspaces",
        artifact_root=tmp_path / "runs",
        runner=runner,
        public_commands=(),
        regression_tests=tuple(
            RegressionTest(name, PublicTestCommand((name,)))
            for name in ("keep", "exclude", "already-failing")
        ),
        implementation_revision="fixture",
        harness_revision="fixture",
        model_name="recorded",
    )


def test_regression_baseline_and_frozen_schedule(tmp_path, source):
    runner = RegressionRunner()
    result = regression_controller(tmp_path, source, runner).run(
        replace(responses(), regression_exclusions="exclude")
    )
    assert result.prediction.selected_candidate_id == "repair-2"
    assert [name for _, name in runner.calls] == [
        "keep",
        "exclude",
        "already-failing",
        "keep",
        "keep",
    ]
    directory = Path(result.artifact_directory)
    selection = json.loads((directory / "regression-selection.json").read_text())
    assert selection["passing_ids"] == ["keep", "exclude"]
    assert selection["excluded_ids"] == ["exclude"]
    assert selection["selected_ids"] == ["keep"]
    summary = json.loads((directory / "validation-summary.json").read_bytes())
    commands = summary["candidates"]["repair-2"]["public_regression_commands"]
    assert commands == [{
        "status": "pass", "exit_code": 0, "regressions": None, "typecheck_errors": None,
    }]
    assert json.loads((directory / "controller.json").read_text())["public_commands"][
        0
    ]["argv"] == ["keep"]
    assert result.run.model_calls == 0
    assert not list((tmp_path / "workspaces").iterdir())


@pytest.mark.parametrize(
    "exclusions,broken,match",
    [
        ("already-failing", False, "nonpassing"),
        ("keep\nexclude", False, "no public"),
        ("", True, "infrastructure"),
    ],
)
def test_regression_selection_failures_stop_candidates(
    tmp_path, source, exclusions, broken, match
):
    runner = RegressionRunner(broken)
    with pytest.raises(WorkflowError, match=match):
        regression_controller(tmp_path, source, runner).run(
            replace(responses(), regression_exclusions=exclusions)
        )
    assert len(runner.calls) == 3
    directory = next((tmp_path / "runs").iterdir())
    assert (directory / "regression-baseline.json").exists()
    assert (directory / "failure.json").exists()


class SuiteReportRunner:
    """A regression command whose report lists three individual tests.

    test_a and test_b already pass on the unpatched code: they are the
    behavior a repair must not break. test_c is a pre-existing, unrelated
    failure that is broken before any repair and stays broken after every
    repair; it was never baseline-passing evidence, so it must never count
    against a candidate. test_b specifically breaks if a candidate multiplies
    instead of adds ("*" repair), so it catches a real regression; "+" never
    triggers it, at baseline or in a repair.
    """

    image_reference = "python:fixture"
    image_id = "sha256:fixture"

    def __init__(self):
        self.calls = []

    def run(self, source, command, *, artifact_root=None):
        from agentless_ml.schemas import TestCaseResult, TestCaseStatus

        content = (Path(source) / "calculator.py").read_text()
        self.calls.append(content)
        cases = (
            TestCaseResult("test_a", TestCaseStatus.PASSED),
            TestCaseResult(
                "test_b",
                TestCaseStatus.FAILED
                if "a * b" in content
                else TestCaseStatus.PASSED,
            ),
            TestCaseResult("test_c", TestCaseStatus.FAILED),
        )
        destination = Path(artifact_root) / "execution"
        destination.mkdir(parents=True)
        return ExecutionRecord(
            ValidationResult(
                # test_c always fails, so the command's OWN status is always
                # FAIL. Selection must rely on failure_count(), never on this.
                status=ValidationStatus.FAIL,
                command=command.argv,
                duration_seconds=0,
                kind=command.kind,
                exit_code=1,
                test_cases=cases,
            ),
            self.image_id,
            "fixture",
            str(destination),
        )


def test_regression_selection_counts_individual_tests_from_a_report(tmp_path, source):
    from agentless_ml.validation import RegressionTest, ReportFormat, TestReport

    repository, commit = source
    runner = SuiteReportRunner()
    controller = FixedWorkflowController(
        task=task(commit),
        source_repository=repository,
        workspace_root=tmp_path / "workspaces",
        artifact_root=tmp_path / "runs",
        runner=runner,
        public_commands=(),
        regression_tests=(
            RegressionTest(
                "suite",
                PublicTestCommand(
                    ("suite",),
                    report=TestReport(ReportFormat.JUNIT_XML, "report.xml"),
                ),
            ),
        ),
        implementation_revision="fixture",
        harness_revision="fixture",
        model_name="recorded",
    )
    result = controller.run(replace(responses(), regression_exclusions=""))
    directory = Path(result.artifact_directory)

    selection = json.loads((directory / "regression-selection.json").read_text())
    # test_c never passed at baseline, so it is not shown to the model at all.
    assert selection["passing_ids"] == ["test_a", "test_b"]
    assert selection["excluded_ids"] == []

    controller_json = json.loads((directory / "controller.json").read_text())
    (command,) = controller_json["public_commands"]
    assert sorted(command["counted_test_ids"]) == ["test_a", "test_b"]

    # repair-2 ("+") is the real fix: test_b starts passing. test_c keeps
    # failing throughout and never affects which candidate is selected.
    assert result.prediction.selected_candidate_id == "repair-2"


def test_model_can_exclude_one_test_by_name_and_keep_the_rest_of_the_suite(
    tmp_path, source
):
    from agentless_ml.validation import RegressionTest, ReportFormat, TestReport

    repository, commit = source
    runner = SuiteReportRunner()
    controller = FixedWorkflowController(
        task=task(commit),
        source_repository=repository,
        workspace_root=tmp_path / "workspaces",
        artifact_root=tmp_path / "runs",
        runner=runner,
        public_commands=(),
        regression_tests=(
            RegressionTest(
                "suite",
                PublicTestCommand(
                    ("suite",),
                    report=TestReport(ReportFormat.JUNIT_XML, "report.xml"),
                ),
            ),
        ),
        implementation_revision="fixture",
        harness_revision="fixture",
        model_name="recorded",
    )
    # The model excludes test_b itself: it says the fix is expected to change
    # that specific test's behavior. test_a stays a counted regression check.
    result = controller.run(replace(responses(), regression_exclusions="test_b"))
    controller_json = json.loads(
        (Path(result.artifact_directory) / "controller.json").read_text()
    )
    (command,) = controller_json["public_commands"]
    assert command["counted_test_ids"] == ["test_a"]


def test_inventory_requires_recorded_selection(tmp_path, source):
    runner = RegressionRunner()
    with pytest.raises(WorkflowError, match="together"):
        regression_controller(tmp_path, source, runner).run(responses())
    assert not runner.calls


class ReproductionRunner:
    image_reference = "python:fixture"
    image_id = "sha256:fixture"

    def __init__(self, baseline_status=ValidationStatus.FAIL):
        self.baseline_status = baseline_status
        self.calls = []

    def run(self, source, command, *, artifact_root=None):
        from agentless_ml.schemas import ValidationKind

        generated = Path(source) / "reproduce.py"
        content = (Path(source) / "calculator.py").read_text()
        baseline = "reproduction-baseline" in str(artifact_root)
        if command.kind == ValidationKind.REPRODUCTION:
            assert (
                generated.read_text()
                == "from calculator import add\nassert add(2, 3) == 5\n"
            )
            status = (
                self.baseline_status
                if baseline
                else (
                    ValidationStatus.PASS
                    if "a + b" in content
                    else ValidationStatus.FAIL
                )
            )
        else:
            assert not generated.exists()
            status = ValidationStatus.PASS
        self.calls.append((baseline, command.kind))
        destination = Path(artifact_root) / str(len(self.calls))
        destination.mkdir(parents=True)
        return ExecutionRecord(
            ValidationResult(
                status=status,
                command=command.argv,
                duration_seconds=0,
                kind=command.kind,
                exit_code=0 if status == ValidationStatus.PASS else 1,
                test_cases=(TestCaseResult(
                    "generated-reproduction::standalone",
                    TestCaseStatus.PASSED if status == ValidationStatus.PASS
                    else TestCaseStatus.FAILED,
                ),) if command.report else (),
            ),
            self.image_id,
            "fixture",
            str(destination),
        )


def reproduction_controller(tmp_path, source, runner):
    from agentless_ml.schemas import ValidationKind
    from agentless_ml.validation import ReproductionSpec

    repository, commit = source
    return FixedWorkflowController(
        task=task(commit),
        source_repository=repository,
        workspace_root=tmp_path / "workspaces",
        artifact_root=tmp_path / "runs",
        runner=runner,
        public_commands=(PublicTestCommand(("regression",)),),
        reproduction_spec=ReproductionSpec(
            "reproduce.py",
            python_reproduction_command("reproduce.py"),
        ),
        implementation_revision="fixture",
        harness_revision="fixture",
        model_name="recorded",
    )


def reproduction_responses():
    return replace(
        responses(),
        reproduction_test="```python\nfrom calculator import add\nassert add(2, 3) == 5\n```",
    )


def test_recorded_reproduction_baseline_and_candidate_selection(tmp_path, source):
    runner = ReproductionRunner()
    result = reproduction_controller(tmp_path, source, runner).run(
        reproduction_responses()
    )
    assert result.prediction.selected_candidate_id == "repair-2"
    assert "reproduce.py" not in result.prediction.model_patch
    assert len(runner.calls) == 5
    assert result.run.model_calls == 0
    assert not (source[0] / "reproduce.py").exists()
    assert not list((tmp_path / "workspaces").iterdir())
    directory = Path(result.artifact_directory)
    assert (directory / "reproduction-source.json").exists()
    assert (directory / "reproduction-baseline.json").exists()


class MultiReproductionRunner(ReproductionRunner):
    def run(self, source, command, *, artifact_root=None):
        if "reproduction-baseline" not in str(artifact_root):
            return super().run(source, command, artifact_root=artifact_root)
        assert (Path(source) / "calculator.py").read_text() == ORIGINAL
        generated = (Path(source) / "reproduce.py").read_text()
        status = (
            ValidationStatus.PASS
            if "already passes" in generated
            else ValidationStatus.HARNESS_ERROR
            if "broken setup" in generated
            else ValidationStatus.FAIL
        )
        self.calls.append((True, command.kind))
        destination = Path(artifact_root) / "execution"
        destination.mkdir(parents=True)
        return ExecutionRecord(
            ValidationResult(
                status=status,
                command=command.argv,
                duration_seconds=0,
                kind=command.kind,
                exit_code=0 if status == ValidationStatus.PASS else 1,
                test_cases=(TestCaseResult(
                    "generated-reproduction::standalone",
                    TestCaseStatus.PASSED if status == ValidationStatus.PASS
                    else TestCaseStatus.FAILED,
                ),),
            ),
            self.image_id,
            "fixture",
            str(destination),
        )


def test_multiple_reproduction_samples_select_before_repairs(tmp_path, source):
    good = reproduction_responses().reproduction_test
    samples = (
        "malformed",
        "```python\n# already passes\n```",
        "```python\nassert False\n```",
        good,
        good,
    )
    bundle = replace(responses(), reproduction_samples=samples)
    runner = MultiReproductionRunner()
    result = reproduction_controller(tmp_path, source, runner).run(bundle)
    assert result.prediction.selected_candidate_id == "repair-2"
    directory = Path(result.artifact_directory)
    selection = json.loads((directory / "reproduction-selection.json").read_text())
    assert selection["selected_sample_index"] == 3
    assert selection["vote_count"] == 2
    assert selection["eligible_sample_indices"] == [2, 3, 4]
    attempts = json.loads((directory / "reproduction-attempts.json").read_text())
    assert attempts[0]["status"] == "parse_error"
    assert (
        len(runner.calls) == 8
    )  # Four baselines, two fixed commands per valid repair.
    assert "reproduce.py" not in result.prediction.model_patch
    assert result.run.model_calls == 0
    assert not list((tmp_path / "workspaces").iterdir())


@pytest.mark.parametrize(
    "sample,match",
    [
        ("malformed", "no reproduction"),
        ("```python\n# already passes\n```", "no reproduction"),
        ("```python\n# broken setup\n```", "infrastructure"),
    ],
)
def test_reproduction_sampling_failure_retains_evidence(
    tmp_path, source, sample, match
):
    runner = MultiReproductionRunner()
    with pytest.raises(WorkflowError, match=match):
        reproduction_controller(tmp_path, source, runner).run(
            replace(responses(), reproduction_samples=(sample,))
        )
    directory = next((tmp_path / "runs").iterdir())
    assert (directory / "reproduction-attempts.json").exists()
    assert not (directory / "executions").exists()
    workspace_root = tmp_path / "workspaces"
    assert not workspace_root.exists() or not list(workspace_root.iterdir())


def test_cannot_mix_reproduction_input_formats():
    with pytest.raises(ValueError, match="mix"):
        replace(reproduction_responses(), reproduction_samples=("source",))


@pytest.mark.parametrize("samples", [False, True])
@pytest.mark.parametrize("case_status", [None, TestCaseStatus.ERROR, TestCaseStatus.SKIPPED])
def test_exit_one_cannot_verify_missing_or_unclean_reproduction_evidence(
    tmp_path, source, samples, case_status,
):
    class AmbiguousRunner(ReproductionRunner):
        def run(self, *args, **kwargs):
            execution = super().run(*args, **kwargs)
            cases = () if case_status is None else (
                TestCaseResult("generated-reproduction::standalone", case_status),
            )
            return replace(execution, result=replace(
                execution.result, test_cases=cases,
            ))
    runner = AmbiguousRunner()
    bundle = reproduction_responses()
    if samples:
        bundle = replace(bundle, reproduction_test=None,
                         reproduction_samples=(bundle.reproduction_test,))
    with pytest.raises(WorkflowError, match="infrastructure|must fail"):
        reproduction_controller(tmp_path, source, runner).run(bundle)
    assert len(runner.calls) == 1
    directory = next((tmp_path / "runs").iterdir())
    assert not (directory / "executions").exists()


def test_candidate_pass_with_setup_error_is_not_reproduction_success(tmp_path, source):
    class InvalidCandidateRunner(ReproductionRunner):
        def run(self, *args, **kwargs):
            execution = super().run(*args, **kwargs)
            if "reproduction-baseline" not in str(kwargs.get("artifact_root")):
                if execution.result.kind.value == "reproduction":
                    return replace(execution, result=replace(
                        execution.result, status=ValidationStatus.PASS, exit_code=0,
                        test_cases=(TestCaseResult("setup", TestCaseStatus.ERROR),),
                    ))
            return execution
    with pytest.raises(WorkflowError, match="infrastructure failures"):
        reproduction_controller(tmp_path, source, InvalidCandidateRunner()).run(
            reproduction_responses(),
        )
    directory = next((tmp_path / "runs").iterdir())
    assert not (directory / "prediction.json").exists()


@pytest.mark.parametrize(
    "status",
    [ValidationStatus.PASS, ValidationStatus.HARNESS_ERROR, ValidationStatus.TIMEOUT],
)
def test_nonreproducing_or_broken_test_stops_run(tmp_path, source, status):
    runner = ReproductionRunner(status)
    with pytest.raises(WorkflowError, match="must fail"):
        reproduction_controller(tmp_path, source, runner).run(reproduction_responses())
    assert len(runner.calls) == 1
    assert not list((tmp_path / "workspaces").iterdir())


def test_invalid_edit_stage_does_not_fall_back(tmp_path, source):
    bundle = replace(
        responses(), edit_localization="```\ncalculator.py\nline: 999\n```"
    )
    with pytest.raises(WorkflowError, match="not shown"):
        controller(tmp_path, source, FakeRunner()).run(bundle)
    directory = next((tmp_path / "runs").iterdir())
    assert (directory / "symbol-context.json").exists()
    assert (directory / "failure.json").exists()
    assert not (directory / "executions").exists()


def test_a_run_with_no_selectable_candidate_still_records_each_attempt(tmp_path, source):
    # Without this, the only record of a failed run is its final error, and
    # which candidate failed for what reason cannot be recovered afterwards.
    bundle = replace(responses(), repairs=("malformed", "also malformed"))
    with pytest.raises(WorkflowError, match="no repair response"):
        controller(tmp_path, source, FakeRunner()).run(bundle)
    directory = next((tmp_path / "runs").iterdir())
    attempts = json.loads((directory / "attempts.json").read_text(encoding="utf-8"))
    assert [a["candidate_id"] for a in attempts] == ["repair-0", "repair-1"]
    assert {a["status"] for a in attempts} == {"repair_error"}
    assert all(a["message"] for a in attempts)


def test_file_location_prefers_exact_path_when_package_matches_repository():
    assert parse_file_locations(
        "```\nqutebrowser/utils/qtlog.py\n```",
        ("qutebrowser/utils/qtlog.py",),
        repository_name="qutebrowser",
    ) == ("qutebrowser/utils/qtlog.py",)


def test_recorded_workflow_exports_prediction_and_run(tmp_path, source):
    repository, _ = source
    result = controller(tmp_path, source, FakeRunner()).run(responses())

    assert result.prediction.selected_candidate_id == "repair-2"
    assert [attempt.status for attempt in result.attempts] == [
        "repair_error",
        "validated",
        "validated",
    ]
    assert (
        result.run.model_calls
        == result.run.input_tokens
        == result.run.output_tokens
        == 0
    )
    assert result.run.container_digest == "sha256:fixture"
    assert result.selected_files == ("calculator.py",)
    assert (repository / "calculator.py").read_text() == ORIGINAL
    assert not list((tmp_path / "workspaces").iterdir())
    artifacts = Path(result.artifact_directory)
    assert (
        json.loads((artifacts / "prediction.json").read_text())["selected_candidate_id"]
        == "repair-2"
    )
    assert json.loads((artifacts / "run.json").read_text())["model_calls"] == 0
    assert json.loads((artifacts / "task.json").read_text())["benchmark"] == (
        "controlled-fixture"
    )
    assert json.loads((artifacts / "controller.json").read_text())["public_commands"][
        0
    ]["argv"] == ["python", "-m", "unittest", "test_public"]
    assert (
        json.loads((artifacts / "responses.json").read_text())["source"]
        == "controlled fixture"
    )
    assert len(list((artifacts / "executions").glob("*/*/candidate.json"))) == 2


def test_controller_rejects_container_provenance_mismatch(tmp_path, source):
    repository, commit = source
    with pytest.raises(ValueError, match="image reference"):
        FixedWorkflowController(
            task=task(commit, image="other:image"),
            source_repository=repository,
            workspace_root=tmp_path / "workspaces",
            artifact_root=tmp_path / "runs",
            runner=FakeRunner(),
            public_commands=(PublicTestCommand(("true",)),),
            implementation_revision="impl",
            harness_revision="harness",
            model_name="recorded",
        )


docker_enabled = pytest.mark.skipif(
    os.environ.get("AGENTLESS_DOCKER_TESTS") != "1",
    reason="opt-in local Docker integration",
)


@docker_enabled
def test_real_docker_recorded_workflow(tmp_path, source):
    runner = DockerTestRunner(
        os.environ.get("AGENTLESS_TEST_IMAGE", "python:3.11-slim"),
        tmp_path / "unused-default-executions",
    )
    result = controller(tmp_path, source, runner).run(responses())
    validated = [attempt.candidate for attempt in result.attempts if attempt.candidate]
    assert [candidate.validation[0].status for candidate in validated] == [
        ValidationStatus.FAIL,
        ValidationStatus.PASS,
    ]
    assert result.prediction.selected_candidate_id == "repair-2"


class NewModuleRunner(FakeRunner):
    """Passes only when the candidate's own new file is present in its workspace."""

    def run(self, source, command, *, artifact_root=None):
        destination = Path(artifact_root) / "fake-execution"
        destination.mkdir(parents=True)
        root = Path(source)
        passed = (root / "mathops.py").is_file() and "plus(a, b)" in (
            root / "calculator.py"
        ).read_text()
        result = ValidationResult(
            status=ValidationStatus.PASS if passed else ValidationStatus.FAIL,
            command=command.argv,
            duration_seconds=0.01,
            exit_code=0 if passed else 1,
            kind=command.kind,
        )
        return ExecutionRecord(result, self.image_id, "fake-container", str(destination))


def test_a_repair_can_create_a_new_file_and_it_reaches_the_prediction(tmp_path, source):
    repository, _ = source
    creates = (
        "```python\n### mathops.py\n<<<<<<< SEARCH\n=======\n"
        "def plus(a, b):\n    return a + b\n>>>>>>> REPLACE\n\n"
        "### calculator.py\n<<<<<<< SEARCH\ndef add(a, b):\n    return a - b\n=======\n"
        "from mathops import plus\n\n\ndef add(a, b):\n    return plus(a, b)\n"
        ">>>>>>> REPLACE\n```"
    )
    overwrites = (
        "```python\n### test_public.py\n<<<<<<< SEARCH\n=======\npass\n"
        ">>>>>>> REPLACE\n```"
    )
    recorded = RecordedStageResponses(
        file_localization="```\ncalculator.py\n```",
        symbol_localization="```\ncalculator.py\nfunction: add\n```",
        repairs=(overwrites, creates),
        source="controlled fixture",
    )
    result = controller(tmp_path, source, NewModuleRunner()).run(recorded)

    assert result.attempts[0].status == "repair_error"
    assert "already exists: test_public.py" in result.attempts[0].message
    assert result.prediction.selected_candidate_id == "repair-1"
    patch = result.prediction.model_patch
    assert "diff --git a/mathops.py b/mathops.py\nnew file mode 100644\n" in patch
    assert "+++ b/mathops.py\n@@ -0,0 +1,2 @@\n+def plus(a, b):\n" in patch
    assert not (repository / "mathops.py").exists()


def test_javascript_labeled_task_exports_mixed_language_repair(tmp_path, source):
    repository, _ = source
    (repository / "entry.js").write_bytes(b"export function entry() { return 1; }\n")
    (repository / "values.ts").write_bytes(
        b"export function value(): number { return 1; }\n"
    )
    git(repository, "add", ".")
    git(repository, "commit", "-m", "mixed source")
    commit = git(repository, "rev-parse", "HEAD")

    class MixedRunner(FakeRunner):
        def run(self, source, command, *, artifact_root=None):
            Path(artifact_root).mkdir(parents=True)
            assert "return 2;" in (Path(source) / "entry.js").read_text()
            assert "return 2;" in (Path(source) / "values.ts").read_text()
            return ExecutionRecord(
                ValidationResult(
                    status=ValidationStatus.PASS,
                    command=command.argv,
                    duration_seconds=0.01,
                    exit_code=0,
                    kind=command.kind,
                ),
                self.image_id,
                "fixture-container",
                str(artifact_root),
            )

    runner = MixedRunner()
    workflow = FixedWorkflowController(
        task=replace(task(commit), language="javascript"),
        source_repository=repository,
        workspace_root=tmp_path / "workspaces",
        artifact_root=tmp_path / "runs",
        runner=runner,
        public_commands=(PublicTestCommand(("fixture-check",)),),
        implementation_revision="test",
        harness_revision="test",
        model_name="recorded/test-model",
    )
    repair = (
        "```javascript\n### entry.js\n<<<<<<< SEARCH\n"
        "export function entry() { return 1; }\n=======\n"
        "export function entry() { return 2; }\n>>>>>>> REPLACE\n```\n"
        "```typescript\n### values.ts\n<<<<<<< SEARCH\n"
        "export function value(): number { return 1; }\n=======\n"
        "export function value(): number { return 2; }\n>>>>>>> REPLACE\n```"
    )
    result = workflow.run(RecordedStageResponses(
        file_localization="```\nentry.js\nvalues.ts\n```",
        symbol_localization="```\nentry.js\nfunction: entry\nvalues.ts\nfunction: value\n```",
        repairs=(),
        edit_samples=(RecordedEditSample(
            "```\nentry.js\nline: 1\nvalues.ts\nline: 1\n```", (repair,)
        ),),
        source="mixed-language fixture",
    ))

    artifacts = Path(result.artifact_directory)
    file_prompt = (artifacts / "prompts/file-localization.txt").read_text()
    assert "entry.js" in file_prompt and "values.ts" in file_prompt
    symbol_prompt = (artifacts / "prompts/symbol-localization.txt").read_text()
    assert "### File: entry.js ###\n```javascript" in symbol_prompt
    assert "### File: values.ts ###\n```typescript" in symbol_prompt
    repair_prompt = (artifacts / "localizations/0/repair.txt").read_text()
    assert "Use each file's language" in repair_prompt
    assert result.prediction.selected_candidate_id == "loc-0-repair-0"
    assert "+++ b/entry.js" in result.prediction.model_patch
    assert "+++ b/values.ts" in result.prediction.model_patch
    assert (artifacts / "prediction.json").is_file()


def test_python_export_origin_stays_read_only_in_repair_prompt(tmp_path, source):
    repository, _ = source
    package = repository / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text(
        "from pkg.api import key\n" + "\n" * 20 + '__all__ = ["key"]\n',
        encoding="utf-8",
    )
    (package / "api.py").write_text("def key():\n    return 1\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "-m", "export context fixture")
    commit = git(repository, "rev-parse", "HEAD")

    repairs = (
        "### pkg/api.py\n<<<<<<< SEARCH\n    return 1\n=======\n    return 2\n>>>>>>> REPLACE",
        '### pkg/__init__.py\n<<<<<<< SEARCH\n__all__ = ["key"]\n=======\n__all__ = ["key"]  # public\n>>>>>>> REPLACE',
    )
    result = controller(tmp_path, (repository, commit), FakeRunner()).run(RecordedStageResponses(
        file_localization="```\npkg/__init__.py\n```",
        symbol_localization="```\npkg/__init__.py\nvariable: __all__\n```",
        edit_samples=(RecordedEditSample("```\npkg/__init__.py\nline: 22\n```", repairs),),
    ))

    run = Path(result.artifact_directory)
    prompt = (run / "localizations/0/repair.txt").read_text(encoding="utf-8")
    editable, reference = prompt.split("--- BEGIN REFERENCE ---", 1)
    assert "from pkg.api import key" not in editable
    assert "from pkg.api import key" in reference
    assert "pkg/api.py (line 1)" in reference
    assert "def key(" in reference
    assert result.attempts[0].status == "repair_error"
    assert result.attempts[1].status == "validated"


def test_new_python_file_gets_read_only_constructor_and_factory(tmp_path, source):
    repository, _ = source
    package = repository / "pkg"
    package.mkdir()
    (package / "model.py").write_text(
        "class Token:\n    def __init__(self, value, metadata):\n        self.value = value\n",
        encoding="utf-8",
    )
    (package / "api.py").write_text(
        "from .model import Token as BaseToken\n"
        "def make_token(value):\n    return BaseToken(value, {})\n"
        "def unrelated(BaseToken):\n    return BaseToken()\n",
        encoding="utf-8",
    )
    git(repository, "add", ".")
    git(repository, "commit", "-m", "constructor context fixture")
    workflow = controller(tmp_path, (repository, git(repository, "rev-parse", "HEAD")), FakeRunner())
    workflow.task = replace(workflow.task, problem_statement="Create a wrapper around Token.")
    saved = responses()
    edit_existing = (
        "### pkg/model.py\n<<<<<<< SEARCH\n        self.value = value\n=======\n"
        "        self.value = None\n>>>>>>> REPLACE"
    )
    create_wrapper = (
        "### pkg/wrapper.py\n<<<<<<< SEARCH\n=======\n"
        "from pkg.api import make_token\n>>>>>>> REPLACE"
    )
    result = workflow.run(replace(
        saved, repairs=(),
        edit_samples=(RecordedEditSample("```\ncalculator.py\nline: 2\n```", (edit_existing, create_wrapper)),),
    ))
    prompt = (Path(result.artifact_directory) / "localizations/0/repair.txt").read_text(encoding="utf-8")
    editable, reference = prompt.split("--- BEGIN REFERENCE ---", 1)
    assert "check its constructor arguments" in editable
    assert "pkg/model.py" not in editable and "pkg/api.py" not in editable
    assert "Token constructor: def __init__(self, value, metadata)" in reference
    assert "def make_token(value)" in reference
    assert "return BaseToken(value, {})" in reference
    assert "unrelated" not in reference
    assert result.attempts[0].status == "repair_error"
    assert "pkg/wrapper.py" in result.prediction.model_patch
