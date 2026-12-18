"""External barcode lookup (Open Food Facts) with optional product creation."""

from __future__ import annotations

import json
import re
import urllib.request

from .config import Config
from .db import Database, current_user_id
from .services.users import resolve_user_setting
from .util import GrocyError

USER_AGENT = "GrocyPython/1.0 (barcode lookup)"


def _fetch(url: str, timeout: float = 10.0) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as ex:
        return ex.code, b"", ""


def open_food_facts(db: Database, cfg: Config, barcode: str) -> dict | None:
    digits = re.sub(r"[^0-9]", "", barcode)
    if not digits:
        return None
    locale_field = "product_name_" + (cfg.default_locale or "en")[:2]
    status, body, _ = _fetch(
        f"https://world.openfoodfacts.org/api/v2/product/{digits}?fields=product_name,image_url,{locale_field}"
    )
    if status == 404 or not body:
        return None
    data = json.loads(body.decode("utf-8", "replace"))
    if data.get("status") != 1:
        return None
    product = data.get("product") or {}

    uid = current_user_id.get()
    location_id = int(resolve_user_setting(db, cfg, uid, "product_presets_location_id") or -1)
    if location_id == -1:
        location_id = db.scalar("SELECT id FROM locations WHERE active = 1 ORDER BY id LIMIT 1")
    qu_id = int(resolve_user_setting(db, cfg, uid, "product_presets_qu_id") or -1)
    if qu_id == -1:
        qu_id = db.scalar("SELECT id FROM quantity_units WHERE active = 1 ORDER BY id LIMIT 1")
    name = product.get(locale_field) or product.get("product_name") or digits
    return {
        "name": name,
        "location_id": location_id,
        "qu_id_purchase": qu_id,
        "qu_id_stock": qu_id,
        "__qu_factor_purchase_to_stock": 1,
        "__barcode": barcode,
        "__image_url": product.get("image_url") or "",
    }


def lookup(db: Database, cfg: Config, barcode: str, add_found_product: bool = False) -> dict | None:
    result = open_food_facts(db, cfg, barcode)
    if result is None or not add_found_product:
        return result
    if db.fetchone("SELECT 1 FROM products WHERE name = ?", (result["name"],)):
        raise GrocyError(f'Product "{result["name"]}" already exists')
    product = {k: v for k, v in result.items() if not k.startswith("__")}

    image_url = result.get("__image_url")
    if image_url and image_url.startswith(("http://", "https://")):
        try:
            status, data, ctype = _fetch(image_url)
            ext = image_url.rsplit("/", 1)[-1].rsplit(".", 1)[-1] if "." in image_url.rsplit("/", 1)[-1] else ""
            if not ext and "/" in ctype:
                ext = ctype.split("/")[1].split("+")[0].split(";")[0]
            if status == 200 and data and ext:
                folder = cfg.files_path / "productpictures"
                folder.mkdir(parents=True, exist_ok=True)
                file_name = f"{re.sub(r'[^A-Za-z0-9]', '', barcode)}.{ext}"
                (folder / file_name).write_bytes(data)
                product["picture_file_name"] = file_name
        except Exception:
            pass

    with db.transaction():
        new_id = db.insert("products", product)
        db.insert("product_barcodes", {"product_id": new_id, "barcode": result["__barcode"]})
        if result["qu_id_stock"] != result["qu_id_purchase"]:
            db.insert(
                "quantity_unit_conversions",
                {
                    "product_id": new_id,
                    "from_qu_id": result["qu_id_purchase"],
                    "to_qu_id": result["qu_id_stock"],
                    "factor": result["__qu_factor_purchase_to_stock"],
                },
            )
    result["id"] = new_id
    return result
