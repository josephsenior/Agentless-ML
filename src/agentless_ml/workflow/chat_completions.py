"""Shared transport for text-only Chat Completions providers."""

import json
import os
import re
import urllib.error
import urllib.request


def configured_api_key(name, env_file):
    key = os.environ.get(name, "").strip()
    if not key and env_file is not None and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(rf"\s*(?:export\s+)?{name}\s*=\s*(.*?)\s*", line)
            if match:
                return match[1].strip("'\"")
    return key


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The bearer token is scoped to the configured provider origin.
        return None


class ChatCompletionsResponses:
    def __init__(self, api_key, model, reasoning):
        self._api_key = api_key
        self.model = model
        self.reasoning = reasoning
        self._opener = urllib.request.build_opener(_NoRedirect())

    @property
    def settings(self):
        return {
            "provider": self.provider_name,
            "endpoint": self.endpoint,
            "model": self.model,
            "reasoning": self.reasoning,
        }

    def complete(self, prompt, *, remaining_seconds=None):
        if remaining_seconds is not None and remaining_seconds <= 0:
            raise self.response_error(f"No time remains for a {self.display_name} request")
        timeout = min(1200, remaining_seconds) if remaining_seconds is not None else 1200
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps({
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                **({"reasoning_effort": self.reasoning} if self.reasoning is not None else {}),
            }).encode("utf-8"),
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as reply:
                response = json.load(reply)
        except urllib.error.HTTPError as exc:
            raise self.response_error(f"{self.display_name} request failed with HTTP {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise self.response_error(f"{self.display_name} response failed ({type(exc).__name__})") from None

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
            raise self.response_error(f"{self.display_name} returned an invalid completion or usage record") from None
        if reported_model != self.model:
            raise self.response_error(f"{self.display_name} response model differs from the requested model")
        if finish_reason != "stop" or (text is not None and not isinstance(text, str)):
            raise self.response_error(f"{self.display_name} did not return a completed text response")
        if any(type(count) is not int or count < 0 for count in usage.values()):
            raise self.response_error(f"{self.display_name} returned invalid token counts")
        for source, destination in (
            ("prompt_tokens_details", "input_tokens_details"),
            ("completion_tokens_details", "output_tokens_details"),
        ):
            if source in raw_usage:
                usage[destination] = raw_usage[source]
        # Some providers omit content when the assistant emits only reasoning. The
        # controller decides which stages allow an empty visible response.
        return {"text": text if text is not None else "", "usage": usage,
                "model": self.model, "reported_model": reported_model}
