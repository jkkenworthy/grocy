"""REST API, compatible with the routes and payloads described in grocy.openapi.json."""

from __future__ import annotations

import base64
import mimetypes
from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, PlainTextResponse

from .. import __version__, entities
from ..services.auth import API_KEY_TYPE_SPECIAL_PURPOSE_CALENDAR_ICAL, ApiKeyService
from ..services.batteries import BatteriesService
from ..services.calendar import CalendarService
from ..services.chores import ChoresService
from ..services.files import FilesService
from ..services.recipes import RecipesService
from ..services.stock import TRANSACTION_TYPE_CONSUME, TRANSACTION_TYPE_PURCHASE, StockService
from ..services.tasks import TasksService
from ..services.userfields import UserfieldsService
from ..services.users import UsersService
from ..util import GrocyError, is_iso_date, is_numeric, now, to_bool, today
from .common import (
    PERM_ADMIN, PERM_BATTERIES_TRACK_CHARGE_CYCLE, PERM_BATTERIES_UNDO_CHARGE_CYCLE, PERM_CHORE_TRACK_EXECUTION,
    PERM_CHORE_UNDO_EXECUTION, PERM_EQUIPMENT, PERM_MASTER_DATA_EDIT, PERM_RECIPES, PERM_RECIPES_MEALPLAN,
    PERM_SHOPPINGLIST_ITEMS_ADD, PERM_SHOPPINGLIST_ITEMS_DELETE, PERM_STOCK_CONSUME, PERM_STOCK_EDIT,
    PERM_STOCK_INVENTORY, PERM_STOCK_OPEN, PERM_STOCK_PURCHASE, PERM_STOCK_TRANSFER, PERM_TASKS_MARK_COMPLETED,
    PERM_TASKS_UNDO_EXECUTION, PERM_USERS_CREATE, PERM_USERS_EDIT, PERM_USERS_EDIT_SELF, PERM_USERS_READ,
    cfg_of, db_of, empty, error, filtered, json_body, ok, require, user_id_of,
)

router = APIRouter(prefix="/api")


def svc(cls, request: Request):
    return cls(db_of(request), cfg_of(request))


def _num(body: dict, key: str, default=None):
    value = body.get(key)
    return value if is_numeric(value) else default


# ======================================================================= system


@router.get("/openapi/specification")
def openapi_specification(request: Request):
    spec = dict(entities.openapi_spec())
    spec["servers"] = [{"url": str(request.base_url).rstrip("/") + "/api"}]
    return ok(spec)


@router.get("/system/info")
def system_info():
    import platform
    import sqlite3

    return ok(
        {
            "grocy_version": {"Version": __version__},
            "python_version": platform.python_version(),
            "sqlite_version": sqlite3.sqlite_version,
            "os": platform.platform(),
            "client": "",
        }
    )


@router.get("/system/time")
def system_time(offset: int = 0):
    ts = datetime.now() + timedelta(seconds=offset)
    utc = datetime.utcnow() + timedelta(seconds=offset)
    return ok(
        {
            "timezone": datetime.now().astimezone().tzname(),
            "time_local": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "time_local_sqlite3": db_time(ts),
            "time_utc": utc.strftime("%Y-%m-%d %H:%M:%S"),
            "timestamp": int(ts.timestamp()),
            "offset": offset,
        }
    )


