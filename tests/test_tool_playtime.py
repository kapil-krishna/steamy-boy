import json
from collections.abc import Iterator
from typing import Any, cast

import psycopg
import pytest
from steam_payloads import review_json

from steamy_boy import store
from steamy_boy.steam.models import SteamReview
from steamy_boy.tools.playtime import SPEC, PlaytimeArgs, run

APP_ID = 2742830
OTHER_APP_ID = 646570

NO_DB = cast(psycopg.Connection, object())
"""Passed where the tool must fail validation before it ever touches the database."""


# --- Spec and argument validation (no database) ---------------------------------------


def test_spec_describes_the_tool_with_the_args_schema():
    assert SPEC.name == "sentiment_by_playtime"
    assert "TODO" not in SPEC.description
    assert SPEC.parameters == PlaytimeArgs.model_json_schema()
    assert "bucket_edges_hours" in SPEC.parameters["properties"]


def test_args_default_to_the_standard_buckets():
    args = PlaytimeArgs.model_validate_json("{}")

    assert args.bucket_edges_hours == [2, 10, 50, 100]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "arguments",
    [
        "not json",
        '{"bucket_edges_hours": "ten"}',
        '{"bucket_edges_hours": []}',
        '{"bucket_edges_hours": [0, 10]}',
        '{"bucket_edges_hours": [10, 2]}',
        '{"bucket_edges_hours": [5, 5]}',
        '{"bucket_edges_hours": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]}',
    ],
)
def test_invalid_arguments_return_an_error_the_model_can_read(arguments):
    result = json.loads(run(NO_DB, APP_ID, arguments))

    assert result["error"]


# --- SQL (needs Postgres) -------------------------------------------------------------


@pytest.fixture
def db(conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    conn.execute("TRUNCATE reviews")
    yield conn


def add_review(
    conn: psycopg.Connection,
    review_id: int,
    *,
    hours: float | None,
    positive: bool,
    app_id: int = APP_ID,
) -> None:
    author: dict[str, Any] = {"num_reviews": 1, "playtime_forever": 0, "playtime_last_two_weeks": 0}
    if hours is not None:
        author["playtime_at_review"] = int(hours * 60)
    payload = review_json(str(review_id), author=author, voted_up=positive)
    store.upsert_reviews(conn, app_id, [SteamReview.model_validate(payload)])


def buckets(result_json: str) -> list[tuple[str, int, int, float | None]]:
    result = json.loads(result_json)
    return [(b["label"], b["reviews"], b["positive"], b["positive_pct"]) for b in result["buckets"]]


@pytest.mark.integration
def test_default_buckets_count_reviews_and_positive_share(db):
    add_review(db, 1, hours=1, positive=False)
    add_review(db, 2, hours=1.5, positive=True)
    add_review(db, 3, hours=2, positive=True)  # exactly on an edge: belongs to 2-10h
    add_review(db, 4, hours=30, positive=True)
    add_review(db, 5, hours=30, positive=True)
    add_review(db, 6, hours=30, positive=False)
    add_review(db, 7, hours=250, positive=True)

    result = run(db, APP_ID, "{}")

    assert buckets(result) == [
        ("under 2h", 2, 1, 50.0),
        ("2-10h", 1, 1, 100.0),
        ("10-50h", 3, 2, 66.7),
        ("50-100h", 0, 0, None),
        ("100h+", 1, 1, 100.0),
    ]
    parsed = json.loads(result)
    assert parsed["app_id"] == APP_ID
    assert (parsed["buckets"][0]["min_hours"], parsed["buckets"][0]["max_hours"]) == (0, 2)
    assert (parsed["buckets"][-1]["min_hours"], parsed["buckets"][-1]["max_hours"]) == (100, None)


@pytest.mark.integration
def test_custom_buckets(db):
    add_review(db, 1, hours=5, positive=True)
    add_review(db, 2, hours=40, positive=False)

    result = run(db, APP_ID, '{"bucket_edges_hours": [20]}')

    assert buckets(result) == [("under 20h", 1, 1, 100.0), ("20h+", 1, 0, 0.0)]


@pytest.mark.integration
def test_leaves_out_deleted_reviews_and_other_games(db):
    add_review(db, 1, hours=5, positive=True)
    add_review(db, 2, hours=5, positive=False)
    add_review(db, 3, hours=5, positive=False, app_id=OTHER_APP_ID)
    store.mark_reviews_deleted(db, [2])

    result = run(db, APP_ID, '{"bucket_edges_hours": [10]}')

    assert buckets(result) == [("under 10h", 1, 1, 100.0), ("10h+", 0, 0, None)]


@pytest.mark.integration
def test_reviews_without_playtime_are_counted_separately(db):
    add_review(db, 1, hours=5, positive=True)
    add_review(db, 2, hours=None, positive=False)

    result = json.loads(run(db, APP_ID, '{"bucket_edges_hours": [10]}'))

    assert result["reviews_without_playtime"] == 1
    assert result["buckets"][0]["reviews"] == 1
