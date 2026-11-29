import io
import json

import pytest

from agentless_ml.workflow.spook import SPOOK_ENDPOINT, SpookResponseError, SpookResponses


@pytest.mark.parametrize("message", [
    {"role": "assistant", "content": ""},
    {"role": "assistant", "content": None},
    {"role": "assistant", "reasoning_content": "internal reasoning"},
])
def test_spook_sends_astra_xhigh_and_translates_usage(monkeypatch, tmp_path, message):
    monkeypatch.delenv("SPOOK_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text('export SPOOK_API_KEY="test-key"\n', encoding="utf-8")
    provider = SpookResponses(env_file=env_file)

    def open_reply(request, *, timeout):
        assert request.full_url == SPOOK_ENDPOINT
        assert request.get_header("Authorization") == "Bearer test-key"
        assert timeout == 42
        assert json.loads(request.data) == {
            "model": "gpt-6-astra",
            "reasoning_effort": "xhigh",
            "messages": [{"role": "user", "content": "a stage prompt"}],
        }
        return io.StringIO(json.dumps({
            "model": "gpt-6-astra",
            "choices": [{"finish_reason": "stop", "message": message}],
            "usage": {
                "prompt_tokens": 20,
                "completion_tokens": 5,
                "prompt_tokens_details": {"cached_tokens": 8},
            },
        }))

    monkeypatch.setattr(provider._opener, "open", open_reply)
    reply = provider.complete("a stage prompt", remaining_seconds=42)
    assert reply["text"] == ""
    assert reply["usage"] == {
        "input_tokens": 20, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 8},
    }
    assert "test-key" not in str(provider.settings)


@pytest.mark.parametrize(("finish_reason", "model", "completion_tokens", "message"), [
    ("length", "gpt-6-astra", 5, "completed text"),
    ("stop", "different-model", 5, "requested model"),
    ("stop", "gpt-6-astra", None, "token counts"),
])
def test_spook_rejects_unusable_or_mismatched_responses(
    monkeypatch, finish_reason, model, completion_tokens, message
):
    monkeypatch.setenv("SPOOK_API_KEY", "test-key")
    provider = SpookResponses()
    response = {
        "model": model,
        "choices": [{"finish_reason": finish_reason, "message": {"content": "text"}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": completion_tokens},
    }
    monkeypatch.setattr(provider._opener, "open", lambda *a, **kw: io.StringIO(json.dumps(response)))
    with pytest.raises(SpookResponseError, match=message):
        provider.complete("a stage prompt")
