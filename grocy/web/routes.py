"""Server rendered web UI (Jinja2). Mutations go through the same services as the API."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from ..api.common import (
    PERM_ADMIN, PERM_BATTERIES_TRACK_CHARGE_CYCLE, PERM_CHORE_TRACK_EXECUTION, PERM_MASTER_DATA_EDIT,
    PERM_SHOPPINGLIST_ITEMS_ADD, PERM_SHOPPINGLIST_ITEMS_DELETE, PERM_STOCK_CONSUME, PERM_STOCK_INVENTORY,
    PERM_STOCK_OPEN, PERM_STOCK_PURCHASE, PERM_STOCK_TRANSFER, PERM_TASKS_MARK_COMPLETED, PERM_USERS_CREATE,
    PERM_USERS_READ, cfg_of, db_of, has_permission, require,
)
from ..db import ident
from ..sanitize import sanitize_html
from ..security import hash_password, needs_rehash, verify_password
from ..services.auth import (
    SESSION_COOKIE_ACCESS, SESSION_COOKIE_REMEMBER_ME, SESSION_EXPIRATION, SESSION_TOKEN_TYPE_ACCESS,
    SESSION_TOKEN_TYPE_REMEMBER_ME, ApiKeyService, SessionService,
)
from ..services.batteries import BatteriesService
from ..services.chores import ChoresService
from ..services.recipes import RecipesService
from ..services.stock import StockService
from ..services.tasks import TasksService
from ..services.users import UsersService
from ..util import GrocyError, is_iso_date, now, to_bool, today

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["safe_html"] = lambda v: Markup(sanitize_html(v or ""))


def _fmt_amount(value):
    if value is None:
        return ""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return value
    return f"{f:.4f}".rstrip("0").rstrip(".") if f != int(f) else str(int(f))


templates.env.filters["amount"] = _fmt_amount


def render(request: Request, template: str, status: int = 200, **ctx) -> HTMLResponse:
    cfg = cfg_of(request)
    ctx.update(
        request=request, cfg=cfg, user=getattr(request.state, "user", None), flash=request.query_params.get("msg"),
        base=getattr(request.state, "base", ""),
    )
    return templates.TemplateResponse(request, template, ctx, status_code=status)


def render_error(request: Request, message: str, status: int = 400) -> HTMLResponse:
    return render(request, "error.html", status=status, message=message)


def back(url: str, msg: str | None = None) -> RedirectResponse:
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
    return RedirectResponse(url, status_code=303)


async def form_of(request: Request) -> dict:
    return {k: v for k, v in (await request.form()).items()}


def _opt_int(value):
    return int(value) if value not in (None, "", "-1") else None


def _opt_float(value):
    return float(value) if value not in (None, "") else None


# ===================================================================== login

ENTRY_PAGES = {
    "stock": "/stockoverview",
    "shoppinglist": "/shoppinglist",
    "recipes": "/recipes",
    "chores": "/choresoverview",
    "tasks": "/tasks",
    "batteries": "/batteriesoverview",
}


@router.get("/", include_in_schema=False)
def root(request: Request):
    if request.state.user is None:
        return RedirectResponse("/login", status_code=302)
    return RedirectResponse(ENTRY_PAGES.get(cfg_of(request).entry_page, "/stockoverview"), status_code=302)


@router.get("/login", include_in_schema=False)
def login_page(request: Request):
    return render(request, "login.html")


@router.post("/login", include_in_schema=False)
async def login(request: Request):
    form = await form_of(request)
    db, cfg = db_of(request), cfg_of(request)
    user = db.fetchone("SELECT * FROM users WHERE username = ?", (form.get("username", ""),))
    if user is None or not verify_password(form.get("password", ""), user["password"]):
        return render(request, "login.html", status=401, error="Invalid credentials, please try again")
    sessions = SessionService(db, cfg)
    agent = request.headers.get("user-agent", "")
    response = RedirectResponse("/stockoverview", status_code=303)
    response.set_cookie(
        SESSION_COOKIE_ACCESS, sessions.create_token(SESSION_TOKEN_TYPE_ACCESS, user["id"], agent),
        httponly=True, samesite="lax", path="/",
    )
    if form.get("remember_me") == "on":
        response.set_cookie(
            SESSION_COOKIE_REMEMBER_ME, sessions.create_token(SESSION_TOKEN_TYPE_REMEMBER_ME, user["id"], agent),
            max_age=SESSION_EXPIRATION[SESSION_TOKEN_TYPE_REMEMBER_ME], httponly=True, samesite="lax", path="/",
        )
    if needs_rehash(user["password"]):
        db.update("users", user["id"], {"password": hash_password(form["password"])})
    return response


@router.get("/logout", include_in_schema=False)
def logout(request: Request):
    sessions = SessionService(db_of(request), cfg_of(request))
    for ttype, cookie in ((SESSION_TOKEN_TYPE_ACCESS, SESSION_COOKIE_ACCESS), (SESSION_TOKEN_TYPE_REMEMBER_ME, SESSION_COOKIE_REMEMBER_ME)):
        if request.cookies.get(cookie):
            sessions.delete_token(ttype, request.cookies[cookie])
    response = RedirectResponse("/login", status_code=302)
    response.delete_cookie(SESSION_COOKIE_ACCESS, path="/")
    response.delete_cookie(SESSION_COOKIE_REMEMBER_ME, path="/")
    return response


@router.get("/about", include_in_schema=False)
def about(request: Request):
    return render(request, "about.html")


# ===================================================================== stock


def _lookups(db):
    return {
        "products": db.fetchall("SELECT * FROM products WHERE active = 1 ORDER BY name COLLATE NOCASE"),
        "locations": db.fetchall("SELECT * FROM locations WHERE active = 1 ORDER BY name COLLATE NOCASE"),
        "shopping_locations": db.fetchall("SELECT * FROM shopping_locations WHERE active = 1 ORDER BY name COLLATE NOCASE"),
        "quantity_units": {q["id"]: q for q in db.fetchall("SELECT * FROM quantity_units")},
    }


@router.get("/stockoverview", include_in_schema=False)
def stock_overview(request: Request):
    db, cfg = db_of(request), cfg_of(request)
    s = StockService(db, cfg)
    due_days = int(UsersService(db, cfg).get_user_setting(request.state.user["id"], "stock_due_soon_days") or 5)
    rows = s.get_current_stock()
    rows.sort(key=lambda r: (r["product"]["name"] or "").lower())
    return render(
        request,
        "stockoverview.html",
        rows=rows,
        due=s.get_due_products(due_days, True),
        overdue=s.get_due_products(-1, False, 1),
        expired=s.get_due_products(-1, False, 2),
        missing=s.get_missing_products(),
        due_days=due_days,
        today=today(),
        **_lookups(db),
    )


@router.get("/stockentries", include_in_schema=False)
def stock_entries(request: Request, product_id: int | None = None):
    db = db_of(request)
    sql = "SELECT s.*, p.name AS product_name FROM stock s JOIN products p ON p.id = s.product_id"
    params = []
    if product_id:
        sql += " WHERE s.product_id = ?"
        params.append(product_id)
    rows = db.fetchall(sql + " ORDER BY p.name COLLATE NOCASE, s.best_before_date", params)
    return render(request, "stockentries.html", rows=rows, product_id=product_id, **_lookups(db))


@router.get("/stockjournal", include_in_schema=False)
def stock_journal(request: Request, product_id: int | None = None):
    db = db_of(request)
    sql = (
        "SELECT sl.*, p.name AS product_name, l.name AS location_name, u.display_name AS user_name FROM stock_log sl "
        "JOIN products p ON p.id = sl.product_id LEFT JOIN locations l ON l.id = sl.location_id "
        "LEFT JOIN users_dto u ON u.id = sl.user_id"
    )
    params = []
    if product_id:
        sql += " WHERE sl.product_id = ?"
        params.append(product_id)
    rows = db.fetchall(sql + " ORDER BY sl.row_created_timestamp DESC, sl.id DESC LIMIT 500", params)
    return render(request, "stockjournal.html", rows=rows, product_id=product_id, **_lookups(db))


@router.post("/stockjournal/undo/{booking_id}", include_in_schema=False)
def stock_journal_undo(request: Request, booking_id: int):
    StockService(db_of(request), cfg_of(request)).undo_booking(booking_id)
    return back("/stockjournal", "Booking undone")


STOCK_ACTIONS = {
    "purchase": ("Purchase", PERM_STOCK_PURCHASE),
    "consume": ("Consume", PERM_STOCK_CONSUME),
    "open": ("Open", PERM_STOCK_OPEN),
    "transfer": ("Transfer", PERM_STOCK_TRANSFER),
    "inventory": ("Inventory", PERM_STOCK_INVENTORY),
}


def stock_action_page(request: Request, action: str, product: int | None = None):
    if action not in STOCK_ACTIONS:
        return render_error(request, "Page not found", 404)
    db = db_of(request)
    details = StockService(db, cfg_of(request)).get_product_details(product) if product else None
    return render(
        request, "stockaction.html", action=action, title=STOCK_ACTIONS[action][0], selected=product,
        details=details, today=today(), **_lookups(db),
    )


async def stock_action(request: Request, action: str):
    if action not in STOCK_ACTIONS:
        return render_error(request, "Page not found", 404)
    require(request, STOCK_ACTIONS[action][1])
    f = await form_of(request)
    s = StockService(db_of(request), cfg_of(request))
    product_id = int(f["product_id"])
    amount = _opt_float(f.get("amount"))
    if action == "purchase":
        s.add_product(
            product_id, amount, f.get("best_before_date") if is_iso_date(f.get("best_before_date")) else None,
            "purchase", f.get("purchased_date") or today(), _opt_float(f.get("price")),
            _opt_int(f.get("location_id")), _opt_int(f.get("shopping_location_id")), note=f.get("note") or None,
        )
    elif action == "consume":
        s.consume_product(product_id, amount, to_bool(f.get("spoiled")), location_id=_opt_int(f.get("location_id")))
    elif action == "open":
        s.open_product(product_id, amount, _opt_int(f.get("location_id")))
    elif action == "transfer":
        s.transfer_product(product_id, amount, int(f["location_id_from"]), int(f["location_id_to"]))
    elif action == "inventory":
        s.inventory_product(
            product_id, _opt_float(f.get("new_amount")),
            f.get("best_before_date") if is_iso_date(f.get("best_before_date")) else None,
            _opt_int(f.get("location_id")), _opt_float(f.get("price")),
        )
    name = db_of(request).get("products", product_id)["name"]
    return back(f"/{action}", f"{STOCK_ACTIONS[action][0]}: {name} booked")


@router.post("/stockoverview/quick/{action}/{product_id}", include_in_schema=False)
def stock_quick(request: Request, action: str, product_id: int):
    s = StockService(db_of(request), cfg_of(request))
    product = db_of(request).get("products", product_id)
    if action == "consume":
        require(request, PERM_STOCK_CONSUME)
        s.consume_product(product_id, product.get("quick_consume_amount") or 1)
    elif action == "consumeall":
        require(request, PERM_STOCK_CONSUME)
        s.consume_product(product_id, s.get_product_details(product_id)["stock_amount"])
    elif action == "open":
        require(request, PERM_STOCK_OPEN)
        s.open_product(product_id, product.get("quick_open_amount") or 1)
    else:
        raise GrocyError("Unknown action")
    return back("/stockoverview", f"{product['name']}: {action} booked")


# ===================================================================== shopping list


@router.get("/shoppinglist", include_in_schema=False)
def shopping_list(request: Request, list: int = 1):  # noqa: A002 - query parameter name
    db = db_of(request)
    items = db.fetchall(
        "SELECT * FROM uihelper_shopping_list WHERE shopping_list_id = ? ORDER BY done, product_name COLLATE NOCASE", (list,)
    )
    lists = db.fetchall("SELECT * FROM shopping_lists ORDER BY name COLLATE NOCASE")
    return render(request, "shoppinglist.html", items=items, lists=lists, list_id=list, **_lookups(db))


@router.post("/shoppinglist/{list_id}/add", include_in_schema=False)
async def shopping_list_add(request: Request, list_id: int):
    require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
    f = await form_of(request)
    s = StockService(db_of(request), cfg_of(request))
    if f.get("product_id"):
        s.add_product_to_shopping_list(int(f["product_id"]), _opt_float(f.get("amount")) or 1, -1, f.get("note") or None, list_id)
    elif f.get("note"):
        db_of(request).insert("shopping_list", {"shopping_list_id": list_id, "note": f["note"], "amount": _opt_float(f.get("amount")) or 1})
    return back(f"/shoppinglist?list={list_id}")


@router.post("/shoppinglist/{list_id}/action/{action}", include_in_schema=False)
def shopping_list_action(request: Request, list_id: int, action: str):
    s = StockService(db_of(request), cfg_of(request))
    require(request, PERM_SHOPPINGLIST_ITEMS_DELETE if action.startswith("clear") else PERM_SHOPPINGLIST_ITEMS_ADD)
    {
        "missing": lambda: s.add_missing_products_to_shopping_list(list_id),
        "overdue": lambda: s.add_overdue_products_to_shopping_list(list_id),
        "expired": lambda: s.add_expired_products_to_shopping_list(list_id),
        "clear": lambda: s.clear_shopping_list(list_id),
        "cleardone": lambda: s.clear_shopping_list(list_id, True),
    }[action]()
    return back(f"/shoppinglist?list={list_id}")


@router.post("/shoppinglist/item/{item_id}/{action}", include_in_schema=False)
def shopping_list_item(request: Request, item_id: int, action: str):
    db = db_of(request)
    item = db.get("shopping_list", item_id)
    if item is None:
        raise GrocyError("Item not found", 404)
    if action == "toggle":
        require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
        db.update("shopping_list", item_id, {"done": 0 if item["done"] else 1})
    elif action == "delete":
        require(request, PERM_SHOPPINGLIST_ITEMS_DELETE)
        db.delete("shopping_list", item_id)
    return back(f"/shoppinglist?list={item['shopping_list_id']}")


# ===================================================================== recipes


@router.get("/recipes", include_in_schema=False)
def recipes(request: Request, recipe: int | None = None):
    db, cfg = db_of(request), cfg_of(request)
    rows = db.fetchall(
        "SELECT r.*, rr.need_fulfilled, rr.missing_products_count, rr.costs, rr.calories FROM recipes r "
        "LEFT JOIN recipes_resolved rr ON rr.recipe_id = r.id WHERE r.type = 'normal' ORDER BY r.name COLLATE NOCASE"
    )
    selected = positions = None
    if recipe:
        selected = db.get("recipes", recipe)
        positions = RecipesService(db, cfg).get_recipes_pos_resolved(recipe)
        products = {p["id"]: p for p in db.fetchall("SELECT id, name FROM products")}
        for pos in positions:
            pos["product_name"] = products.get(pos["product_id"], {}).get("name")
    return render(request, "recipes.html", rows=rows, selected=selected, positions=positions, **_lookups(db))


@router.post("/recipes/{recipe_id}/{action}", include_in_schema=False)
def recipe_action(request: Request, recipe_id: int, action: str):
    s = RecipesService(db_of(request), cfg_of(request))
    if action == "consume":
        require(request, PERM_STOCK_CONSUME)
        s.consume_recipe(recipe_id)
        msg = "Recipe consumed"
    elif action == "shoppinglist":
        require(request, PERM_SHOPPINGLIST_ITEMS_ADD)
        s.add_not_fulfilled_products_to_shopping_list(recipe_id)
        msg = "Missing products added to the shopping list"
    else:
        raise GrocyError("Unknown action")
    return back(f"/recipes?recipe={recipe_id}", msg)


# ===================================================================== chores / batteries / tasks


@router.get("/choresoverview", include_in_schema=False)
def chores_overview(request: Request):
    db = db_of(request)
    rows = ChoresService(db, cfg_of(request)).get_current()
    return render(request, "choresoverview.html", rows=rows, now=now())


@router.post("/choresoverview/{chore_id}/track", include_in_schema=False)
async def chores_track(request: Request, chore_id: int):
    require(request, PERM_CHORE_TRACK_EXECUTION)
    f = await form_of(request)
    ChoresService(db_of(request), cfg_of(request)).track_chore(
        chore_id, now(), request.state.user["id"], to_bool(f.get("skipped"))
    )
    return back("/choresoverview", "Chore tracked")


@router.get("/batteriesoverview", include_in_schema=False)
def batteries_overview(request: Request):
    rows = BatteriesService(db_of(request), cfg_of(request)).get_current()
    return render(request, "batteriesoverview.html", rows=rows, now=now())


@router.post("/batteriesoverview/{battery_id}/charge", include_in_schema=False)
def batteries_charge(request: Request, battery_id: int):
    require(request, PERM_BATTERIES_TRACK_CHARGE_CYCLE)
    BatteriesService(db_of(request), cfg_of(request)).track_charge_cycle(battery_id, now())
    return back("/batteriesoverview", "Charge cycle tracked")


@router.get("/tasks", include_in_schema=False)
def tasks(request: Request, show_done: int = 0):
    db = db_of(request)
    rows = TasksService(db, cfg_of(request)).get_current()
    if not show_done:
        rows = [r for r in rows if not r.get("done")]
    return render(request, "tasks.html", rows=rows, today=today(), show_done=show_done)


@router.post("/tasks/{task_id}/{action}", include_in_schema=False)
def task_action(request: Request, task_id: int, action: str):
    require(request, PERM_TASKS_MARK_COMPLETED)
    s = TasksService(db_of(request), cfg_of(request))
    if action == "complete":
        s.mark_task_as_completed(task_id, now())
    else:
        s.undo_task(task_id)
    return back("/tasks")


# ===================================================================== master data (generic)

MASTER_DATA = {
    "products": "Products",
    "locations": "Locations",
    "quantity_units": "Quantity units",
    "quantity_unit_conversions": "Quantity unit conversions",
    "product_groups": "Product groups",
    "product_barcodes": "Product barcodes",
    "shopping_locations": "Stores",
    "shopping_lists": "Shopping lists",
    "recipes": "Recipes",
    "recipes_pos": "Recipe ingredients",
    "chores": "Chores",
    "batteries": "Batteries",
    "tasks": "Tasks",
    "task_categories": "Task categories",
    "equipment": "Equipment",
    "meal_plan": "Meal plan",
    "meal_plan_sections": "Meal plan sections",
    "userfields": "Userfields",
    "userentities": "Userentities",
}

# Foreign keys: column -> referenced table
FOREIGN_KEYS = {
    "location_id": "locations",
    "default_consume_location_id": "locations",
    "shopping_location_id": "shopping_locations",
    "product_group_id": "product_groups",
    "product_id": "products",
    "parent_product_id": "products",
    "qu_id": "quantity_units",
    "qu_id_purchase": "quantity_units",
    "qu_id_stock": "quantity_units",
    "qu_id_consume": "quantity_units",
    "qu_id_price": "quantity_units",
    "from_qu_id": "quantity_units",
    "to_qu_id": "quantity_units",
    "recipe_id": "recipes",
    "category_id": "task_categories",
    "assigned_to_user_id": "users",
    "battery_id": "batteries",
    "section_id": "meal_plan_sections",
    "shopping_list_id": "shopping_lists",
}
HIDDEN_COLUMNS = {"id", "row_created_timestamp", "row_updated_timestamp"}
CHOICES = {
    "period_type": ["manually", "hourly", "daily", "weekly", "monthly", "yearly", "adaptive"],
    "assignment_type": ["no-assignment", "who-least-did-first", "random", "in-alphabetical-order"],
    "due_type": ["1", "2"],
}


def _require_master(entity):
    if entity not in MASTER_DATA:
        raise GrocyError("Unknown entity", 404)


def _fk_options(db, columns):
    options = {}
    for col in columns:
        table = FOREIGN_KEYS.get(col["name"])
        if table:
            label = "display_name" if table == "users" else "name"
            source = "users_dto" if table == "users" else table
            options[col["name"]] = db.fetchall(f"SELECT id, {label} AS name FROM {ident(source)} ORDER BY 2 COLLATE NOCASE")
    return options


@router.get("/masterdata/{entity}", include_in_schema=False)
def master_list(request: Request, entity: str):
    _require_master(entity)
    db = db_of(request)
    columns = [c for c in db.columns(entity) if c not in HIDDEN_COLUMNS]
    order = "name COLLATE NOCASE" if "name" in columns else "id"
    rows = db.fetchall(f"SELECT * FROM {ident(entity)} ORDER BY {order}")
    shown = [c for c in ("name", "description", "barcode", "amount", "factor", "day", "type", "entity", "caption") if c in columns]
    shown += [c for c in columns if c.endswith("_id") and c not in shown][:3]
    fk_names = {
        col: {o["id"]: o["name"] for o in opts}
        for col, opts in _fk_options(db, [{"name": c} for c in shown]).items()
    }
    return render(
        request, "masterdata_list.html", entity=entity, title=MASTER_DATA[entity], rows=rows,
        shown=shown or columns[:4], fk_names=fk_names, can_edit=has_permission(request, PERM_MASTER_DATA_EDIT),
    )


@router.get("/masterdata/{entity}/{object_id}", include_in_schema=False)
def master_form(request: Request, entity: str, object_id: str):
    _require_master(entity)
    db = db_of(request)
    columns = [
        dict(r) for r in db.execute(f"PRAGMA table_info({ident(entity)})").fetchall() if r["name"] not in HIDDEN_COLUMNS
    ]
    obj = {} if object_id == "new" else db.get(entity, int(object_id))
    if obj is None:
        raise GrocyError("Object not found", 404)
    return render(
        request, "masterdata_form.html", entity=entity, title=MASTER_DATA[entity], obj=obj, object_id=object_id,
        columns=columns, fk_options=_fk_options(db, columns), choices=CHOICES,
    )


@router.post("/masterdata/{entity}/{object_id}", include_in_schema=False)
async def master_save(request: Request, entity: str, object_id: str):
    _require_master(entity)
    require(request, PERM_MASTER_DATA_EDIT)
    db = db_of(request)
    f = await form_of(request)
    info = {r["name"]: dict(r) for r in db.execute(f"PRAGMA table_info({ident(entity)})").fetchall()}
    values = {}
    for name, col in info.items():
        if name in HIDDEN_COLUMNS:
            continue
        ctype = (col["type"] or "").upper()
        is_bool = ctype in ("TINYINT", "BOOLEAN")
        if is_bool:
            values[name] = 1 if f.get(name) == "on" else 0
            continue
        if name not in f:
            continue
        raw = f[name].strip()
        if raw == "":
            if col["notnull"] and col["dflt_value"] is None:
                raise GrocyError(f"{name} is required")
            values[name] = None if not col["notnull"] else col["dflt_value"]
            if values[name] is None and col["notnull"]:
                values.pop(name)
        elif ctype.startswith("INT"):
            values[name] = int(raw)
        elif ctype in ("REAL", "DECIMAL", "NUMERIC") or ctype.startswith("DECIMAL"):
            values[name] = float(raw)
        else:
            values[name] = sanitize_html(raw)
    with db.transaction():
        if object_id == "new":
            db.insert(entity, values)
        else:
            db.update(entity, int(object_id), values)
    return back(f"/masterdata/{entity}", "Saved")


@router.post("/masterdata/{entity}/{object_id}/delete", include_in_schema=False)
def master_delete(request: Request, entity: str, object_id: int):
    _require_master(entity)
    require(request, PERM_MASTER_DATA_EDIT)
    db_of(request).delete(entity, object_id)
    return back(f"/masterdata/{entity}", "Deleted")


# ===================================================================== users & api keys


@router.get("/users", include_in_schema=False)
def users(request: Request):
    require(request, PERM_USERS_READ)
    return render(request, "users.html", rows=db_of(request).fetchall("SELECT * FROM users_dto ORDER BY username"))


@router.post("/users", include_in_schema=False)
async def users_create(request: Request):
    require(request, PERM_USERS_CREATE)
    f = await form_of(request)
    if not f.get("password"):
        raise GrocyError("A password is required")
    UsersService(db_of(request), cfg_of(request)).create_user(
        f.get("username"), f.get("first_name") or None, f.get("last_name") or None, f["password"]
    )
    return back("/users", "User created")


@router.post("/users/{user_id}/delete", include_in_schema=False)
def users_delete(request: Request, user_id: int):
    require(request, PERM_ADMIN)
    if user_id == request.state.user["id"]:
        raise GrocyError("You cannot delete yourself")
    UsersService(db_of(request), cfg_of(request)).delete_user(user_id)
    return back("/users", "User deleted")


@router.get("/manageapikeys", include_in_schema=False)
def api_keys(request: Request):
    rows = db_of(request).fetchall(
        "SELECT * FROM api_keys WHERE user_id = ? ORDER BY row_created_timestamp DESC", (request.state.user["id"],)
    )
    return render(request, "apikeys.html", rows=rows, header=cfg_of(request).api_key_header_name)


@router.post("/manageapikeys/new", include_in_schema=False)
async def api_keys_new(request: Request):
    f = await form_of(request)
    ApiKeyService(db_of(request), cfg_of(request)).create_api_key(description=f.get("description") or None)
    return back("/manageapikeys", "API key created")


@router.post("/manageapikeys/{key_id}/delete", include_in_schema=False)
def api_keys_delete(request: Request, key_id: int):
    db = db_of(request)
    row = db.get("api_keys", key_id)
    if row and row["user_id"] == request.state.user["id"]:
        db.delete("api_keys", key_id)
    return back("/manageapikeys", "API key deleted")


def _make_stock_action_routes(name: str):
    def page(request: Request, product: int | None = None):
        return stock_action_page(request, name, product)

    async def post(request: Request):
        return await stock_action(request, name)

    router.add_api_route(f"/{name}", page, methods=["GET"], include_in_schema=False)
    router.add_api_route(f"/{name}", post, methods=["POST"], include_in_schema=False)


for _action in STOCK_ACTIONS:
    _make_stock_action_routes(_action)
