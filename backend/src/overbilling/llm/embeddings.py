import hashlib
import math
import re

from langchain_openai import OpenAIEmbeddings

from overbilling.settings import Settings

DIMENSIONS = 1536
SCRIPTED_MODEL = f"scripted-hash-{DIMENSIONS}"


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
    if settings.provider == "scripted":
        return [_hashed_bag_of_words(text) for text in texts]
    client = OpenAIEmbeddings(
        model=settings.embedding_model,
        dimensions=DIMENSIONS,
        openai_api_key=settings.openai_api_key,
    )
    return client.embed_documents(texts)
