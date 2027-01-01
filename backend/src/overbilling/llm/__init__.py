"""Language model and embedding providers."""

from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeVar

from langchain_core.messages import AIMessage, BaseMessage
from pydantic import BaseModel

from overbilling.settings import Settings

Tier = Literal["cheap", "strong"]
# per call, hidden reasoning included
MAX_OUTPUT_TOKENS = 8000
# the client's own retries of a structured call, each of which may be billed
MAX_RETRIES = 2
T = TypeVar("T", bound=BaseModel)
# Set by a caller with a deadline; the request is given no longer than this.
request_timeout: ContextVar[float | None] = ContextVar("request_timeout", default=None)


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0


class SchemaFailure(Exception):
    """The model answered, but not in the shape asked for. No usage means it was not reported."""

    def __init__(self, message: str, usage: Usage | None) -> None:
        super().__init__(message)
        self.usage = usage


class LLM(Protocol):
    id: str
    label: str
    cacheable: bool

    def model(self, tier: Tier) -> str: ...

    def structured(
        self, task: str, tier: Tier, payload: dict[str, Any], schema: type[T]
    ) -> tuple[T, Usage]: ...

    def next_action(
        self, messages: Sequence[BaseMessage], tools: Sequence[Any]
    ) -> tuple[AIMessage, Usage]: ...


def make_llm(settings: Settings) -> LLM:
    from overbilling.llm.openai_provider import OpenAIProvider
    from overbilling.llm.scripted import ScriptedProvider

    return OpenAIProvider(settings) if settings.provider == "openai" else ScriptedProvider()