def db_time(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%d %H:%M:%S")


@router.get("/system/db-changed-time")
def db_changed_time(request: Request):
    path = cfg_of(request).db_path
    changed = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    return ok({"changed_time": changed})


@router.get("/system/config")
def system_config(request: Request):
    return ok(cfg_of(request).public_dict())


@router.post("/system/log-missing-localization")
async def log_missing_localization(request: Request):
    await json_body(request)
    return empty()


@router.get("/system/localization-strings")
def localization_strings():
    return ok({})


# ======================================================================= generic entities


def _check_entity_permission(request: Request, entity: str, action: str):
    if entity in ("shopping_list", "shopping_lists"):
        require(request, PERM_SHOPPINGLIST_ITEMS_DELETE if action == "delete" else PERM_SHOPPINGLIST_ITEMS_ADD)
    elif entity in ("recipes", "recipes_pos", "recipes_nestings"):
        require(request, PERM_RECIPES)
    elif entity == "meal_plan":
        require(request, PERM_RECIPES_MEALPLAN)
    elif entity == "equipment":
        require(request, PERM_EQUIPMENT)
    elif entity == "api_keys" and action == "delete":
        pass
    else:
        require(request, PERM_MASTER_DATA_EDIT)
    if entity in entities.edit_requires_admin():
        require(request, PERM_ADMIN)


def _resolve_entity(request: Request, entity: str) -> tuple[str, str]:
    """Returns (table/view name, base where). User entities live in ``userobjects``."""
    return entity, ""


def _attach_userfields(request: Request, entity: str, rows: list[dict]):
    uf = svc(UserfieldsService, request)
    fields = uf.get_fields(entity)
    if not fields:
        return
    values = uf.get_all_values_by_object(entity)
    ref = "stock_id" if entity == "stock" else "id"
    defaults = {f["name"]: None for f in fields}
    for row in rows:
        row["userfields"] = {**defaults, **values.get(str(row.get(ref)), {})}


@router.get("/objects/{entity}")
def get_objects(request: Request, entity: str):
    if entity not in entities.exposed() or entity in entities.no_listing():
        return error("Entity does not exist or is not exposed")
    db = db_of(request)
    if entity == "api_keys":
        rows = filtered(db, entity, request, "user_id = ?", [user_id_of(request)])
    else:
        rows = filtered(db, entity, request)
    _attach_userfields(request, entity, rows)
    return ok(rows)


@router.get("/objects/{entity}/{object_id}")
def get_object(request: Request, entity: str, object_id: str):
    if entity not in entities.exposed() or entity in entities.no_listing():
        return error("Entity does not exist or is not exposed")
    obj = db_of(request).fetchone(f'SELECT * FROM "{entity}" WHERE id = ?', (object_id,))
    if obj is None:
        return error("Object not found", 404)
    ref = obj["stock_id"] if entity == "stock" else object_id
    values = svc(UserfieldsService, request).get_values(entity, ref)
    obj["userfields"] = values or None
    return ok(obj)


def _writable_values(request: Request, entity: str, body: dict) -> dict:
    columns = set(db_of(request).columns(entity))
    unknown = [k for k in body if k not in columns]
    if unknown:
        raise GrocyError(f"Unknown field(s): {', '.join(unknown)}")
    return {k: (int(v) if isinstance(v, bool) else v) for k, v in body.items()}


def _after_product_change(request: Request, entity: str):
    if entity == "products":
        StockService(db_of(request), cfg_of(request))._auto_add_missing_to_shopping_list()


@router.post("/objects/{entity}")
async def add_object(request: Request, entity: str):
    _check_entity_permission(request, entity, "add")
    if entity not in entities.exposed() or entity in entities.no_edit():
        return error("Entity does not exist or is not exposed")
    body = await json_body(request)
    db = db_of(request)
    with db.transaction():
        new_id = db.insert(entity, _writable_values(request, entity, body))
        _after_product_change(request, entity)
    return ok({"created_object_id": new_id})


@router.put("/objects/{entity}/{object_id}")
async def edit_object(request: Request, entity: str, object_id: int):
    _check_entity_permission(request, entity, "edit")
    if entity not in entities.exposed() or entity in entities.no_edit():
        return error("Entity does not exist or is not exposed")
    body = await json_body(request)
    db = db_of(request)
    if db.get(entity, object_id) is None:
        return error("Object not found", 400)
    with db.transaction():
        db.update(entity, object_id, _writable_values(request, entity, body))
        _after_product_change(request, entity)
    return empty()


@router.delete("/objects/{entity}/{object_id}")
def delete_object(request: Request, entity: str, object_id: int):
    _check_entity_permission(request, entity, "delete")
    if entity not in entities.exposed() or entity in entities.no_delete():
        return error("Invalid entity")
    db = db_of(request)
    row = db.get(entity, object_id)
    if row is None:
        return error("Object not found", 400)
    if entity == "api_keys" and row.get("user_id") != user_id_of(request):
        require(request, PERM_ADMIN)
    db.delete(entity, object_id)
    return empty()


@router.get("/userfields/{entity}/{object_id}")
def get_userfields(request: Request, entity: str, object_id: str):
    return ok(svc(UserfieldsService, request).get_values(entity, object_id))


@router.put("/userfields/{entity}/{object_id}")
async def set_userfields(request: Request, entity: str, object_id: str):
    require(request, PERM_MASTER_DATA_EDIT)
    body = await json_body(request)
    svc(UserfieldsService, request).set_values(entity, object_id, body)
    return empty()


# ======================================================================= files


@router.put("/files/{group}/{file_name}")
async def upload_file(request: Request, group: str, file_name: str):
    data = await request.body()
    svc(FilesService, request).save(group, file_name, data)
    return empty()


@router.get("/files/{group}/{file_name}")
def serve_file(request: Request, group: str, file_name: str, force_serve_as: str | None = None):
    path = svc(FilesService, request).get_file_path(group, file_name)
    if not path.exists():
        return error("File not found", 404)
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "max-age=2592000"})


