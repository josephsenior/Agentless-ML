import io
import json

import pytest

from agentless_ml.workflow.gemini import DEFAULT_GEMINI_MODEL, GeminiResponses


def test_gemini_flash_lite_uses_google_endpoint_and_normalizes_usage(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("GOOGLE_API_KEY=example-key\n", encoding="utf-8")
    provider = GeminiResponses(env_file=env)

    def respond(request, *, timeout):
        assert request.full_url == (
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        )
        assert request.get_header("Authorization") == "Bearer example-key"
        assert timeout == 15
        assert json.loads(request.data) == {
            "model": DEFAULT_GEMINI_MODEL,
            "messages": [{"role": "user", "content": "Reply with OK."}],
        }
        return io.StringIO(json.dumps({
            "model": DEFAULT_GEMINI_MODEL,
            "choices": [{"finish_reason": "stop", "message": {"content": "OK"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 1},
        }))

    monkeypatch.setattr(provider._opener, "open", respond)
    assert provider.complete("Reply with OK.", remaining_seconds=15)["usage"] == {
        "input_tokens": 7, "output_tokens": 1,
    }
    assert "example-key" not in str(provider.settings)
    with pytest.raises(ValueError, match="currently supports"):
        GeminiResponses(model="gemini-3.5-flash", env_file=env)
