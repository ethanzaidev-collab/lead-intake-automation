"""PostgreSQL access: short transactions, plain SQL."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

SCHEMA = Path(__file__).with_name("schema.sql")


class Database:
    def __init__(self, url: str) -> None:
        self.url = url

    @contextmanager
    def tx(self) -> Iterator[psycopg.Cursor]:
        with psycopg.connect(self.url, row_factory=dict_row, connect_timeout=5) as con, con.cursor() as cur:
            yield cur

    def create_schema(self) -> None:
        with self.tx() as cur:
            cur.execute("select pg_advisory_xact_lock(822)")
            cur.execute(SCHEMA.read_text(encoding="utf-8"))


def audit(cur, lead_id, version, event: str, detail: dict | None = None, model=None, tokens_in=0, tokens_out=0, cost_usd=0) -> None:
    cur.execute(
        "insert into audit (lead_id, version, event, detail, model, tokens_in, tokens_out, cost_usd) values (%s,%s,%s,%s,%s,%s,%s,%s)",
        (lead_id, version, event, Jsonb(detail or {}), model, tokens_in, tokens_out, cost_usd),
    )
