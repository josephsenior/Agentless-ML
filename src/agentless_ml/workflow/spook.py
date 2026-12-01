"""Text-only Agentless requests through Spook's Chat Completions endpoint."""

from .chat_completions import ChatCompletionsResponses, configured_api_key


DEFAULT_SPOOK_MODEL = "gpt-6-astra"
DEFAULT_SPOOK_REASONING = "xhigh"
SPOOK_ENDPOINT = "https://api.spookapi.xyz/v1/chat/completions"


class SpookResponseError(RuntimeError):
    """Spook failed to return a completed response with token usage."""


class SpookResponses(ChatCompletionsResponses):
    provider_name = "spook"
    display_name = "Spook"
    endpoint = SPOOK_ENDPOINT
    response_error = SpookResponseError

    def __init__(
        self, *, model=DEFAULT_SPOOK_MODEL, reasoning=DEFAULT_SPOOK_REASONING, env_file=None
    ):
        key = configured_api_key("SPOOK_API_KEY", env_file)
        if not key:
            raise ValueError("Set SPOOK_API_KEY in the repository .env or your environment")
        if not model or not model.strip():
            raise ValueError("Expected a Spook model ID")
        super().__init__(key, model, reasoning)
