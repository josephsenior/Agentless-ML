"""Run independent Agentless tasks with parallel repairs and one Docker slot."""

import argparse
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

from deepswe_environments import runtime_runner
from run_shared_deepswe_workflow import resolve, _revision
from agentless_ml.attempt_budget import AttemptBudget
from agentless_ml.localization.locations import DEFAULT_MAXIMUM_FILES
from agentless_ml.shared_task import load_shared_task
from agentless_ml.validation import RegressionTest
from agentless_ml.workflow import FixedWorkflowController
from agentless_ml.workflow.bedrock import BedrockResponses
from agentless_ml.workflow.gemini import DEFAULT_GEMINI_MODEL, GeminiResponses
from agentless_ml.workflow.opencode import DEFAULT_OPENCODE_MODEL, OpenCodeResponses
from agentless_ml.workflow.replay import SavedLocalizationResponses, load_completed_repairs
from agentless_ml.workflow.spook import DEFAULT_SPOOK_MODEL, SpookResponses
from agentless_ml.workflow.subscription import SubscriptionResponses

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", nargs="+", required=True)
    parser.add_argument("--records-root", type=Path, required=True)
    parser.add_argument("--repositories", type=Path, required=True)
    parser.add_argument("--provider", choices=("opencode", "spook", "chatgpt-plan", "bedrock", "gemini"), help="Model provider for live runs (default: opencode)")
    parser.add_argument("--bedrock-region", default="eu-west-3")
    parser.add_argument("--grinta-root", type=Path, help="Required for --provider chatgpt-plan")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument(
        "--reuse-localization", action="append", nargs=2, metavar=("TASK_ID", "RUN_DIRECTORY"),
        default=[], help="Reuse a task's saved regression selection and localization replies",
    )
    parser.add_argument(
        "--recover-replies", type=Path, metavar="RUN_DIRECTORY",
        help="Validate and score completed replies from one interrupted batch without a model call",
    )
    parser.add_argument("--reasoning",
                        choices=("low", "medium", "high", "xhigh"))
    args = parser.parse_args()
    if len(set(args.tasks)) != len(args.tasks):
        parser.error("task IDs must be unique")
    recovery = None
    provider = None
    if args.recover_replies:
        if len(args.tasks) != 1 or any((
            args.provider, args.model, args.reasoning, args.grinta_root, args.reuse_localization,
        )):
            parser.error("--recover-replies requires one task and no live model or replay options")
    else:
        provider_choice = args.provider or "opencode"
        default_models = {
            "opencode": DEFAULT_OPENCODE_MODEL, "spook": DEFAULT_SPOOK_MODEL,
            "gemini": DEFAULT_GEMINI_MODEL,
        }
        model = args.model or default_models.get(provider_choice, "gpt-6.2-sol")
        reasoning = args.reasoning
        if reasoning is None and provider_choice not in {"opencode", "gemini"}:
            reasoning = "xhigh"
        try:
            if provider_choice == "chatgpt-plan":
                if args.grinta_root is None:
                    parser.error("--provider chatgpt-plan requires --grinta-root")
                provider = SubscriptionResponses(args.grinta_root, model=model, reasoning=reasoning)
            elif args.grinta_root is not None:
                parser.error("--grinta-root requires --provider chatgpt-plan")
            elif provider_choice == "opencode":
                provider = OpenCodeResponses(model=model, reasoning=reasoning, env_file=ROOT / ".env")
            elif provider_choice == "gemini":
                provider = GeminiResponses(model=model, reasoning=reasoning, env_file=ROOT / ".env")
            elif provider_choice == "spook":
                provider = SpookResponses(model=model, reasoning=reasoning, env_file=ROOT / ".env")
            else:
                provider = BedrockResponses(
                    model=model, reasoning=reasoning, region=args.bedrock_region,
                    env_file=ROOT / ".env",
                )
        except ValueError as exc:
            parser.error(str(exc))
    replay_sources = {task_id: Path(path) for task_id, path in args.reuse_localization}
    if len(replay_sources) != len(args.reuse_localization) or not replay_sources.keys() <= set(args.tasks):
        parser.error("--reuse-localization requires a unique task listed in --tasks")
    prepared = {}
    for task_id in args.tasks:
        record = load_shared_task(args.records_root / task_id / "task.json")
        task, registration, command = resolve(record)
        subprocess.run(
            ["docker", "image", "inspect", record["environment"]["effective_image_id"]],
            check=True, capture_output=True,
        )
        source = args.repositories / task_id
        if not source.is_dir():
            raise ValueError(f"missing checkout for {task_id}")
        task_provider = provider
        if task_id in replay_sources:
            try:
                task_provider = SavedLocalizationResponses(
                    provider, replay_sources[task_id], task,
                    record["environment"]["effective_image_id"],
                )
            except (ValueError, OSError) as exc:
                parser.error(str(exc))
        if args.recover_replies:
            try:
                recovery = load_completed_repairs(
                    args.recover_replies, task, record["environment"]["effective_image_id"], command
                )
            except (ValueError, KeyError, OSError) as exc:
                parser.error(str(exc))
        prepared[task_id] = (record, task, registration, command, source, task_provider)

    args.output.mkdir(parents=True, exist_ok=False)
    plan = {
        "task_ids": args.tasks,
        "revision": _revision(), "task_concurrency": len(args.tasks),
        "repair_concurrency_per_task": 4, "repair_samples": 4, "edit_samples": 1,
        "maximum_files": DEFAULT_MAXIMUM_FILES,
        "retain_declarations": True,
        "docker_concurrency": 1, "once_only_content_tokens_per_task": 2000000,
        "time_limit_seconds_per_task": 7200,
        "queue_policy": "Docker queue waiting counts toward the task deadline except initial baseline preparation. Scoring occurs after export.",
        "scope": "Agentless-only development batch",
        "saved_localization_runs": {
            task_id: str(path.resolve()) for task_id, path in replay_sources.items()
        },
    }
    if recovery is None:
        plan.update(model=model, reasoning=reasoning, provider=provider.provider_name,
                    provider_settings=provider.settings)
    else:
        plan.update(
            scope="Recorded recovery from an interrupted Agentless batch",
            recovery=recovery.provenance, repair_concurrency_per_task=0,
            repair_samples=len(recovery.provenance["completed_sample_numbers"]),
        )
    (args.output / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    docker_gate = threading.Lock()
    results = []

    def run_task(task_id):
        record, task, registration, command, source, task_provider = prepared[task_id]
        directory = args.output / task_id
        directory.mkdir()
        budget = AttemptBudget.pilot()
        docker_events = []
        result = {"task_id": task_id, "status": "starting", "model_calls": 0}
        try:
            limits = record["environment"]["limits"]
            runner = runtime_runner(
                record["environment"]["effective_image_id"],
                directory / "executions", registration, task=task,
                memory_mb=limits["memory_mb"], cpus=limits["cpus"],
                pids_limit=limits["pids_limit"],
                tmpfs_mb=limits["scratch_mb"] or 4096,
                scratch_mode=limits["scratch_mode"], swap_policy=limits["swap_policy"],
                run_as_image_user=True,
            )
            original_run = runner.run

            def serial_run(source_path, public_command, *, artifact_root=None):
                queued = time.monotonic()
                if not docker_gate.acquire(timeout=max(0.001, budget.remaining)):
                    raise TimeoutError("Docker queue exceeded task deadline")
                acquired = time.monotonic()
                try:
                    if not artifact_root or "regression-baseline" not in str(artifact_root):
                        budget.check()
                    return original_run(
                        source_path, public_command, artifact_root=artifact_root
                    )
                finally:
                    docker_events.append({
                        "kind": "public_validation", "queued": queued,
                        "started": acquired, "finished": time.monotonic(),
                        "artifact_root": str(artifact_root),
                    })
                    docker_gate.release()

            runner.run = serial_run
            workflow = FixedWorkflowController(
                task=replace(task, container_image=runner.image_id,
                             container_digest=runner.image_id),
                source_repository=source, workspace_root=directory / "workspaces",
                artifact_root=directory / "runs", runner=runner, public_commands=(),
                regression_tests=(RegressionTest("suite", command),),
                implementation_revision=_revision(), harness_revision=task.benchmark_revision,
                model_name=recovery.model_name if recovery else provider.provider_name + "/" + model,
            )
            print(f"{task_id}: starting baseline and fixed workflow", flush=True)
            if recovery is None:
                output = workflow.run_live(
                    task_provider, repair_samples=4, edit_samples=1,
                    repair_concurrency=4, budget=budget,
                )
            else:
                budget.start()
                output = workflow.run(
                    recovery.responses, budget=budget,
                    expected_edit_intervals=recovery.edit_intervals,
                )
            result.update(status="prediction_exported",
                          artifact_directory=output.artifact_directory,
                          model_calls=output.run.model_calls)
            summary = json.loads(
                (Path(output.artifact_directory) / "validation-summary.json").read_bytes()
            )
            public = summary["candidates"][output.prediction.selected_candidate_id]
            result["selected_public_validation"] = public
            for execution in public["public_regression_commands"]:
                counts = execution["regressions"]
                test_counts = (
                    f"{counts['passed']}/{counts['total']} regressions passed"
                    if counts is not None else "no individual regression counts"
                )
                diagnostics = execution["typecheck_errors"]
                typecheck = (
                    f"; {diagnostics['count_in_captured_logs']} type-check errors in captured logs"
                    if diagnostics and diagnostics["count_in_captured_logs"] else ""
                )
                print(
                    f"{task_id}: public command {execution['status']} (exit {execution['exit_code']}); "
                    f"{test_counts}{typecheck}", flush=True,
                )
            if recovery is not None:
                selected = next(
                    attempt for attempt in output.attempts
                    if attempt.candidate_id == output.prediction.selected_candidate_id
                )
                result["selected_original_sample"] = (
                    recovery.provenance["completed_sample_numbers"][selected.sample_index]
                )
            print(f"{task_id}: prediction exported; waiting for scoring slot", flush=True)
            with docker_gate:
                queued_score = time.monotonic()
                with (directory / "score.log").open("w", encoding="utf-8") as log:
                    scored = subprocess.run(
                        [sys.executable, str(ROOT / "tools/score_deepswe.py"),
                         "--deepswe-repository", str(args.repositories.parent / "corpus"),
                         "--tasks-root", str(args.repositories.parent / "corpus/tasks"),
                         "--task-id", task_id,
                         "--prediction", str(Path(output.artifact_directory) / "prediction.json"),
                         "--artifacts", str(directory / "score")],
                        cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                    )
                docker_events.append({
                    "kind": "scoring", "started": queued_score,
                    "finished": time.monotonic(),
                })
            scores = list((directory / "score").rglob("score.json"))
            if scored.returncode or len(scores) != 1:
                raise RuntimeError("Scoring failed; inspect score.log")
            result.update(status="scored", score=json.loads(scores[0].read_bytes()))
        except Exception as exc:
            result.update(status="failed", error_type=type(exc).__name__, message=str(exc))
        finally:
            result["budget"] = budget.snapshot()
            result["docker_events"] = docker_events
            result["docker_queue_wait_seconds"] = sum(
                event["started"] - event["queued"]
                for event in docker_events if "queued" in event
            )
            runs = list((directory / "runs").glob("*/model-calls")) if (directory / "runs").exists() else []
            result["completed_model_responses"] = sum(
                len(list(path.glob("*/response.json"))) for path in runs
            )
            if recovery is not None:
                result["recovery"] = recovery.provenance
            if task_id in replay_sources:
                result["replayed_model_responses"] = task_provider.replayed
                result["completed_live_model_responses"] = (
                    result["completed_model_responses"] - task_provider.replayed
                )
            (directory / "result.json").write_text(
                json.dumps(result, indent=2), encoding="utf-8"
            )
            print(f"{task_id}: {result['status']}", flush=True)
        return result

    with ThreadPoolExecutor(max_workers=len(args.tasks)) as pool:
        futures = {pool.submit(run_task, task_id): task_id for task_id in args.tasks}
        for future in as_completed(futures):
            results.append(future.result())
            (args.output / "results.json").write_text(
                json.dumps(sorted(results, key=lambda r: r["task_id"]), indent=2),
                encoding="utf-8",
            )
    return 0 if all(result["status"] == "scored" for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
