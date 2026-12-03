"""U1: does sentiment change with playtime? (R7)

The model picks the playtime buckets; this tool counts reviews and positive reviews in
each one with SQL. Every number in the answer comes from here, never from the model (R6).
Playtime means playtime when the review was written, not playtime today (R7).
"""

import json
from itertools import pairwise
from typing import Annotated

import psycopg
from pydantic import BaseModel, Field, PositiveInt, ValidationError, field_validator

from steamy_boy.llm.types import ToolSpec

DEFAULT_BUCKET_EDGES_HOURS = [2, 10, 50, 100]
"""Gives the buckets: under 2h, 2-10h, 10-50h, 50-100h and 100h+."""


class PlaytimeArgs(BaseModel):
    """The arguments the model may send."""

    bucket_edges_hours: Annotated[
        list[PositiveInt],
        Field(
            min_length=1,
            max_length=10,
            description=(
                "Playtime edges in hours, strictly ascending. [2, 10] gives the buckets "
                "under 2h, 2-10h and 10h+."
            ),
        ),
    ] = Field(default_factory=lambda: list(DEFAULT_BUCKET_EDGES_HOURS))

    @field_validator("bucket_edges_hours")
    @classmethod
    def _strictly_ascending(cls, edges: list[int]) -> list[int]:
        if any(a >= b for a, b in pairwise(edges)):
            raise ValueError("edges must be strictly ascending, e.g. [2, 10, 50]")
        return edges


# --- The result: given, so the tests have a fixed contract ---------------------------


class PlaytimeBucket(BaseModel):
    label: str
    """"under 2h", "2-10h" or "100h+". Each bucket includes its lower edge, so exactly
    2h counts as "2-10h"."""
    min_hours: int
    max_hours: int | None
    """None for the last, open-ended bucket."""
    reviews: int
    positive: int
    positive_pct: float | None
    """Rounded to 1 decimal place. None when the bucket has no reviews."""


class PlaytimeResult(BaseModel):
    app_id: int
    buckets: list[PlaytimeBucket]
    """Every bucket in order, including empty ones."""
    reviews_without_playtime: int
    """Reviews Steam gave no playtime-at-review for. Left out of the buckets."""


# --- The tool -------------------------------------------------------------------------

SPEC = ToolSpec(
    name="sentiment_by_playtime",
    description=(
        "Counts reviews and the share that are positive, grouped by how many hours the "
        "reviewer had played when they wrote the review. Use it for questions about "
        "whether experienced and new players feel differently about the game. You choose "
        "the bucket edges in hours, so any playtime ranges work: for 'under 5 hours vs "
        "over 50 hours' send [5, 50] and read the first and last buckets. Leave the edges "
        "out for under 2h, 2-10h, 10-50h, 50-100h and 100h+. Ask for the exact ranges you "
        "need rather than combining buckets yourself."
    ),
    parameters=PlaytimeArgs.model_json_schema(),
)

# width_bucket(x, edges) returns how many edges are <= x: 0 for the first bucket, up to
# len(edges) for the open-ended last one. That gives "each bucket includes its lower
# edge" for free. Rows with no playtime get a NULL bucket and are counted separately.
_SQL = """
SELECT width_bucket(playtime_at_review_minutes, %(edges_minutes)s::int[]) AS bucket,
       count(*)                                                       AS reviews,
       count(*) FILTER (WHERE voted_up)                               AS positive,
       round(100.0 * count(*) FILTER (WHERE voted_up) / count(*), 1)  AS positive_pct
  FROM reviews
 WHERE app_id = %(app_id)s
   AND deleted_at IS NULL
 GROUP BY bucket
"""


def run(conn: psycopg.Connection, app_id: int, arguments: str) -> str:
    """Run the tool for one game and return a `PlaytimeResult` as JSON.

    `arguments` is the model's raw JSON (untrusted). If it's invalid, return
    `{"error": "..."}` explaining why, so the model can correct itself, and don't touch
    the database. Leave out soft-deleted reviews and other games' reviews.

    `app_id` comes from the request, not the model, so the model can't query another game.
    """
    try:
        args = PlaytimeArgs.model_validate_json(arguments)
    except ValidationError as exc:
        return json.dumps({"error": _describe(exc)})

    edges = args.bucket_edges_hours
    rows = conn.execute(
        _SQL, {"edges_minutes": [e * 60 for e in edges], "app_id": app_id}
    ).fetchall()
    by_bucket = {bucket: (reviews, positive, pct) for bucket, reviews, positive, pct in rows}

    without_playtime = by_bucket.pop(None, (0, 0, None))[0]
    lows = [0, *edges]
    highs: list[int | None] = [*edges, None]
    buckets = []
    for i, (low, high) in enumerate(zip(lows, highs, strict=True)):
        reviews, positive, pct = by_bucket.get(i, (0, 0, None))
        buckets.append(
            PlaytimeBucket(
                label=_label(low, high),
                min_hours=low,
                max_hours=high,
                reviews=reviews,
                positive=positive,
                positive_pct=None if pct is None else float(pct),
            )
        )

    result = PlaytimeResult(
        app_id=app_id, buckets=buckets, reviews_without_playtime=without_playtime
    )
    return result.model_dump_json()


def _label(low: int, high: int | None) -> str:
    if high is None:
        return f"{low}h+"
    if low == 0:
        return f"under {high}h"
    return f"{low}-{high}h"


def _describe(exc: ValidationError) -> str:
    """A short, model-readable version of Pydantic's error (no docs URLs or noise)."""
    problems = []
    for err in exc.errors(include_url=False):
        where = ".".join(str(part) for part in err["loc"]) or "arguments"
        problems.append(f"{where}: {err['msg']}")
    return "Invalid arguments. " + "; ".join(problems)
