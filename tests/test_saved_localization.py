import json
from types import SimpleNamespace

import pytest

from agentless_ml.localization.context import SYMBOL_INSERTION_GUIDANCE
from agentless_ml.localization.edit import EDIT_COVERAGE_GUIDANCE, render_edit_localization_prompt
from agentless_ml.workflow.replay import SavedLocalizationResponses


class FakeModel:
    provider_name = "spook"
    model = "gpt-6-astra"
    settings = {"model": model, "reasoning": "xhigh"}

    def complete(self, prompt, *, remaining_seconds):
        return {"prompt": prompt, "remaining_seconds": remaining_seconds}


def write_json(path, content):
    path.write_text(json.dumps(content), encoding="utf-8")


def test_saved_localization_checks_prompts_and_delegates_only_repairs(tmp_path):
    identity = {
        "instance_id": "task", "base_commit": "pinned",
        "benchmark_revision": "revision", "problem_statement": "description",
    }
    task = SimpleNamespace(**identity)
    provider = FakeModel()
    write_json(tmp_path / "task.json", {**identity, "container_digest": "image"})
    stages = ("regression-selection", "file-localization", "symbol-localization", "edit-localization")
    new_edit_prompt = render_edit_localization_prompt("description", "file.py\n1|value = 1")
    old_edit_prompt = new_edit_prompt.replace(EDIT_COVERAGE_GUIDANCE, "", 1)
    for number, stage in enumerate(stages, 1):
        call = tmp_path / "model-calls" / str(number)
        call.mkdir(parents=True)
        write_json(call / "request.json", {
            "stage": stage,
            "prompt": old_edit_prompt if stage == "edit-localization" else stage,
            "provider_settings": provider.settings,
        })
        write_json(call / "response.json", {
            "text": "" if number == 1 else stage,
            "model": provider.model, "usage": {"input_tokens": 3, "output_tokens": 1},
        })

    with pytest.raises(ValueError, match="environment differs"):
        SavedLocalizationResponses(provider, tmp_path, task, "wrong-image")
    replay = SavedLocalizationResponses(provider, tmp_path, task, "image")
    assert replay.complete("changed regression inventory")["replayed_prompt_matches"] is False
    with pytest.raises(ValueError, match="Saved file-localization prompt differs"):
        replay.complete("changed files")
    assert replay.complete("file-localization")["replayed_prompt_matches"] is True
    with pytest.raises(ValueError, match="Saved symbol-localization prompt differs"):
        replay.complete("different symbol context")
    saved = replay.complete(f"symbol-localization\n\n{SYMBOL_INSERTION_GUIDANCE}\n")
    assert saved["text"] == "symbol-localization"
    assert saved["replayed_prompt_matches"] is False
    with pytest.raises(ValueError, match="Saved edit-localization prompt differs"):
        replay.complete(new_edit_prompt + "\n2|value = 2")
    assert replay.complete(new_edit_prompt)["replayed_prompt_matches"] is False
    assert replay.replayed == 4
    assert replay.complete("new repair", remaining_seconds=10) == {
        "prompt": "new repair", "remaining_seconds": 10,
    }

    first_call = tmp_path / "model-calls" / "1"
    write_json(first_call / "request.json", {
        "stage": "regression-selection", "prompt": "Passing tests\ncheck-a\ncheck-b",
        "provider_settings": provider.settings,
    })
    write_json(first_call / "response.json", {"text": "check-a", "model": provider.model})
    replay = SavedLocalizationResponses(provider, tmp_path, task, "image")
    with pytest.raises(ValueError, match="Saved regression-selection prompt differs"):
        replay.complete("Passing tests\ncheck-a\ncheck-c")
    assert replay.complete("Passing tests\ncheck-b\ncheck-a")["text"] == "check-a"
