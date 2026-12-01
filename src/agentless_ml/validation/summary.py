"""Summarize public commands independently from their reported test cases."""

import hashlib
import json
import re
from pathlib import Path


_TYPECHECK_ERROR = re.compile(
    r"^\s*(?:TypeCheckError:\s+\S|(?:.*:\s*|.*:\d+:\d+\s+-\s+)?error TS\d+:\s+\S)"
)
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_MAX_REPORTED_DIAGNOSTICS = 8


def _regression_counts(result):
    counted = result.get("counted_test_ids")
    cases = {case["test_id"]: case["status"] for case in result["test_cases"]}
    if counted is None and not cases:
        return None
    ids = cases if counted is None else counted
    return {
        "passed": sum(cases.get(test_id) == "passed" for test_id in ids),
        "total": len(ids),
    }


def _typecheck_diagnostics(result, execution_root):
    """Read the captured logs belonging to this result, including older runs."""
    for execution in sorted(execution_root.glob("*/execution.json")):
        parts = []
        for stream in ("stderr", "stdout"):
            log = execution.with_name(stream + ".log")
            try:
                data = log.read_bytes()
            except OSError:
                break
            if hashlib.sha256(data).hexdigest() != result.get(stream + "_digest"):
                break
            parts.append(data.decode("utf-8", errors="replace"))
        else:
            lines = _ANSI_ESCAPE.sub("", "\n".join(parts)).splitlines()
            errors = [line.strip()[:500] for line in lines if _TYPECHECK_ERROR.match(line)]
            return {
                "count_in_captured_logs": len(errors),
                "messages": errors[:_MAX_REPORTED_DIAGNOSTICS],
            }
    return None


def build_validation_summary(run_directory: Path) -> dict:
    attempts = json.loads((run_directory / "attempts.json").read_bytes())
    candidates = {}
    for attempt in attempts:
        candidate = attempt.get("candidate")
        if candidate is None:
            continue
        candidate_id = attempt["candidate_id"]
        commands = []
        for result in candidate["validation"]:
            if result["kind"] != "regression":
                continue
            commands.append({
                "status": result["status"],
                "exit_code": result["exit_code"],
                "regressions": _regression_counts(result),
                "typecheck_errors": _typecheck_diagnostics(
                    result, run_directory / "executions" / candidate_id
                ) if result["status"] != "pass" else None,
            })
        candidates[candidate_id] = {"public_regression_commands": commands}
    return {"candidates": candidates}
