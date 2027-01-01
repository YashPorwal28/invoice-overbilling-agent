from collections.abc import Sequence
from typing import Any

import httpx
import openai
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from overbilling.llm import (
    MAX_OUTPUT_TOKENS,
    MAX_RETRIES,
    SchemaFailure,
    T,
    Tier,
    Usage,
    prompts,
    request_timeout,
)
from overbilling.settings import Settings

TIMEOUT_SECONDS = 60


def _usage(message: AIMessage) -> Usage:
    usage = message.usage_metadata
    if usage is None:
        return Usage()
    cached = usage.get("input_token_details", {}).get("cache_read", 0)
    return Usage(usage["input_tokens"], usage["output_tokens"], cached)


def _billed(
    error: openai.LengthFinishReasonError | openai.ContentFilterFinishReasonError,
) -> Usage | None:
    used = error.completion.usage if error.completion else None
    return Usage(used.prompt_tokens, used.completion_tokens) if used else None


class OpenAIProvider:
    id = "openai"
    label = "OpenAI"
    cacheable = True

    def __init__(self, settings: Settings, http_client: httpx.Client | None = None) -> None:
        self._models: dict[Tier, str] = {
            "cheap": settings.llm_cheap_model,
            "strong": settings.llm_strong_model,
        }

        def chat(name: str, retries: int) -> ChatOpenAI:
            # No temperature: the current models are reasoning models.
            return ChatOpenAI(
                model=name,
                api_key=settings.openai_api_key,
                timeout=TIMEOUT_SECONDS,
                max_retries=retries,
                max_completion_tokens=MAX_OUTPUT_TOKENS,
                http_client=http_client,
            )

        self._chats = {tier: chat(name, MAX_RETRIES) for tier, name in self._models.items()}
        # a retry would run past the investigation's deadline
        self._investigator = chat(self._models["strong"], 0)

    def model(self, tier: Tier) -> str:
        return self._models[tier]

    def structured(
        self, task: str, tier: Tier, payload: dict[str, Any], schema: type[T]
    ) -> tuple[T, Usage]:
        system, user = prompts.render(task, payload)
        chat = self._chats[tier].with_structured_output(
            schema.model_json_schema(), method="json_schema", strict=True, include_raw=True
        )
        try:
            result: Any = chat.invoke([SystemMessage(system), HumanMessage(user)])
        except openai.LengthFinishReasonError as error:
            raise SchemaFailure(f"{task}: the answer was cut off", _billed(error)) from error
        except openai.ContentFilterFinishReasonError as error:
            raise SchemaFailure(f"{task}: the answer was filtered", _billed(error)) from error
        usage = _usage(result["raw"])
        if result["parsing_error"] is not None or result["parsed"] is None:
            raise SchemaFailure(f"{task}: the answer was not valid JSON for the schema", usage)
        try:
            return schema.model_validate(result["parsed"]), usage
        except ValidationError as error:
            raise SchemaFailure(f"{task}: {error.error_count()} schema errors", usage) from error

    def next_action(
        self, messages: Sequence[BaseMessage], tools: Sequence[Any]
    ) -> tuple[AIMessage, Usage]:
        chat = self._investigator.bind_tools(
            list(tools), tool_choice="required", parallel_tool_calls=False
        )
        remaining = request_timeout.get()
        limit = TIMEOUT_SECONDS if remaining is None else min(remaining, TIMEOUT_SECONDS)
        reply = chat.invoke(list(messages), timeout=limit)
        assert isinstance(reply, AIMessage)
        return reply, _usage(reply)