@router.delete("/files/{group}/{file_name}")
def delete_file(request: Request, group: str, file_name: str):
    svc(FilesService, request).delete(group, file_name)
    return empty()


# ======================================================================= users


@router.get("/users")
def get_users(request: Request):
    require(request, PERM_USERS_READ)
    return ok(filtered(db_of(request), "users_dto", request))


@router.post("/users")
async def create_user(request: Request):
    require(request, PERM_USERS_CREATE)
    body = await json_body(request)
    if "password_base64" in body:
        body["password"] = base64.b64decode(body.pop("password_base64")).decode()
    if not body.get("password"):
        raise GrocyError("A password is required")
    svc(UsersService, request).create_user(
        body.get("username"), body.get("first_name"), body.get("last_name"), body["password"], body.get("picture_file_name")
    )
    return empty()


@router.put("/users/{user_id}")
async def edit_user(request: Request, user_id: int):
    require(request, PERM_USERS_EDIT_SELF if user_id == user_id_of(request) else PERM_USERS_EDIT)
    body = await json_body(request)
    if "password_base64" in body:
        body["password"] = base64.b64decode(body.pop("password_base64")).decode()
    svc(UsersService, request).edit_user(
        user_id, body.get("username"), body.get("first_name"), body.get("last_name"), body.get("password"),
        body.get("picture_file_name"),
    )
    return empty()


@router.delete("/users/{user_id}")
def delete_user(request: Request, user_id: int):
    require(request, PERM_USERS_EDIT)
    svc(UsersService, request).delete_user(user_id)
    return empty()


@router.get("/users/{user_id}/permissions")
def list_permissions(request: Request, user_id: int):
    require(request, PERM_ADMIN)
    return ok(svc(UsersService, request).list_permissions(user_id))


@router.post("/users/{user_id}/permissions")
async def add_permission(request: Request, user_id: int):
    require(request, PERM_ADMIN)
    body = await json_body(request)
    svc(UsersService, request).add_permission(user_id, body["permission_id"])
    return empty()


@router.put("/users/{user_id}/permissions")
async def set_permissions(request: Request, user_id: int):
    require(request, PERM_ADMIN)
    body = await json_body(request)
    svc(UsersService, request).set_permissions(user_id, body.get("permissions") or [])
    return empty()


@router.get("/user")
def current_user(request: Request):
    return ok(db_of(request).fetchall("SELECT * FROM users_dto WHERE id = ?", (user_id_of(request),)))


@router.get("/user/settings")
def get_user_settings(request: Request):
    return ok(svc(UsersService, request).get_user_settings(user_id_of(request)))


@router.get("/user/settings/{key}")
def get_user_setting(request: Request, key: str):
    return ok({"value": svc(UsersService, request).get_user_setting(user_id_of(request), key)})


@router.put("/user/settings/{key}")
async def set_user_setting(request: Request, key: str):
    body = await json_body(request)
    svc(UsersService, request).set_user_setting(user_id_of(request), key, body.get("value"))
    return empty()


@router.delete("/user/settings/{key}")
def delete_user_setting(request: Request, key: str):
    svc(UsersService, request).delete_user_setting(user_id_of(request), key)
    return empty()


# ======================================================================= stock


def _transactions(request: Request, transaction_id):
    rows = db_of(request).fetchall("SELECT * FROM stock_log WHERE transaction_id = ?", (transaction_id,))
    if not rows:
        return error("No transaction was found by the given transaction id")
    return ok(rows)


@router.get("/stock")
def current_stock(request: Request):
    return ok(svc(StockService, request).get_current_stock())


@router.get("/stock/entry/{entry_id}")
def stock_entry(request: Request, entry_id: int):
    return ok(svc(StockService, request).get_stock_entry(entry_id))


