"""Text-only Agentless requests through Spook's Chat Completions endpoint."""

import json
import os
import re
import urllib.error
import urllib.request


DEFAULT_SPOOK_MODEL = "gpt-6-astra"
DEFAULT_SPOOK_REASONING = "xhigh"
SPOOK_ENDPOINT = "https://api.spookapi.xyz/v1/chat/completions"


class SpookResponseError(RuntimeError):
    """Spook failed to return a completed response with token usage."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The bearer token is scoped to the configured Spook origin.
        return None


class SpookResponses:
    provider_name = "spook"

    def __init__(
        self, *, model=DEFAULT_SPOOK_MODEL, reasoning=DEFAULT_SPOOK_REASONING, env_file=None
    ):
        self._api_key = os.environ.get("SPOOK_API_KEY", "").strip()
        if not self._api_key and env_file is not None and env_file.is_file():
            for line in env_file.read_text(encoding="utf-8-sig").splitlines():
                match = re.fullmatch(r"\s*(?:export\s+)?SPOOK_API_KEY\s*=\s*(.*?)\s*", line)
                if match:
                    self._api_key = match[1].strip("'\"")
                    break
        if not self._api_key:
            raise ValueError("Set SPOOK_API_KEY in the repository .env or your environment")
        if not model or not model.strip():
            raise ValueError("Expected a Spook model ID")
        self.model = model
        self.reasoning = reasoning
        self._opener = urllib.request.build_opener(_NoRedirect())

    @property
    def settings(self):
        return {
            "provider": self.provider_name,
            "endpoint": SPOOK_ENDPOINT,
            "model": self.model,
            "reasoning": self.reasoning,
        }

    def complete(self, prompt, *, remaining_seconds=None):
        if remaining_seconds is not None and remaining_seconds <= 0:
            raise SpookResponseError("No time remains for a Spook request")
        timeout = min(1200, remaining_seconds) if remaining_seconds is not None else 1200
        request = urllib.request.Request(
            SPOOK_ENDPOINT,
            data=json.dumps({
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "reasoning_effort": self.reasoning,
            }).encode("utf-8"),
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as reply:
                response = json.load(reply)
        except urllib.error.HTTPError as exc:
            raise SpookResponseError(f"Spook request failed with HTTP {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise SpookResponseError(f"Spook response failed ({type(exc).__name__})") from None

        try:
            reported_model = response["model"]
            choice, = response["choices"]
            message = choice["message"]
            if not isinstance(message, dict):
                raise TypeError("expected a message object")
            text = message.get("content")
            finish_reason = choice["finish_reason"]
            raw_usage = response["usage"]
            usage = {
                "input_tokens": raw_usage["prompt_tokens"],
                "output_tokens": raw_usage["completion_tokens"],
            }
        except (KeyError, TypeError, ValueError):
            raise SpookResponseError("Spook returned an invalid completion or usage record") from None
        if reported_model != self.model:
            raise SpookResponseError("Spook response model differs from the requested model")
        if finish_reason != "stop" or (text is not None and not isinstance(text, str)):
            raise SpookResponseError("Spook did not return a completed text response")
        if any(type(count) is not int or count < 0 for count in usage.values()):
            raise SpookResponseError("Spook returned invalid token counts")
        for source, destination in (
            ("prompt_tokens_details", "input_tokens_details"),
            ("completion_tokens_details", "output_tokens_details"),
        ):
            if source in raw_usage:
                usage[destination] = raw_usage[source]
        # Spook omits content when the assistant emits only reasoning. The
        # controller decides which stages allow an empty visible response.
        return {"text": text if text is not None else "", "usage": usage,
                "model": self.model, "reported_model": reported_model}
