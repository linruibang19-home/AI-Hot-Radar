from __future__ import annotations

import os
from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import UUID

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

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
        None,
        None,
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
    assert snapshot.traces == []
    assert not any(snapshot.cacheCounts.model_dump().values())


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
        {"exact": 2, "semantic": 1, "refresh": 4, "legacy": 6},
        [
            {
                "queryId": "12345678-1234-4abc-8abc-1234567890ab",
                "originId": None,
                "completedAt": STAMP,
                "mode": "semantic",
                "status": "ANSWERED",
                "execution": "cached",
                "lookup": 17,
                "candidates": 0,
                "total": 20,
                "retrieval": 3800,
                "stages": {"generate": 4000, "private": 30},
                "request_id": "internal-only",
            }
        ],
    )
    monkeypatch.setattr(psycopg, "connect", connect)
    response = client.get(PATH, headers=HEADERS)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["generated"] is None
    assert response.json()["cacheCounts"] == {
        "exact": 2,
        "semantic": 1,
        "refresh": 4,
        "legacy": 6,
        "unknown": 0,
        "miss": 0,
    }
    assert response.json()["traces"][0]["stages"] == {"lookup": 17}
    assert "internal-only" not in response.text and "private" not in response.text
    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]


def test_cache_cohorts_and_trace_links_in_postgres() -> None:
    port = os.getenv("AHR_OPERATIONS_TEST_PORT")
    if not port:
        pytest.skip("Set AHR_OPERATIONS_TEST_PORT on an isolated loopback PostgreSQL database")
    with (
        psycopg.connect(host="127.0.0.1", port=int(port), connect_timeout=5) as conn,
        conn.transaction(force_rollback=True),
    ):
        conn.execute("SET LOCAL search_path = pg_temp")
        conn.execute(
            "CREATE TEMP TABLE rag_query (id uuid PRIMARY KEY, status text, "
            "completed_at timestamptz, model_meta jsonb, metrics jsonb)"
        )
        conn.execute("CREATE TEMP TABLE rag_trace (rag_query_id uuid)")

        def snapshot():
            return model_operations_summary(conn, None, standby_limit=0)

        assert not snapshot().traces
        origin = UUID(int=1)
        conn.execute("INSERT INTO rag_trace VALUES (%s)", (origin,))

        def add(key, cache, *, age=1, status="ANSWERED"):
            metrics = {
                "cache": cache,
                "execution": {"candidate_count": 0},
                "total_ms": 250,
                "stages_ms": {"generate": 130, "dense": 0, "support": -1, "private": 8},
            }
            conn.execute(
                "INSERT INTO rag_query VALUES (%s, %s, now() - make_interval(days => %s), "
                "'{}', %s)",
                (UUID(int=key), status, age, Jsonb(metrics)),
            )

        add(1, {"outcome": "miss"}, age=35)  # older than the stats window
        hit = {"outcome": "exact", "bypassed": False, "lookup_ms": 4}
        add(2, {**hit, "replayOf": str(origin)})
        add(3, {**hit, "outcome": "semantic", "replayOf": str(origin)})
        add(4, {"outcome": "miss", "bypassed": True})
        add(5, {"outcome": "miss", "bypassed": False}, status="REFUSED")
        add(6, {"outcome": "miss"})
        add(7, {})
        add(8, {**hit, "replayOf": "invalid"})
        add(9, {**hit, "replayOf": str(UUID(int=4))})  # no stored trace
        add(10, {**hit, "replayOf": str(UUID(int=2))})  # a replay, not an original
        view = snapshot()
        assert view.cacheCounts.model_dump() == {
            "exact": 4,
            "semantic": 1,
            "refresh": 1,
            "miss": 1,
            "legacy": 1,
            "unknown": 1,
        }
        assert view.latency.samples == 3  # old and refreshed misses still count toward latency
        rows = {r.queryId: r for r in view.traces}
        for i in (2, 3):
            assert rows[UUID(int=i)].originId == origin
            assert rows[UUID(int=i)].stages == {"lookup": 4}
        for i in (8, 9, 10):
            assert rows[UUID(int=i)].originId is None
        assert rows[UUID(int=4)].stages == {"generate": 130, "dense": 0}
        assert rows[UUID(int=5)].status == "refused"
        for key in range(11, 20):
            add(key, {"outcome": "miss", "bypassed": False})
        capped = snapshot()
        assert len(capped.traces) == 12 and capped.traces[0].queryId == UUID(int=19)
        assert capped.cacheCounts.miss == 10
