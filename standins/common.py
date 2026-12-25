"""What the stand-ins share: a small JSON store, a token check and escaped templates."""

from __future__ import annotations

import hmac
import json
import os
import sqlite3
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates

templates = Jinja2Templates(directory=Path(__file__).with_name("templates"))


class Store:
    """Records as JSON in SQLite, so that stopping and starting a stand-in loses nothing."""

    def __init__(self, name: str) -> None:
        self.path = os.path.join(os.environ.get("STANDIN_DATA", "/tmp"), f"{name}.db")
        with self.open() as con:
            con.execute("create table if not exists records (id integer primary key autoincrement, key text unique, data text not null)")

    def open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10, isolation_level="IMMEDIATE")

    def all(self) -> list[dict]:
        with self.open() as con:
            return [{"id": i, **json.loads(d)} for i, d in con.execute("select id, data from records order by id desc")]


def check_token(request: Request, variable: str) -> None:
    expected = f"Bearer {os.environ[variable]}"
    if not hmac.compare_digest(request.headers.get("authorization", "").encode("utf-8", "replace"), expected.encode()):
        raise HTTPException(401, "missing or wrong token")
