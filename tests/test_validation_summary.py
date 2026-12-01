import hashlib
import json

from agentless_ml.validation.summary import build_validation_summary


def test_public_summary_reports_type_errors_even_when_counted_tests_pass(tmp_path):
    root = tmp_path / "executions" / "repair-0" / "run-1"
    root.mkdir(parents=True)
    (root / "execution.json").write_text("{}", encoding="utf-8")
    stdout = b"Tests 3 passed\n"
    stderr = (
        b"\x1b[31mTypeCheckError: Property 'mapErr' does not exist.\x1b[0m\n"
        b"src/task.ts:42:8 - error TS2339: Property does not exist.\n"
        b"Test printed that it saw error TS9999\n"
    )
    (root / "stdout.log").write_bytes(stdout)
    (root / "stderr.log").write_bytes(stderr)

    regression = {
        "kind": "regression",
        "status": "fail",
        "exit_code": 1,
        "counted_test_ids": ["counted"],
        "test_cases": [
            {"test_id": "counted", "status": "passed"},
            {"test_id": "uncounted", "status": "failed"},
        ],
        "stdout_digest": hashlib.sha256(stdout).hexdigest(),
        "stderr_digest": hashlib.sha256(stderr).hexdigest(),
    }
    (tmp_path / "attempts.json").write_text(json.dumps([{
        "candidate_id": "repair-0",
        "candidate": {"validation": [regression]},
    }]), encoding="utf-8")

    def summary():
        return build_validation_summary(tmp_path)["candidates"]["repair-0"]["public_regression_commands"][0]

    result = summary()
    assert result["regressions"] == {"passed": 1, "total": 1}
    assert result["status"] == "fail"
    assert result["exit_code"] == 1
    assert result["typecheck_errors"] == {
        "count_in_captured_logs": 2,
        "messages": [
            "TypeCheckError: Property 'mapErr' does not exist.",
            "src/task.ts:42:8 - error TS2339: Property does not exist.",
        ],
    }

    (root / "stderr.log").write_bytes(b"Different command output\n")
    assert summary()["typecheck_errors"] is None
