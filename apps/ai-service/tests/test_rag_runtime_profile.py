from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ahr.config import Settings
from ahr.processing.llm import LlmClient, LlmConfig, LlmUnavailableError
from ahr.rag import api
from ahr.rag.answer import ANSWER_PROMPT_VERSION
from ahr.rag.embeddings import EmbeddingClient, EmbeddingConfig
from ahr.rag.rerank import RerankClient, RerankConfig
from ahr.rag.runtime_profile import runtime_profile

EMBED = EmbeddingConfig("https://fixture.example/v1", "embedding-secret", "embed")
RERANK = RerankConfig("https://fixture.example/v1", "ranking-secret", "rank")
GENERATION = LlmConfig("https://generation.example/v1", "generation-secret", "primary")


@pytest.fixture
def profile_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AHR_BUILD_REVISION", "a" * 40)
    settings = Settings(internal_service_token="service")
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    monkeypatch.setattr(api, "build_embedder", lambda: EmbeddingClient(EMBED))
    monkeypatch.setattr(api, "build_reranker", lambda: RerankClient(RERANK))
    monkeypatch.setattr(api, "build_llm", lambda: LlmClient(GENERATION))
    app = FastAPI()
    app.include_router(api.profile_router)
    return TestClient(app)


def test_profile_requires_service_credential(
    profile_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected() -> Any:
        pytest.fail("unauthenticated requests must not load provider configuration")

    monkeypatch.setattr(api, "build_llm", unexpected)
    path = "/internal/v1/rag/profile"
    assert profile_client.get(path).status_code == 401
    assert profile_client.get(path, headers={"Authorization": "Bearer viewer"}).status_code == 401


def test_profile_returns_only_nonsecret_configuration(profile_client: TestClient) -> None:
    response = profile_client.get(
        "/internal/v1/rag/profile", headers={"Authorization": "Bearer service"}
    )
    profile = response.json()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert profile["release"] == "a" * 40
    assert profile["generator"] == "primary"
    assert profile["prompt"] == ANSWER_PROMPT_VERSION
    assert len(profile["retrieval"]) == len(profile["generationConfig"]) == 64
    assert "secret" not in response.text
    assert ".example" not in response.text


def test_missing_configuration_is_visible(
    profile_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable() -> LlmClient:
        raise LlmUnavailableError("details from provider setup")

    monkeypatch.setenv("AHR_BUILD_REVISION", "latest")
    monkeypatch.setattr(api, "build_llm", unavailable)
    response = profile_client.get(
        "/internal/v1/rag/profile", headers={"Authorization": "Bearer service"}
    )
    assert response.status_code == 200
    assert response.json()["release"] is None
    assert response.json()["generator"] is None
    assert response.json()["generationConfig"] is None
    assert "details" not in response.text


def test_fingerprints_detect_route_and_retrieval_changes_without_using_keys() -> None:
    baseline = runtime_profile(EmbeddingClient(EMBED), RerankClient(RERANK), LlmClient(GENERATION))
    switched = runtime_profile(
        EmbeddingClient(replace(EMBED, dimensions=64)),
        RerankClient(RERANK),
        LlmClient(replace(GENERATION, base_url="https://other.example/v1")),
    )
    assert switched.retrieval != baseline.retrieval
    assert switched.generationConfig != baseline.generationConfig
    rotated = runtime_profile(
        EmbeddingClient(replace(EMBED, api_key="new-key")),
        RerankClient(RERANK),
        LlmClient(replace(GENERATION, api_key="new-key")),
    )
    assert rotated == baseline
    assert runtime_profile(EmbeddingClient(EMBED), None, None).retrieval is None
