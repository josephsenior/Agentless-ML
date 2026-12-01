import io
import json
import urllib.error

import pytest

from agentless_ml.workflow.opencode import OpenCodeResponseError, OpenCodeResponses


def test_free_opencode_sends_one_text_prompt_and_reports_usage(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    auth = tmp_path / "opencode" / "auth.json"
    auth.parent.mkdir()
    auth.write_text('{"opencode":{"type":"api","key":"test-key"}}', encoding="utf-8")
    provider = OpenCodeResponses()

    def open_reply(request, *, timeout):
        assert request.full_url == "https://opencode.ai/inference/openai/v1/chat/completions"
        assert request.get_header("Authorization") == "Bearer test-key"
        assert timeout == 42
        assert json.loads(request.data) == {
            "model": "deepseek-v4.1-flash-free",
            "messages": [{"role": "user", "content": "stage prompt"}],
        }
        return io.StringIO(json.dumps({
            "model": provider.model,
            "choices": [{"finish_reason": "stop", "message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5},
        }))

    monkeypatch.setattr(provider._opener, "open", open_reply)
    reply = provider.complete("stage prompt", remaining_seconds=42)
    assert reply["text"] == "OK"
    assert reply["usage"] == {"input_tokens": 20, "output_tokens": 5}
    assert "test-key" not in str(provider.settings)


def test_free_opencode_rejects_paid_model_and_surfaces_access_denial(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")
    with pytest.raises(ValueError, match="requires model"):
        OpenCodeResponses(model="deepseek-v4.1-flash")
    provider = OpenCodeResponses()

    def reject(request, *, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", None, None)

    monkeypatch.setattr(provider._opener, "open", reject)
    with pytest.raises(OpenCodeResponseError, match="HTTP 403"):
        provider.complete("stage prompt")