@router.put("/stock/entry/{entry_id}")
async def edit_stock_entry(request: Request, entry_id: int):
    require(request, PERM_STOCK_EDIT)
    body = await json_body(request)
    if "amount" not in body:
        raise GrocyError("An amount is required")
    bbd = body.get("best_before_date") if is_iso_date(body.get("best_before_date")) else None
    purchased = body.get("purchased_date") if is_iso_date(body.get("purchased_date")) else today()
    tid = svc(StockService, request).edit_stock_entry(
        entry_id, body["amount"], bbd, _num(body, "location_id"), _num(body, "shopping_location_id"),
        _num(body, "price"), body.get("open", False), purchased, body.get("note"),
    )
    return _transactions(request, tid)


@router.get("/stock/volatile")
def volatile_stock(request: Request, due_soon_days: int = 5):
    s = svc(StockService, request)
    return ok(
        {
            "due_products": s.get_due_products(due_soon_days or 5, True, 1),
            "overdue_products": s.get_due_products(-1, False, 1),
            "expired_products": s.get_due_products(-1, False, 2),
            "missing_products": s.get_missing_products(),
        }
    )


@router.get("/stock/products/by-barcode/{barcode}")
def product_details_by_barcode(request: Request, barcode: str):
    s = svc(StockService, request)
    try:
        product_id = s.get_product_id_from_barcode(barcode)
    except GrocyError as ex:
        return error(str(ex), 400)
    return ok(s.get_product_details(product_id))


@router.get("/stock/products/{product_id}")
def product_details(request: Request, product_id: int):
    return ok(svc(StockService, request).get_product_details(product_id))


@router.get("/stock/products/{product_id}/entries")
def product_stock_entries(request: Request, product_id: int, include_sub_products: str | None = None):
    rows = svc(StockService, request).get_product_stock_entries(product_id, None, False, to_bool(include_sub_products))
    return ok(rows)


@router.get("/stock/products/{product_id}/locations")
def product_stock_locations(request: Request, product_id: int, include_sub_products: str | None = None):
    return ok(svc(StockService, request).get_product_stock_locations(product_id, to_bool(include_sub_products)))


@router.get("/stock/products/{product_id}/price-history")
def product_price_history(request: Request, product_id: int):
    return ok(svc(StockService, request).get_product_price_history(product_id))


async def _add(request: Request, product_id: int):
    require(request, PERM_STOCK_PURCHASE)
    body = await json_body(request)
    if "amount" not in body:
        raise GrocyError("An amount is required")
    tid = svc(StockService, request).add_product(
        product_id,
        body["amount"],
        body.get("best_before_date") if is_iso_date(body.get("best_before_date")) else None,
        body.get("transaction_type") or TRANSACTION_TYPE_PURCHASE,
        body.get("purchased_date") if is_iso_date(body.get("purchased_date")) else today(),
        _num(body, "price"),
        _num(body, "location_id"),
        _num(body, "shopping_location_id"),
        None,
        int(_num(body, "stock_label_type", 0)),
        False,
        body.get("note"),
    )
    return _transactions(request, tid)


async def _consume(request: Request, product_id: int, stock_entry_id=None):
    require(request, PERM_STOCK_CONSUME)
    body = await json_body(request)
    if "amount" not in body:
        raise GrocyError("An amount is required")
    tid = svc(StockService, request).consume_product(
        product_id,
        body["amount"],
        to_bool(body.get("spoiled", False)),
        body.get("transaction_type") or body.get("transactiontype") or TRANSACTION_TYPE_CONSUME,
        body.get("stock_entry_id") or stock_entry_id or "default",
        _num(body, "recipe_id"),
        _num(body, "location_id") or None,
        None,
        to_bool(body.get("allow_subproduct_substitution", False)),
        to_bool(body.get("exact_amount", False)),
    )
    return _transactions(request, tid)


async def _transfer(request: Request, product_id: int, stock_entry_id=None):
    require(request, PERM_STOCK_TRANSFER)
    body = await json_body(request)
    for key in ("amount", "location_id_from", "location_id_to"):
        if key not in body:
            raise GrocyError(f"{key} is required")
    tid = svc(StockService, request).transfer_product(
        product_id, body["amount"], int(body["location_id_from"]), int(body["location_id_to"]),
        body.get("stock_entry_id") or stock_entry_id or "default",
    )
    return _transactions(request, tid)


