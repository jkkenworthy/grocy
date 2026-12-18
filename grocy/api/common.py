"""Helpers shared by API routes: auth context, permissions, request bodies, generic querying."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from ..config import Config
from ..db import Database, ident
from ..sanitize import sanitize_body
from ..services.users import UsersService
from ..util import GrocyError

PERM_ADMIN = "ADMIN"
PERM_BATTERIES_TRACK_CHARGE_CYCLE = "BATTERIES_TRACK_CHARGE_CYCLE"
PERM_BATTERIES_UNDO_CHARGE_CYCLE = "BATTERIES_UNDO_CHARGE_CYCLE"
PERM_CHORE_TRACK_EXECUTION = "CHORE_TRACK_EXECUTION"
PERM_CHORE_UNDO_EXECUTION = "CHORE_UNDO_EXECUTION"
PERM_EQUIPMENT = "EQUIPMENT"
PERM_MASTER_DATA_EDIT = "MASTER_DATA_EDIT"
PERM_RECIPES = "RECIPES"
PERM_RECIPES_MEALPLAN = "RECIPES_MEALPLAN"
PERM_SHOPPINGLIST_ITEMS_ADD = "SHOPPINGLIST_ITEMS_ADD"
PERM_SHOPPINGLIST_ITEMS_DELETE = "SHOPPINGLIST_ITEMS_DELETE"
PERM_STOCK_CONSUME = "STOCK_CONSUME"
PERM_STOCK_EDIT = "STOCK_EDIT"
PERM_STOCK_INVENTORY = "STOCK_INVENTORY"
PERM_STOCK_OPEN = "STOCK_OPEN"
PERM_STOCK_PURCHASE = "STOCK_PURCHASE"
PERM_STOCK_TRANSFER = "STOCK_TRANSFER"
PERM_TASKS_MARK_COMPLETED = "TASKS_MARK_COMPLETED"
PERM_TASKS_UNDO_EXECUTION = "TASKS_UNDO_EXECUTION"
PERM_USERS_CREATE = "USERS_CREATE"
PERM_USERS_EDIT = "USERS_EDIT"
PERM_USERS_EDIT_SELF = "USERS_EDIT_SELF"
PERM_USERS_READ = "USERS_READ"


class PermissionMissing(GrocyError):
    def __init__(self, permission: str):
        super().__init__(f"Permission missing: {permission}", status=403)


def db_of(request: Request) -> Database:
    return request.state.db


def cfg_of(request: Request) -> Config:
    return request.app.state.cfg


def user_id_of(request: Request) -> int:
    return request.state.user["id"]


def require(request: Request, permission: str):
    if not UsersService(db_of(request), cfg_of(request)).has_permission(user_id_of(request), permission):
        raise PermissionMissing(permission)


def has_permission(request: Request, permission: str) -> bool:
    return UsersService(db_of(request), cfg_of(request)).has_permission(user_id_of(request), permission)


async def json_body(request: Request) -> dict:
    ctype = request.headers.get("content-type", "").split(";")[0].strip()
    if ctype != "application/json":
        raise GrocyError("Bad Content-Type")
    try:
        body = await request.json()
    except Exception as ex:
        raise GrocyError(
            "Request body could not be parsed (probably invalid JSON format or missing/wrong Content-Type header)"
        ) from ex
    if not isinstance(body, dict):
        raise GrocyError("Request body must be a JSON object")
    return sanitize_body(body)


def ok(data: Any = None, cache: bool = False) -> JSONResponse:
    headers = {"Cache-Control": "max-age=2592000"} if cache else None
    return JSONResponse(data, headers=headers)


def empty(status: int = 204) -> Response:
    return Response(status_code=status)


def error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error_message": message}, status_code=status)


# ---------------------------------------------------------------- generic querying

_QUERY = re.compile(
    r"(?P<field>[A-Za-z_][A-Za-z0-9_]+)(?P<op>!?(>=|<=|=|~|<|>|§))(?P<value>[\w*.$#^| \-\\:/]+)", re.UNICODE
)


def build_query(db: Database, source: str, params, base_where: str = "", base_params: list | None = None):
    """Translate Grocy's query[] / order / limit / offset parameters into SQL for ``source``."""
    columns = set(db.columns(source))
    where = [base_where] if base_where else []
    args: list = list(base_params or [])
    for q in params.getlist("query[]") + params.getlist("query"):
        m = _QUERY.fullmatch(q) or _QUERY.match(q)
        if not m:
            raise GrocyError("Invalid query")
        field, op, value = m["field"], m["op"], m["value"]
        if field not in columns:
            raise GrocyError(f"Invalid field {field}")
        col = ident(field)
        or_null = f" OR {col} IS NULL" if value.lower() == "null" else ""
        sql = {
            "=": f"({col} = ?{or_null})",
            "!=": f"({col} != ?{or_null})",
            "~": f"{col} LIKE ?",
            "!~": f"{col} NOT LIKE ?",
            "<": f"{col} < ?",
            ">": f"{col} > ?",
            ">=": f"{col} >= ?",
            "<=": f"{col} <= ?",
            "§": f"{col} REGEXP ?",
            "!§": f"NOT ({col} REGEXP ?)",
        }.get(op)
        if sql is None:
            raise GrocyError("Invalid query operator")
        if op in ("~", "!~"):
            value = f"%{value}%"
        if op in ("§", "!§"):
            where.append(sql.replace("REGEXP ?", "REGEXP ?"))
            args.append(value)
            continue
        where.append(sql)
        args.append(value)

    sql = f"SELECT * FROM {ident(source)}"
    if where:
        sql += " WHERE " + " AND ".join(f"({w})" for w in where)
    order = params.get("order")
    if order:
        parts = order.split(":")
        if parts[0] not in columns:
            raise GrocyError(f"Invalid order field {parts[0]}")
        direction = parts[1].lower() if len(parts) > 1 else "asc"
        if direction not in ("asc", "desc"):
            raise GrocyError(f"Invalid sort order {direction}")
        sql += f" ORDER BY {ident(parts[0])} {direction.upper()}"
    if params.get("limit") is not None or params.get("offset") is not None:
        sql += " LIMIT ? OFFSET ?"
        args += [int(params.get("limit", -1)), int(params.get("offset", 0))]
    # SQLite's REGEXP operator calls regexp(pattern, value) - keep argument order: col REGEXP pattern
    return sql, args


def filtered(db: Database, source: str, request: Request, base_where: str = "", base_params=None) -> list[dict]:
    sql, args = build_query(db, source, request.query_params, base_where, base_params)
    return db.fetchall(sql, args)
