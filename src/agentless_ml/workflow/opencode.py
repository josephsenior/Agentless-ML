"""Text-only requests to the OpenCode Console free DeepSeek model."""

import json
import os
from pathlib import Path

from .chat_completions import ChatCompletionsResponses, configured_api_key


DEFAULT_OPENCODE_MODEL = "deepseek-v4.1-flash-free"


class OpenCodeResponseError(RuntimeError):
    """OpenCode failed to return a completed response with token usage."""


class OpenCodeResponses(ChatCompletionsResponses):
    provider_name = "opencode"
    display_name = "OpenCode"
    endpoint = "https://opencode.ai/inference/openai/v1/chat/completions"
    response_error = OpenCodeResponseError

    def __init__(self, *, model=DEFAULT_OPENCODE_MODEL, reasoning=None, env_file=None):
        if model != DEFAULT_OPENCODE_MODEL:
            raise ValueError(f"The free OpenCode provider requires model {DEFAULT_OPENCODE_MODEL}")
        if reasoning not in (None, "low", "high"):
            raise ValueError("Use low or high reasoning for OpenCode, or omit the effort")
        key = configured_api_key("OPENCODE_API_KEY", env_file) or _saved_opencode_key()
        if not key:
            raise ValueError("Connect OpenCode or set OPENCODE_API_KEY in the repository .env")
        super().__init__(key, model, reasoning)


def _saved_opencode_key():
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    try:
        auth = json.loads((data / "opencode" / "auth.json").read_bytes())
        entry = auth["opencode"]
        key = entry["key"]
        if entry["type"] == "api" and isinstance(key, str):
            return key.strip()
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return ""
