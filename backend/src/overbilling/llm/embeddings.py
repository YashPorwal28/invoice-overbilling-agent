import hashlib
import math
import re
from contextvars import ContextVar

from langchain_openai import OpenAIEmbeddings

from overbilling.settings import Settings

DIMENSIONS = 1536
SCRIPTED_MODEL = f"scripted-hash-{DIMENSIONS}"
# A run sets this to a list to collect the tokens of its embedding calls.
tokens_used: ContextVar[list[int] | None] = ContextVar("tokens_used", default=None)


def embedding_model() -> str:
    settings = Settings()
    return settings.embedding_model if settings.provider == "openai" else SCRIPTED_MODEL


def _hashed_bag_of_words(text: str) -> list[float]:
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        digest = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest())
        vector[digest % DIMENSIONS] += 1.0
    length = math.hypot(*vector) or 1.0
    return [value / length for value in vector]


def embed(texts: list[str]) -> list[list[float]]:
    settings = Settings()
    used = tokens_used.get()
    if settings.provider == "scripted":
        if used is not None:
            used.append(0)
        return [_hashed_bag_of_words(text) for text in texts]
    client = OpenAIEmbeddings(
        model=settings.embedding_model,
        dimensions=DIMENSIONS,
        openai_api_key=settings.openai_api_key,
    )
    # the client underneath, because embed_documents drops the token count
    response = client.client.create(
        input=texts, model=settings.embedding_model, dimensions=DIMENSIONS
    )
    if used is not None:
        used.append(response.usage.prompt_tokens)
    return [item.embedding for item in response.data]
