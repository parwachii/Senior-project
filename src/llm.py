"""The only module that talks to the LLM provider."""

import os
import re
from collections.abc import Callable
from typing import Protocol, TypeVar

import openai
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

MAX_ATTEMPTS = 3


class LLMError(Exception):
    """The provider failed, or kept returning unusable output."""


class LLMClient(Protocol):
    model: str

    def complete(self, messages: list[dict[str, str]]) -> str: ...


class OpenAIClient:
    """Works with any OpenAI-compatible provider. The SDK retries network errors."""

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self.model = model
        self._client = openai.OpenAI(base_url=base_url, api_key=api_key, timeout=120)

    @classmethod
    def from_env(cls) -> "OpenAIClient":
        names = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
        values = [os.environ.get(name, "").strip() for name in names]
        missing = [name for name, value in zip(names, values) if not value]
        if missing:
            raise LLMError(f"missing settings in .env: {', '.join(missing)}")
        return cls(*values)

    def complete(self, messages: list[dict[str, str]]) -> str:
        try:
            response = self._client.chat.completions.create(model=self.model, messages=messages)
        except openai.OpenAIError as exc:
            raise LLMError(f"model call failed: {exc}") from exc
        content = response.choices[0].message.content if response.choices else None
        # Some local models put their private reasoning in the reply.
        text = re.sub(r"<think>.*?</think>", "", content or "", flags=re.DOTALL).strip()
        if not text:
            raise LLMError("the model returned an empty reply")
        return text


def complete_json(
    client: LLMClient,
    messages: list[dict[str, str]],
    schema: type[T],
    check: Callable[[T], None] = lambda _: None,
) -> T:
    """Get a reply matching `schema`, showing the model its mistake on each retry.

    `check` raises ValueError for problems the schema alone cannot catch.
    Plain prompting is used, not a JSON mode, because support varies by provider.
    """
    messages = list(messages)
    error: ValueError | None = None
    for _ in range(MAX_ATTEMPTS):
        reply = client.complete(messages)
        try:
            # Tolerate code fences and chatter around the object.
            result = schema.model_validate_json(reply[reply.find("{") : reply.rfind("}") + 1])
            check(result)
            return result
        except ValueError as exc:  # includes pydantic's ValidationError
            error = exc
            messages += [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": f"Invalid: {exc}\nReply with only the corrected JSON."},
            ]
    raise LLMError(f"no valid {schema.__name__} after {MAX_ATTEMPTS} attempts: {error}")
