"""Reuse the complete pre-repair prefix of a saved live batch run."""

import json

from agentless_ml.localization.context import SYMBOL_INSERTION_GUIDANCE
from agentless_ml.localization.edit import EDIT_COVERAGE_GUIDANCE


class SavedLocalizationResponses:
    """Use saved answers in order, then delegate repair requests to the live provider."""

    _stages = ("regression-selection", "file-localization", "symbol-localization", "edit-localization")

    def __init__(self, provider, run_directory, task, effective_image_id):
        self._provider = provider
        self.provider_name = provider.provider_name
        self.model = provider.model
        self.settings = provider.settings
        self.replayed = 0
        run_directory = run_directory.resolve()
        saved_task = json.loads((run_directory / "task.json").read_bytes())
        expected = {
            "instance_id": task.instance_id,
            "base_commit": task.base_commit,
            "benchmark_revision": task.benchmark_revision,
            "container_digest": effective_image_id,
            "problem_statement": task.problem_statement,
        }
        if any(saved_task.get(key) != value for key, value in expected.items()):
            raise ValueError(f"Saved localization task or environment differs: {run_directory}")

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
