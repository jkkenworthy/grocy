"""SQLite access layer.

One connection per request/unit of work. Connections run in autocommit mode;
``Database.transaction()`` opens a (nestable, savepoint based) transaction.
"""

from __future__ import annotations

import contextvars
import math
import re
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterable

# The id of the user on whose behalf the current request runs.
current_user_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("current_user_id", default=None)

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*$")


REQUIRED_EXPR_DEPTH = 10000


def check_sqlite_limits(conn: sqlite3.Connection) -> str | None:
    """A warning when this SQLite cannot run Grocy's schema, else None."""
    if sqlite3.sqlite_version_info < (3, 54, 0):
        return None
    if conn.getlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH) >= 2000:
        return None
    return (
        f"SQLite {sqlite3.sqlite_version} is built with SQLITE_MAX_EXPR_DEPTH="
        f"{conn.getlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH)}: since SQLite 3.54 this limits the cursors per "
        "statement, and creating or editing products fails with \"VIEWs and/or subqueries nested too deep\". "
        f"Use a SQLite built with -DSQLITE_MAX_EXPR_DEPTH={REQUIRED_EXPR_DEPTH} or a SQLite older than 3.54."
    )


def ident(name: str) -> str:
    """Validate and quote an SQL identifier (table / column name)."""
    if not _IDENT.match(name or ""):
        raise ValueError(f"Invalid identifier: {name!r}")
    return '"' + name + '"'


def _regexp(pattern, value):
    if value is None or pattern is None:
        return 0
    try:
        return 1 if re.search(pattern, str(value)) else 0
    except re.error:
        return 0


def _ceil(value):
    if value is None:
        return None
    return math.ceil(value)


class Database:
    def __init__(self, path: str, user_settings_resolver=None):
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.create_function("regexp", 2, _regexp, deterministic=True)
        self.conn.create_function("ceil", 1, _ceil, deterministic=True)
        self._user_settings_resolver = user_settings_resolver
        self.conn.create_function("grocy_user_setting", 1, self._grocy_user_setting)
        self.conn.execute("PRAGMA foreign_keys = OFF")
        # SQLite 3.54+ refuses statements needing as many cursors as this limit,
        # and Grocy's triggers on the products table need more than 1000. The
        # limit can only be raised up to SQLITE_MAX_EXPR_DEPTH, set when SQLite
        # was built (1000 by default), see check_sqlite_limits().
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, REQUIRED_EXPR_DEPTH)
        self._depth = 0

    def _grocy_user_setting(self, key):
        if self._user_settings_resolver is None:
            return None
        value = self._user_settings_resolver(self, current_user_id.get(), key)
        if isinstance(value, bool):
            return int(value)
        return value

    def close(self):
        self.conn.close()

    # --- querying -----------------------------------------------------------

    def execute(self, sql: str, params: Iterable | dict = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def executescript(self, sql: str):
        self.conn.executescript(sql)

    def fetchall(self, sql: str, params: Iterable | dict = ()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def fetchone(self, sql: str, params: Iterable | dict = ()) -> dict | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def scalar(self, sql: str, params: Iterable | dict = ()) -> Any:
        row = self.conn.execute(sql, params).fetchone()
        return row[0] if row is not None else None

    # --- simple table helpers ------------------------------------------------

    def get(self, table: str, id_) -> dict | None:
        return self.fetchone(f"SELECT * FROM {ident(table)} WHERE id = ?", (id_,))

    def columns(self, table: str) -> list[str]:
        return [r["name"] for r in self.conn.execute(f"PRAGMA table_info({ident(table)})").fetchall()]

    def insert(self, table: str, values: dict) -> int:
        cols = list(values.keys())
        sql = "INSERT INTO {} ({}) VALUES ({})".format(
            ident(table), ", ".join(ident(c) for c in cols), ", ".join("?" for _ in cols)
        )
        cur = self.conn.execute(sql, [_adapt(values[c]) for c in cols])
        return cur.lastrowid

    def update(self, table: str, id_, values: dict) -> None:
        if not values:
            return
        cols = list(values.keys())
        sql = "UPDATE {} SET {} WHERE id = ?".format(ident(table), ", ".join(f"{ident(c)} = ?" for c in cols))
        self.conn.execute(sql, [_adapt(values[c]) for c in cols] + [id_])

    def delete(self, table: str, id_) -> None:
        self.conn.execute(f"DELETE FROM {ident(table)} WHERE id = ?", (id_,))

    def object_type(self, name: str) -> str | None:
        return self.scalar("SELECT type FROM sqlite_master WHERE name = ? AND type IN ('table', 'view')", (name,))

    # --- transactions -------------------------------------------------------

    @contextmanager
    def transaction(self):
        name = f"sp{self._depth}"
        if self._depth == 0:
            self.conn.execute("BEGIN")
        else:
            self.conn.execute(f"SAVEPOINT {name}")
        self._depth += 1
        try:
            yield self
        except BaseException:
            self._depth -= 1
            if self._depth == 0:
                self.conn.execute("ROLLBACK")
            else:
                self.conn.execute(f"ROLLBACK TO {name}")
                self.conn.execute(f"RELEASE {name}")
            raise
        else:
            self._depth -= 1
            if self._depth == 0:
                self.conn.execute("COMMIT")
            else:
                self.conn.execute(f"RELEASE {name}")


def _adapt(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (dict, list)):
        import json

        return json.dumps(value)
    return value
