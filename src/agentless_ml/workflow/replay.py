"""Replay localization or recover completed replies from a saved live run."""

import hashlib
import json
from dataclasses import asdict, dataclass

from agentless_ml.localization.context import SYMBOL_INSERTION_GUIDANCE
from agentless_ml.localization.edit import EDIT_COVERAGE_GUIDANCE
from agentless_ml.workflow.fixed import RecordedEditSample, RecordedStageResponses


_LOCALIZATION_STAGES = ("regression-selection", "file-localization", "symbol-localization", "edit-localization")


def _verify_saved_task(run_directory, task, image_id):
    saved = json.loads((run_directory / "task.json").read_bytes())
    expected = {
        "instance_id": task.instance_id,
        "base_commit": task.base_commit,
        "benchmark_revision": task.benchmark_revision,
        "container_digest": image_id,
        "problem_statement": task.problem_statement,
    }
    if any(saved.get(key) != value for key, value in expected.items()):
        raise ValueError(f"Saved localization task or environment differs: {run_directory}")


@dataclass(frozen=True, slots=True)
class RecoveredRepairs:
    responses: RecordedStageResponses
    edit_intervals: dict[str, list[tuple[int, int]]]
    model_name: str
    provenance: dict


def load_completed_repairs(run_directory, task, image_id, public_command):
    """Load the completed samples of one interrupted four-repair batch."""
    run_directory = run_directory.resolve()
    _verify_saved_task(run_directory, task, image_id)
    failure = json.loads((run_directory / "failure.json").read_bytes())
    controller = json.loads((run_directory / "controller.json").read_bytes())
    if (run_directory / "prediction.json").exists() or controller.get("localization_mode") != "edit-samples":
        raise ValueError("Expected an interrupted edit-sample run without a prediction")
    baseline = json.loads((run_directory / "regression-baseline.json").read_bytes())
    expected_command = json.loads(json.dumps(asdict(public_command)))
    if [record["command"] for record in baseline] != [expected_command]:
        raise ValueError("Saved public regression command differs from the current task")
    model_name = controller["model_name"]
    provider, separator, model = model_name.partition("/")
    if not separator or not model:
        raise ValueError("Saved controller lacks a provider and model")
    calls = run_directory / "model-calls"
    if {path.name for path in calls.iterdir() if path.is_dir()} != {str(n) for n in range(1, 9)}:
        raise ValueError("Expected four localization and regression calls followed by four repair requests")
    selected = run_directory / "localizations" / "0"
    original_repair = (selected / "repair.txt").read_text(encoding="utf-8").removesuffix("\n")
    context = json.loads((selected / "selected-context.json").read_bytes())
    intervals = {path: [tuple(span) for span in spans] for path, spans in context["intervals"].items()}

    texts = {}
    response_digests = {}
    incomplete = []
    settings = json.loads((calls / "1" / "request.json").read_bytes())["provider_settings"]
    for number, stage in enumerate(_LOCALIZATION_STAGES + ("repair",) * 4, 1):
        call = calls / str(number)
        request = json.loads((call / "request.json").read_bytes())
        if (
            request.get("stage") != stage
            or request.get("provider_settings") != settings
            or not isinstance(request.get("prompt"), str)
            or (stage == "repair" and request["prompt"] != original_repair)
        ):
            raise ValueError(f"Saved request differs from the recorded repair batch: {call}")
        response_path = call / "response.json"
        if stage == "repair" and ((call / "failure.json").exists() or not response_path.exists()):
            incomplete.append(number - len(_LOCALIZATION_STAGES))
            continue
        content = response_path.read_bytes()
        response = json.loads(content)
        text, usage = response.get("text"), response.get("usage")
        if (
            response.get("model") != model
            or not isinstance(text, str)
            or (stage != "regression-selection" and not text.strip())
            or not isinstance(usage, dict)
            or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("input_tokens", "output_tokens"))
        ):
            raise ValueError(f"Saved response is incomplete or does not match the model: {call}")
        texts[number] = text
        response_digests[str(number)] = hashlib.sha256(content).hexdigest()
    samples = [number for number in range(1, 5) if number not in incomplete]
    if not samples or not incomplete:
        raise ValueError("Recovery requires both completed and incomplete repair samples")
    return RecoveredRepairs(
        RecordedStageResponses(
            file_localization=texts[2], symbol_localization=texts[3],
            edit_samples=(RecordedEditSample(texts[4], tuple(texts[n + 4] for n in samples)),),
            regression_exclusions=texts[1], source="recorded recovery of interrupted repair batch",
        ),
        intervals, model_name, {
            "source_run": str(run_directory),
            "source_failure": failure,
            "source_model": model,
            "source_provider": provider,
            "source_provider_settings": settings,
            "completed_sample_numbers": samples,
            "incomplete_sample_numbers": incomplete,
            "saved_response_sha256": response_digests,
            "new_model_calls": 0,
        },
    )


class SavedLocalizationResponses:
    """Use saved answers in order, then delegate repair requests to the live provider."""

    _stages = _LOCALIZATION_STAGES

    def __init__(self, provider, run_directory, task, effective_image_id):
        self._provider = provider
        self.provider_name = provider.provider_name
        self.model = provider.model
        self.settings = provider.settings
        self.replayed = 0
        run_directory = run_directory.resolve()
        _verify_saved_task(run_directory, task, effective_image_id)

        self._calls = []
        for number, stage in enumerate(self._stages, 1):
            call = run_directory / "model-calls" / str(number)
            request = json.loads((call / "request.json").read_bytes())
            response = json.loads((call / "response.json").read_bytes())
            if (
                request.get("stage") != stage
                or request.get("provider_settings") != self.settings
                or response.get("model") != self.model
                or not isinstance(request.get("prompt"), str)
                or not isinstance(response.get("text"), str)
            ):
                raise ValueError(f"Saved {stage} reply does not match this run: {call}")
            self._calls.append((stage, request["prompt"], response, call))

    def complete(self, prompt, *, remaining_seconds=None):
        if self.replayed == len(self._calls):
            return self._provider.complete(prompt, remaining_seconds=remaining_seconds)

        stage, saved_prompt, response, call = self._calls[self.replayed]
        same_prompt = prompt == saved_prompt
        added_guidance_only = stage == "symbol-localization" and prompt == (
            f"{saved_prompt}\n\n{SYMBOL_INSERTION_GUIDANCE}\n"
        )
        edit_guidance_only = (
            stage == "edit-localization"
            and prompt.count(EDIT_COVERAGE_GUIDANCE) == 1
            and prompt.replace(EDIT_COVERAGE_GUIDANCE, "", 1) == saved_prompt
        )
        if not same_prompt and not added_guidance_only and not edit_guidance_only:
            if stage != "regression-selection" or (
                response["text"].strip()
                and sorted(prompt.splitlines()) != sorted(saved_prompt.splitlines())
            ):
                raise ValueError(f"Saved {stage} prompt differs from the current prompt")
            # Public tests may finish in a different order. An empty exclusion
            # list is also valid against any fresh passing-test inventory.
        self.replayed += 1
        return {**response, "replayed_from": str(call), "replayed_prompt_matches": same_prompt}
