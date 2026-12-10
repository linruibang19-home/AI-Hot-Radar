from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ahr.config import Settings
from ahr.processing.llm import LlmClient
from ahr.rag import api
from ahr.rag.model_operations import model_operations_summary

STAMP = datetime(2026, 12, 11, tzinfo=UTC)
PATH = "/internal/v1/rag/model-operations"
HEADERS = {"Authorization": "Bearer model-ops-fixture"}


@pytest.mark.parametrize(
    ("model", "version", "route"),
    [
        ("primary", "4", "primary"),
        ("fallback", "4", "standby"),
        ("fallback", "3", "unconfirmed"),
        ("fallback", None, "unconfirmed"),
        ("other", "4", "unconfirmed"),
    ],
)
def test_attribution_requires_matching_model_and_config_version(
    model: str, version: str | None, route: str
) -> None:
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (
        STAMP,
        model,
        STAMP,
        version,
        "archive",
        STAMP,
        2,
        150,
        195.5,
    )
    llm = MagicMock(spec=LlmClient)
    llm.model_name = "primary"
    llm.standby_model_name = "fallback"
    llm.model_config_version = 4
    snapshot = model_operations_summary(connection, llm, standby_limit=0)
    assert snapshot.primaryModel == "primary"
    assert snapshot.standbyModel == "fallback"
    assert snapshot.standbyDailyLimit == 0
    assert snapshot.generated is not None
    assert snapshot.generated.route == route
    assert snapshot.cached is not None
    assert snapshot.cached.originalModel == "archive"
    assert snapshot.latency.p95Ms == 196


def test_empty_snapshot_keeps_latency_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (
        STAMP,
        None,
        None,
        None,
        None,
        None,
        0,
        None,
        None,
    )
    monkeypatch.setenv("RAG_SLO_MIN_SAMPLES", "7")
    monkeypatch.setenv("RAG_SLO_TOTAL_P95_MS", "12000")
    snapshot = model_operations_summary(connection, None, standby_limit=0)
    assert snapshot.generated is snapshot.cached is None
    assert snapshot.latency.samples == 0
    assert snapshot.latency.p50Ms is snapshot.latency.p95Ms is None
    assert snapshot.latency.minimumSamples == 7
    assert snapshot.latency.sloP95Ms == 12000


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    settings = Settings(internal_service_token="model-ops-fixture")
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    monkeypatch.setattr(api, "build_llm", lambda: None)
    app = FastAPI()
    app.include_router(api.profile_router)
    return TestClient(app)


def test_endpoint_denies_before_read_and_masks_database_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = MagicMock(side_effect=psycopg.OperationalError("private database diagnostic"))
    monkeypatch.setattr(psycopg, "connect", connect)
    assert client.get(PATH).status_code == 401
    connect.assert_not_called()
    response = client.get(PATH, headers=HEADERS)
    assert response.status_code == 503
    assert response.json() == {"detail": "model operations unavailable"}


def test_endpoint_is_read_only_on_success(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = MagicMock()
    connection = connect.return_value.__enter__.return_value
    connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (
        STAMP,
        None,
        None,
        None,
        None,
        None,
        0,
        None,
        None,
    )
    monkeypatch.setattr(psycopg, "connect", connect)
    response = client.get(PATH, headers=HEADERS)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["generated"] is None
    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]