async def _inventory(request: Request, product_id: int):
    require(request, PERM_STOCK_INVENTORY)
    body = await json_body(request)
    if "new_amount" not in body:
        raise GrocyError("An new amount is required")
    tid = svc(StockService, request).inventory_product(
        product_id,
        body["new_amount"],
        body.get("best_before_date") if is_iso_date(body.get("best_before_date")) else None,
        _num(body, "location_id"),
        _num(body, "price"),
        _num(body, "shopping_location_id"),
        body.get("purchased_date") if is_iso_date(body.get("purchased_date")) else today(),
        int(_num(body, "stock_label_type", 0)),
        body.get("note"),
    )
    return _transactions(request, tid)


async def _open(request: Request, product_id: int, stock_entry_id=None):
    require(request, PERM_STOCK_OPEN)
    body = await json_body(request)
    if "amount" not in body:
        raise GrocyError("An amount is required")
    tid = svc(StockService, request).open_product(
        product_id, body["amount"], _num(body, "location_id") or None,
        body.get("stock_entry_id") or stock_entry_id or "default", None,
        to_bool(body.get("allow_subproduct_substitution", False)),
    )
    return _transactions(request, tid)


def _barcode_target(request: Request, barcode: str):
    """Resolves a barcode/grocycode to (product_id, specific stock entry id or None)."""
    from ..grocycode import Grocycode, validate

    stock_id = None
    if validate(barcode):
        code = Grocycode.parse(barcode)
        if code.extra:
            stock_id = code.extra[0]
    return svc(StockService, request).get_product_id_from_barcode(barcode), stock_id


@router.post("/stock/products/by-barcode/{barcode}/add")
async def add_by_barcode(request: Request, barcode: str):
    product_id, _ = _barcode_target(request, barcode)
    return await _add(request, product_id)


@router.post("/stock/products/by-barcode/{barcode}/consume")
async def consume_by_barcode(request: Request, barcode: str):
    product_id, stock_id = _barcode_target(request, barcode)
    return await _consume(request, product_id, stock_id)


@router.post("/stock/products/by-barcode/{barcode}/transfer")
async def transfer_by_barcode(request: Request, barcode: str):
    product_id, stock_id = _barcode_target(request, barcode)
    return await _transfer(request, product_id, stock_id)


@router.post("/stock/products/by-barcode/{barcode}/inventory")
async def inventory_by_barcode(request: Request, barcode: str):
    product_id, _ = _barcode_target(request, barcode)
    return await _inventory(request, product_id)


@router.post("/stock/products/by-barcode/{barcode}/open")
async def open_by_barcode(request: Request, barcode: str):
    product_id, stock_id = _barcode_target(request, barcode)
    return await _open(request, product_id, stock_id)


@router.post("/stock/products/{product_id}/add")
async def add_product(request: Request, product_id: int):
    return await _add(request, product_id)


@router.post("/stock/products/{product_id}/consume")
async def consume_product(request: Request, product_id: int):
    return await _consume(request, product_id)


@router.post("/stock/products/{product_id}/transfer")
async def transfer_product(request: Request, product_id: int):
    return await _transfer(request, product_id)


@router.post("/stock/products/{product_id}/inventory")
async def inventory_product(request: Request, product_id: int):
    return await _inventory(request, product_id)


@router.post("/stock/products/{product_id}/open")
async def open_product(request: Request, product_id: int):
    return await _open(request, product_id)


@router.post("/stock/products/{keep_id}/merge/{remove_id}")
def merge_products(request: Request, keep_id: int, remove_id: int):
    require(request, PERM_MASTER_DATA_EDIT)
    svc(StockService, request).merge_products(keep_id, remove_id)
    return empty()


@router.post("/stock/products/{product_id}/copy")
def copy_product(request: Request, product_id: int):
    require(request, PERM_MASTER_DATA_EDIT)
    return ok({"created_object_id": svc(StockService, request).copy_product(product_id)})


@router.get("/stock/locations/{location_id}/entries")
def location_stock_entries(request: Request, location_id: int):
    return ok(svc(StockService, request).get_location_stock_entries(location_id))


@router.get("/stock/bookings/{booking_id}")
def stock_booking(request: Request, booking_id: int):
    row = db_of(request).get("stock_log", booking_id)
    if row is None:
        return error("Stock booking does not exist")
    return ok(row)


@router.post("/stock/bookings/{booking_id}/undo")
def undo_booking(request: Request, booking_id: int):
    svc(StockService, request).undo_booking(booking_id)
    return empty()


