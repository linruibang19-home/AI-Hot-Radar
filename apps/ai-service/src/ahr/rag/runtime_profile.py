"""Non-secret runtime identity shared by the read interface and evaluation artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import re
from urllib.parse import urlsplit

from pydantic import BaseModel

from ahr.processing.llm import LlmClient
from ahr.rag.answer import ANSWER_PROMPT_VERSION
from ahr.rag.embeddings import EmbeddingClient
from ahr.rag.rerank import RerankClient


class RagProfile(BaseModel):
    release: str | None
    generator: str | None
    generationConfig: str | None
    prompt: str | None
    retrieval: str | None


def _known_endpoint(value: str) -> str | None:
    try:
        url = urlsplit(value)
        if (
            url.scheme in {"http", "https"}
            and url.hostname
            and url.username is None
            and url.password is None
            and not url.query
            and not url.fragment
        ):
            return url.geturl().rstrip("/")
    except ValueError:
        pass
    return None


def _fingerprint(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def runtime_profile(
    embedder: EmbeddingClient | None, reranker: RerankClient | None, llm: LlmClient | None
) -> RagProfile:
    revision = os.environ.get("AHR_BUILD_REVISION", "")
    release = revision if re.fullmatch(r"(?!0{40})[0-9a-f]{40}", revision) else None
    retrieval = None
    if embedder is not None and reranker is not None:
        embedding, ranking = embedder.config, reranker.config
        embedding_endpoint = _known_endpoint(embedding.base_url)
        ranking_endpoint = _known_endpoint(ranking.base_url)
        if embedding_endpoint and ranking_endpoint:
            retrieval = _fingerprint(
                embedding_endpoint,
                embedding.model,
                embedding.dimensions,
                embedding.timeout_seconds,
                embedding.max_attempts,
                ranking_endpoint,
                ranking.model,
                ranking.timeout_seconds,
                ranking.max_attempts,
            )

    generation = None
    if llm is not None:
        base_url, config = llm.generation_route
        endpoint = _known_endpoint(base_url)
        if endpoint:
            generation = _fingerprint(endpoint, config)

    return RagProfile(
        release=release,
        generator=llm.model_name if llm is not None else None,
        generationConfig=generation,
        prompt=ANSWER_PROMPT_VERSION,
        retrieval=retrieval,
    )
