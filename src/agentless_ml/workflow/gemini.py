"""Text-only Agentless requests through Gemini's OpenAI-compatible endpoint."""

from .chat_completions import ChatCompletionsResponses, configured_api_key


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class GeminiResponseError(RuntimeError):
    """Gemini failed to return a completed response with token usage."""


class GeminiResponses(ChatCompletionsResponses):
    provider_name = "gemini"
    display_name = "Gemini"
    endpoint = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    response_error = GeminiResponseError

    def __init__(self, *, model=DEFAULT_GEMINI_MODEL, reasoning=None, env_file=None):
        if model != DEFAULT_GEMINI_MODEL:
            raise ValueError(f"The Gemini provider currently supports {DEFAULT_GEMINI_MODEL}")
        if reasoning is not None:
            raise ValueError("Omit --reasoning to use Gemini Flash-Lite's default")
        key = configured_api_key("GEMINI_API_KEY", env_file) or configured_api_key(
            "GOOGLE_API_KEY", env_file
        )
        if not key:
            raise ValueError("Set GEMINI_API_KEY or GOOGLE_API_KEY in Agentless-ML's .env or environment")
        super().__init__(key, model, reasoning)