@router.get("/stock/transactions/{transaction_id}")
def stock_transactions(request: Request, transaction_id: str):
    return _transactions(request, transaction_id)


@router.post("/stock/transactions/{transaction_id}/undo")
def undo_transaction(request: Request, transaction_id: str):
    svc(StockService, request).undo_transaction(transaction_id)
    return empty()


@router.get("/stock/barcodes/external-lookup/{barcode}")
def external_barcode_lookup(request: Request, barcode: str, add: str | None = None):
    from ..barcode_lookup import lookup

    return ok(lookup(db_of(request), cfg_of(request), barcode, to_bool(add)))


# ----------------------------------------------------------------------- shopping list


async def _optional_body(request: Request) -> dict:
    raw = await request.body()
    return await json_body(request) if raw.strip() else {}


@router.post("/stock/shoppinglist/add-missing-products")
async def sl_add_missing(request: Request):
    require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
    body = await _optional_body(request)
    svc(StockService, request).add_missing_products_to_shopping_list(int(_num(body, "list_id", 1)))
    return empty()


@router.post("/stock/shoppinglist/add-overdue-products")
async def sl_add_overdue(request: Request):
    require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
    body = await _optional_body(request)
    svc(StockService, request).add_overdue_products_to_shopping_list(int(_num(body, "list_id", 1)))
    return empty()


@router.post("/stock/shoppinglist/add-expired-products")
async def sl_add_expired(request: Request):
    require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
    body = await _optional_body(request)
    svc(StockService, request).add_expired_products_to_shopping_list(int(_num(body, "list_id", 1)))
    return empty()


@router.post("/stock/shoppinglist/copy")
async def sl_copy(request: Request):
    require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
    body = await _optional_body(request)
    return ok({"created_object_id": svc(StockService, request).copy_shopping_list(int(_num(body, "list_id", 1)))})


@router.post("/stock/shoppinglist/clear")
async def sl_clear(request: Request):
    require(request, PERM_SHOPPINGLIST_ITEMS_DELETE)
    body = await _optional_body(request)
    svc(StockService, request).clear_shopping_list(int(_num(body, "list_id", 1)), to_bool(body.get("done_only", False)))
    return empty()


@router.post("/stock/shoppinglist/add-product")
async def sl_add_product(request: Request):
    require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
    body = await json_body(request)
    if not body.get("product_id"):
        raise GrocyError("No product id was supplied")
    svc(StockService, request).add_product_to_shopping_list(
        int(body["product_id"]), float(_num(body, "product_amount", 1)), _num(body, "qu_id", -1), body.get("note"),
        int(_num(body, "list_id", 1)),
    )
    return empty()


@router.post("/stock/shoppinglist/remove-product")
async def sl_remove_product(request: Request):
    require(request, PERM_SHOPPINGLIST_ITEMS_DELETE)
    body = await json_body(request)
    if not body.get("product_id"):
        raise GrocyError("No product id was supplied")
    svc(StockService, request).remove_product_from_shopping_list(
        int(body["product_id"]), float(_num(body, "product_amount", 1)), int(_num(body, "list_id", 1))
    )
    return empty()


@router.get("/print/shoppinglist/thermal")
def print_shopping_list(request: Request, list_id: int = 1):
    lines = svc(StockService, request).get_shopping_list_printable(list_id)
    return ok({"result": "OK", "lines": lines})


# ======================================================================= recipes


@router.post("/recipes/{recipe_id}/add-not-fulfilled-products-to-shoppinglist")
async def recipe_add_missing(request: Request, recipe_id: int):
    require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
    body = await _optional_body(request)
    svc(RecipesService, request).add_not_fulfilled_products_to_shopping_list(recipe_id, body.get("excludedProductIds"))
    return empty()


@router.get("/recipes/fulfillment")
def recipes_fulfillment(request: Request):
    return ok(filtered(db_of(request), "recipes_resolved", request))


@router.get("/recipes/{recipe_id}/fulfillment")
def recipe_fulfillment(request: Request, recipe_id: int):
    rows = svc(RecipesService, request).get_recipes_resolved(recipe_id)
    if not rows:
        return error("Recipe does not exist")
    return ok(rows[0])


@router.post("/recipes/{recipe_id}/consume")
def consume_recipe(request: Request, recipe_id: int):
    require(request, PERM_STOCK_CONSUME)
    svc(RecipesService, request).consume_recipe(recipe_id)
    return empty()


