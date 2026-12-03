"""The agent's tools. Each one is read-only and computes its numbers in SQL (D4).

A tool module exposes `SPEC` (what the model sees) and `run(conn, app_id, arguments)`,
which takes the model's raw JSON arguments and returns JSON text for the model to read.
"""

from collections.abc import Callable
from dataclasses import dataclass

import psycopg

from steamy_boy.llm.types import ToolSpec
from steamy_boy.tools import playtime


@dataclass(frozen=True)
class Tool:
    spec: ToolSpec
    run: Callable[[psycopg.Connection, int, str], str]
    """(conn, app_id, raw JSON arguments) -> JSON text for the model."""


ALL_TOOLS = [Tool(playtime.SPEC, playtime.run)]
