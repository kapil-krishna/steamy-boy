"""The agent's tools. Each one is read-only and computes its numbers in SQL (D4).

A tool module exposes `SPEC` (what the model sees) and `run(conn, app_id, arguments)`,
which takes the model's raw JSON arguments and returns JSON text for the model to read.
"""