@router.post("/recipes/{recipe_id}/copy")
def copy_recipe(request: Request, recipe_id: int):
    require(request, PERM_RECIPES)
    return ok({"created_object_id": svc(RecipesService, request).copy_recipe(recipe_id)})


# ======================================================================= chores


@router.get("/chores")
def chores_current(request: Request):
    return ok(svc(ChoresService, request).get_current())


@router.get("/chores/{chore_id}")
def chore_details(request: Request, chore_id: int):
    return ok(svc(ChoresService, request).get_chore_details(chore_id))


@router.post("/chores/{chore_id}/execute")
async def chore_execute(request: Request, chore_id: int):
    require(request, PERM_CHORE_TRACK_EXECUTION)
    body = await _optional_body(request)
    tracked_time = body.get("tracked_time") or now()
    done_by = _num(body, "done_by")
    if done_by is not None and int(done_by) != user_id_of(request):
        require(request, PERM_CHORE_TRACK_EXECUTION)
    log_id = svc(ChoresService, request).track_chore(
        chore_id, tracked_time, int(done_by) if done_by is not None else user_id_of(request),
        to_bool(body.get("skipped", False)),
    )
    return ok(db_of(request).get("chores_log", log_id))


@router.post("/chores/executions/{execution_id}/undo")
def chore_undo(request: Request, execution_id: int):
    require(request, PERM_CHORE_UNDO_EXECUTION)
    svc(ChoresService, request).undo_chore_execution(execution_id)
    return empty()


@router.post("/chores/executions/calculate-next-assignments")
async def chores_calculate_next(request: Request):
    body = await _optional_body(request)
    s = svc(ChoresService, request)
    chore_id = _num(body, "chore_id")
    ids = [int(chore_id)] if chore_id else [r["id"] for r in db_of(request).fetchall("SELECT id FROM chores")]
    for cid in ids:
        s.calculate_next_execution_assignment(cid)
    return empty()


@router.post("/chores/{keep_id}/merge/{remove_id}")
def merge_chores(request: Request, keep_id: int, remove_id: int):
    require(request, PERM_MASTER_DATA_EDIT)
    svc(ChoresService, request).merge_chores(keep_id, remove_id)
    return empty()


# ======================================================================= batteries


@router.get("/batteries")
def batteries_current(request: Request):
    return ok(svc(BatteriesService, request).get_current())


@router.get("/batteries/{battery_id}")
def battery_details(request: Request, battery_id: int):
    return ok(svc(BatteriesService, request).get_battery_details(battery_id))


@router.post("/batteries/{battery_id}/charge")
async def battery_charge(request: Request, battery_id: int):
    require(request, PERM_BATTERIES_TRACK_CHARGE_CYCLE)
    body = await _optional_body(request)
    cid = svc(BatteriesService, request).track_charge_cycle(battery_id, body.get("tracked_time") or now())
    return ok(db_of(request).get("battery_charge_cycles", cid))


@router.post("/batteries/charge-cycles/{cycle_id}/undo")
def battery_undo(request: Request, cycle_id: int):
    require(request, PERM_BATTERIES_UNDO_CHARGE_CYCLE)
    svc(BatteriesService, request).undo_charge_cycle(cycle_id)
    return empty()


# ======================================================================= tasks


@router.get("/tasks")
def tasks_current(request: Request):
    return ok(svc(TasksService, request).get_current())


@router.post("/tasks/{task_id}/complete")
async def task_complete(request: Request, task_id: int):
    require(request, PERM_TASKS_MARK_COMPLETED)
    body = await _optional_body(request)
    svc(TasksService, request).mark_task_as_completed(task_id, body.get("done_time") or now())
    return empty()


@router.post("/tasks/{task_id}/undo")
def task_undo(request: Request, task_id: int):
    require(request, PERM_TASKS_UNDO_EXECUTION)
    svc(TasksService, request).undo_task(task_id)
    return empty()


# ======================================================================= calendar


@router.get("/calendar/ical")
def calendar_ical(request: Request):
    return PlainTextResponse(
        svc(CalendarService, request).get_ical(),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="grocy.ics"'},
    )


@router.get("/calendar/ical/sharing-link")
def calendar_sharing_link(request: Request):
    key = svc(ApiKeyService, request).get_or_create_api_key(API_KEY_TYPE_SPECIAL_PURPOSE_CALENDAR_ICAL)
    return ok({"url": str(request.url_for("calendar_ical")) + "?secret=" + key})


