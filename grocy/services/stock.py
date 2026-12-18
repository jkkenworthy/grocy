"""Stock handling: purchase, consume, open, transfer, inventory, undo, shopping lists."""

from __future__ import annotations

from ..grocycode import PRODUCT, Grocycode, validate as is_grocycode
from ..util import NEVER_DUE, GrocyError, days_from_today, find, now, today, to_bool, uniqid
from . import BaseService

TRANSACTION_TYPE_CONSUME = "consume"
TRANSACTION_TYPE_INVENTORY_CORRECTION = "inventory-correction"
TRANSACTION_TYPE_PRODUCT_OPENED = "product-opened"
TRANSACTION_TYPE_PURCHASE = "purchase"
TRANSACTION_TYPE_SELF_PRODUCTION = "self-production"
TRANSACTION_TYPE_STOCK_EDIT_NEW = "stock-edit-new"
TRANSACTION_TYPE_STOCK_EDIT_OLD = "stock-edit-old"
TRANSACTION_TYPE_TRANSFER_FROM = "transfer_from"
TRANSACTION_TYPE_TRANSFER_TO = "transfer_to"


class StockService(BaseService):
    # ------------------------------------------------------------------ helpers

    def _product_exists(self, product_id) -> bool:
        return self.db.fetchone("SELECT 1 FROM products WHERE id = ? AND active = 1", (product_id,)) is not None

    def _require_product(self, product_id):
        if not self._product_exists(product_id):
            raise GrocyError("Product does not exist or is inactive")

    def _location_exists(self, location_id) -> bool:
        return self.db.fetchone("SELECT 1 FROM locations WHERE id = ? AND active = 1", (location_id,)) is not None

    def _require_shopping_list(self, list_id):
        if self.db.get("shopping_lists", list_id) is None:
            raise GrocyError("Shopping list does not exist")

    def _conversion_factor(self, product_id, from_qu_id, to_qu_id):
        row = self.db.fetchone(
            "SELECT factor FROM cache__quantity_unit_conversions_resolved WHERE product_id = ? AND from_qu_id = ? AND to_qu_id = ?",
            (product_id, from_qu_id, to_qu_id),
        )
        return row["factor"] if row else None

    def _log(self, **values) -> int:
        values.setdefault("user_id", self.user_id)
        return self.db.insert("stock_log", values)

    def _auto_add_missing_to_shopping_list(self):
        if to_bool(self.user_setting("shopping_list_auto_add_below_min_stock_amount")):
            list_id = self.user_setting("shopping_list_auto_add_below_min_stock_amount_list_id") or 1
            self.add_missing_products_to_shopping_list(int(list_id))

    def _print_label(self, product, stock_entry, due_date):
        if not (self.cfg.feature_flag_label_printer and self.cfg.label_printer_run_server and self.cfg.label_printer_webhook):
            return
        from ..webhooks import run_webhook

        data = {
            "product": product["name"],
            "grocycode": str(Grocycode(PRODUCT, product["id"], [stock_entry["stock_id"]])),
            "stock_entry": stock_entry,
            **self.cfg.label_printer_params,
        }
        if self.cfg.feature_flag_stock_best_before_date_tracking:
            data["due_date"] = f"DD: {due_date}"
        run_webhook(self.cfg.label_printer_webhook, data, self.cfg.label_printer_hook_json)

    # ------------------------------------------------------------------ queries

    def get_current_stock(self, where: str = "", params=()) -> list[dict]:
        rows = self.db.fetchall(f"SELECT * FROM stock_current {where}", params)
        if not rows:
            return []
        ids = [r["product_id"] for r in rows]
        products = {
            p["id"]: p
            for p in self.db.fetchall(
                "SELECT * FROM products WHERE id IN ({})".format(",".join("?" for _ in ids)), ids
            )
        }
        for row in rows:
            row["product"] = products.get(row["product_id"])
        return rows

    def get_due_products(self, days: int = 5, exclude_overdue: bool = False, due_type: int = -1) -> list[dict]:
        where = "WHERE best_before_date <= date('now', 'localtime', ? || ' days')"
        params: list = [str(int(days))]
        if exclude_overdue:
            where += " AND best_before_date >= date('now', 'localtime')"
        if due_type != -1:
            where += " AND due_type = ?"
            params.append(due_type)
        return self.get_current_stock(where, params)

    def get_missing_products(self) -> list[dict]:
        rows = self.db.fetchall("SELECT * FROM stock_missing_products")
        for row in rows:
            row["product"] = self.db.get("products", row["id"])
        return rows

    def get_current_stock_locations(self) -> list[dict]:
        return self.db.fetchall("SELECT * FROM stock_current_locations")

    def get_current_stock_location_content(self, include_out_of_stock_at_default_location=False) -> list[dict]:
        join = "LEFT JOIN" if include_out_of_stock_at_default_location else "JOIN"
        return self.db.fetchall(
            "SELECT IFNULL(sclc.location_id, p.location_id) AS location_id, p.id AS product_id, "
            "IFNULL(sclc.amount, 0) AS amount, IFNULL(sclc.amount_opened, 0) AS amount_opened "
            f"FROM products p {join} stock_current_location_content sclc ON sclc.product_id = p.id "
            "WHERE p.active = 1 ORDER BY p.name"
        )

    def get_product_details(self, product_id: int) -> dict:
        self._require_product(product_id)
        current = self.db.fetchone("SELECT * FROM stock_current WHERE product_id = ?", (product_id,)) or {
            "amount": 0,
            "value": 0,
            "amount_opened": 0,
            "amount_aggregated": 0,
            "amount_opened_aggregated": 0,
            "is_aggregated_amount": 0,
        }
        details = self.db.fetchone("SELECT * FROM uihelper_product_details WHERE id = ?", (product_id,)) or {}
        product = self.db.get("products", product_id)
        default_consume_location = None
        if product.get("default_consume_location_id"):
            default_consume_location = self.db.get("locations", product["default_consume_location_id"])
        return {
            "product": product,
            "product_barcodes": self.db.fetchall("SELECT * FROM product_barcodes WHERE product_id = ?", (product_id,)),
            "last_purchased": details.get("last_purchased_date"),
            "last_used": details.get("last_used_date"),
            "stock_amount": current["amount"],
            "stock_value": current["value"],
            "stock_amount_opened": current["amount_opened"],
            "stock_amount_aggregated": current["amount_aggregated"],
            "stock_amount_opened_aggregated": current["amount_opened_aggregated"],
            "quantity_unit_stock": self.db.get("quantity_units", product["qu_id_stock"]),
            "default_quantity_unit_purchase": self.db.get("quantity_units", product["qu_id_purchase"]),
            "default_quantity_unit_consume": self.db.get("quantity_units", product.get("qu_id_consume")),
            "quantity_unit_price": self.db.get("quantity_units", product.get("qu_id_price")),
            "last_price": details.get("last_purchased_price"),
            "avg_price": details.get("average_price"),
            "oldest_price": details.get("current_price"),  # Deprecated
            "current_price": details.get("current_price"),
            "last_shopping_location_id": details.get("last_purchased_shopping_location_id"),
            "default_shopping_location_id": product.get("shopping_location_id"),
            "next_due_date": details.get("next_due_date"),
            "location": self.db.get("locations", product.get("location_id")),
            "average_shelf_life_days": details.get("average_shelf_life_days"),
            "spoil_rate_percent": details.get("spoil_rate"),
            "is_aggregated_amount": current["is_aggregated_amount"],
            "has_childs": bool(details.get("has_childs")),
            "default_consume_location": default_consume_location,
            "qu_conversion_factor_purchase_to_stock": details.get("qu_factor_purchase_to_stock"),
            "qu_conversion_factor_price_to_stock": details.get("qu_factor_price_to_stock"),
        }

    def get_product_id_from_barcode(self, barcode: str) -> int:
        if is_grocycode(barcode):
            code = Grocycode.parse(barcode)
            if code.type != PRODUCT:
                raise GrocyError("Invalid Grocycode")
            return code.id
        row = self.db.fetchone("SELECT product_id FROM product_barcodes WHERE barcode = ? COLLATE NOCASE", (barcode,))
        if row is None:
            raise GrocyError(f"No product with barcode {barcode} found")
        return row["product_id"]

    def get_product_price_history(self, product_id: int) -> list[dict]:
        self._require_product(product_id)
        shopping_locations = self.db.fetchall("SELECT * FROM shopping_locations")
        return [
            {
                "date": r["purchased_date"],
                "price": r["price"],
                "shopping_location": find(shopping_locations, "id", r["shopping_location_id"]),
            }
            for r in self.db.fetchall(
                "SELECT * FROM products_price_history WHERE product_id = ? ORDER BY purchased_date DESC", (product_id,)
            )
        ]

    def get_product_stock_entries(self, product_id, location_id=None, exclude_opened=False, include_sub_products=False):
        params: list = []
        if include_sub_products:
            where = "(product_id IN (SELECT sub_product_id FROM products_resolved WHERE parent_product_id = ?) OR product_id = ?)"
            params += [product_id, product_id]
        else:
            where = "product_id = ?"
            params.append(product_id)
        where += " AND open = 0" if exclude_opened else " AND open IN (0, 1)"
        if location_id is not None:
            where += " AND location_id = ?"
            params.append(location_id)
        return self.db.fetchall(f"SELECT * FROM stock_next_use WHERE {where}", params)

    def get_product_stock_locations(self, product_id, include_sub_products=False):
        if include_sub_products:
            return self.db.fetchall(
                "SELECT * FROM stock_current_locations WHERE product_id IN "
                "(SELECT sub_product_id FROM products_resolved WHERE parent_product_id = ?) OR product_id = ?",
                (product_id, product_id),
            )
        return self.db.fetchall("SELECT * FROM stock_current_locations WHERE product_id = ?", (product_id,))

    def get_location_stock_entries(self, location_id):
        if not self._location_exists(location_id):
            raise GrocyError("Location does not exist")
        return self.db.fetchall("SELECT * FROM stock WHERE location_id = ?", (location_id,))

    def get_stock_entry(self, entry_id):
        return self.db.get("stock", entry_id)

    # ------------------------------------------------------------------ bookings

    def add_product(
        self,
        product_id: int,
        amount: float,
        best_before_date=None,
        transaction_type=TRANSACTION_TYPE_PURCHASE,
        purchased_date=None,
        price=None,
        location_id=None,
        shopping_location_id=None,
        transaction_id=None,
        stock_label_type=0,
        add_exact_amount=False,
        note=None,
    ) -> str:
        self._require_product(product_id)
        amount = float(amount)
        if amount <= 0:
            raise GrocyError("Amount can't be <= 0")
        if transaction_type not in (
            TRANSACTION_TYPE_PURCHASE,
            TRANSACTION_TYPE_INVENTORY_CORRECTION,
            TRANSACTION_TYPE_SELF_PRODUCTION,
        ):
            raise GrocyError(f"Transaction type {transaction_type} is not valid (StockService.AddProduct)")

        details = self.get_product_details(product_id)
        product = details["product"]
        purchased_date = purchased_date or today()

        # Tare weight handling: the given amount is the new gross total
        if product["enable_tare_weight_handling"] == 1:
            tare = product["tare_weight"]
            if add_exact_amount:
                amount = details["stock_amount"] + tare + amount
            if amount <= tare + details["stock_amount"]:
                raise GrocyError("The amount cannot be lower or equal than the defined tare weight + current stock amount")
            amount = amount - details["stock_amount"] - tare

        if location_id is None:
            location_id = product["location_id"]
        if best_before_date is None:
            location = self.db.get("locations", location_id) if location_id is not None else None
            if location_id is not None and (location is None or not location.get("active", 1)):
                raise GrocyError("Location does not exist")
            freeze_days = product.get("default_best_before_days_after_freezing")
            if (
                self.cfg.feature_flag_stock_product_freezing
                and location is not None
                and location.get("is_freezer") == 1
                and freeze_days is not None
                and freeze_days >= -1
            ):
                best_before_date = NEVER_DUE if freeze_days == -1 else days_from_today(freeze_days)
            elif product["default_best_before_days"] == -1:
                best_before_date = NEVER_DUE
            elif product["default_best_before_days"] > 0:
                best_before_date = days_from_today(product["default_best_before_days"])
            else:
                best_before_date = today()

        transaction_id = transaction_id or uniqid()

        with self.db.transaction():
            if int(stock_label_type or 0) == 2:
                # Label per unit => one stock entry per unit
                units = [1.0] * int(amount)
            else:
                units = [amount]
            for unit_amount in units:
                stock_id = uniqid("x") if len(units) > 1 or int(stock_label_type or 0) == 2 else uniqid()
                entry = {
                    "product_id": product_id,
                    "amount": unit_amount,
                    "best_before_date": best_before_date,
                    "purchased_date": purchased_date,
                    "stock_id": stock_id,
                    "price": price,
                    "location_id": location_id,
                    "shopping_location_id": shopping_location_id,
                    "note": note,
                }
                self._log(**entry, transaction_type=transaction_type, transaction_id=transaction_id)
                entry["id"] = self.db.insert("stock", entry)
                if int(stock_label_type or 0) in (1, 2):
                    self._print_label(product, entry, best_before_date)
            self.compact_stock_entries(product_id)
        return transaction_id

    def consume_product(
        self,
        product_id: int,
        amount: float,
        spoiled: bool = False,
        transaction_type=TRANSACTION_TYPE_CONSUME,
        specific_stock_entry_id="default",
        recipe_id=None,
        location_id=None,
        transaction_id=None,
        allow_subproduct_substitution=False,
        consume_exact_amount=False,
    ) -> str:
        self._require_product(product_id)
        amount = float(amount)
        if amount <= 0:
            raise GrocyError("Amount can't be <= 0")
        if location_id is not None and not self._location_exists(location_id):
            raise GrocyError("Location does not exist")
        if transaction_type not in (TRANSACTION_TYPE_CONSUME, TRANSACTION_TYPE_INVENTORY_CORRECTION):
            raise GrocyError(f"Transaction type {transaction_type} is not valid (StockService.ConsumeProduct)")

        details = self.get_product_details(product_id)
        product = details["product"]

        if product["enable_tare_weight_handling"] == 1:
            tare = product["tare_weight"]
            if consume_exact_amount:
                amount = details["stock_amount"] + tare - amount
            if amount < tare:
                raise GrocyError("The amount cannot be lower than the defined tare weight")
            amount = abs(amount - details["stock_amount"] - tare)

        entries = self.get_product_stock_entries(product_id, location_id, False, allow_subproduct_substitution)
        if specific_stock_entry_id not in (None, "", "default"):
            entries = [e for e in entries if e["stock_id"] == specific_stock_entry_id]

        if location_id is None:
            total = self.db.scalar("SELECT IFNULL(SUM(amount), 0) FROM stock WHERE product_id = ?", (product_id,))
        else:
            total = self.db.scalar(
                "SELECT IFNULL(SUM(amount), 0) FROM stock WHERE product_id = ? AND location_id = ?",
                (product_id, location_id),
            )
        if allow_subproduct_substitution:
            total = sum(e["amount"] for e in entries) if entries else total
        if amount > total + 1e-9:
            raise GrocyError(
                "Amount to be consumed cannot be > current unopened stock amount (if supplied, at the desired location)"
            )

        transaction_id = transaction_id or uniqid()
        with self.db.transaction():
            for entry in entries:
                if amount <= 1e-12:
                    break
                factor = None
                if allow_subproduct_substitution and entry["product_id"] != product_id:
                    sub_product = self.db.get("products", entry["product_id"])
                    factor = self._conversion_factor(entry["product_id"], product["qu_id_stock"], sub_product["qu_id_stock"])
                    if factor is not None:
                        amount *= factor

                take = min(amount, entry["amount"])
                self._log(
                    product_id=entry["product_id"],
                    amount=-take,
                    best_before_date=entry["best_before_date"],
                    purchased_date=entry["purchased_date"],
                    used_date=today(),
                    spoiled=int(bool(spoiled)),
                    stock_id=entry["stock_id"],
                    transaction_type=transaction_type,
                    price=entry["price"],
                    opened_date=entry["opened_date"],
                    recipe_id=recipe_id,
                    transaction_id=transaction_id,
                    location_id=entry["location_id"],
                    note=entry["note"],
                    shopping_location_id=entry["shopping_location_id"],
                )
                if amount >= entry["amount"]:
                    self.db.delete("stock", entry["id"])
                    amount -= entry["amount"]
                    if factor is not None:
                        amount /= factor
                else:
                    self.db.update("stock", entry["id"], {"amount": entry["amount"] - amount})
                    amount = 0
            self._auto_add_missing_to_shopping_list()
        return transaction_id

    def edit_stock_entry(
        self, stock_row_id, amount, best_before_date, location_id, shopping_location_id, price, open_, purchased_date, note=None
    ) -> str:
        row = self.db.get("stock", stock_row_id)
        if row is None:
            raise GrocyError("Stock does not exist")
        correlation_id = uniqid()
        transaction_id = uniqid()
        opened_date = row["opened_date"]
        if to_bool(open_) and opened_date is None:
            opened_date = today()
        elif not to_bool(open_):
            opened_date = None
        with self.db.transaction():
            self._log(
                product_id=row["product_id"],
                amount=row["amount"],
                best_before_date=row["best_before_date"],
                purchased_date=row["purchased_date"],
                stock_id=row["stock_id"],
                transaction_type=TRANSACTION_TYPE_STOCK_EDIT_OLD,
                price=row["price"],
                opened_date=row["opened_date"],
                location_id=row["location_id"],
                shopping_location_id=row["shopping_location_id"],
                correlation_id=correlation_id,
                transaction_id=transaction_id,
                stock_row_id=row["id"],
                note=row["note"],
            )
            self.db.update(
                "stock",
                row["id"],
                {
                    "amount": amount,
                    "price": price,
                    "best_before_date": best_before_date,
                    "location_id": location_id,
                    "shopping_location_id": shopping_location_id,
                    "opened_date": opened_date,
                    "open": int(to_bool(open_)),
                    "purchased_date": purchased_date,
                    "note": note,
                },
            )
            self._log(
                product_id=row["product_id"],
                amount=amount,
                best_before_date=best_before_date,
                purchased_date=purchased_date,
                stock_id=row["stock_id"],
                transaction_type=TRANSACTION_TYPE_STOCK_EDIT_NEW,
                price=price,
                opened_date=opened_date,
                location_id=location_id,
                shopping_location_id=shopping_location_id,
                correlation_id=correlation_id,
                transaction_id=transaction_id,
                stock_row_id=row["id"],
                note=note,
            )
            self.compact_stock_entries(row["product_id"])
        return transaction_id

    def inventory_product(
        self,
        product_id: int,
        new_amount: float,
        best_before_date=None,
        location_id=None,
        price=None,
        shopping_location_id=None,
        purchased_date=None,
        stock_label_type=0,
        note=None,
    ):
        self._require_product(product_id)
        details = self.get_product_details(product_id)
        product = details["product"]
        new_amount = float(new_amount)
        if price is None:
            price = details["last_price"]
        if shopping_location_id is None:
            shopping_location_id = details["last_shopping_location_id"]
        purchased_date = purchased_date or today()
        tare = product["tare_weight"] if product["enable_tare_weight_handling"] == 1 else 0
        current = details["stock_amount"] + tare

        if abs(new_amount - current) < 1e-9:
            raise GrocyError("The new amount cannot equal the current stock amount")
        if new_amount > current:
            booking = new_amount if tare else new_amount - details["stock_amount"]
            return self.add_product(
                product_id,
                booking,
                best_before_date,
                TRANSACTION_TYPE_INVENTORY_CORRECTION,
                purchased_date,
                price,
                location_id,
                shopping_location_id,
                None,
                stock_label_type,
                False,
                note,
            )
        booking = new_amount if tare else details["stock_amount"] - new_amount
        return self.consume_product(product_id, booking, False, TRANSACTION_TYPE_INVENTORY_CORRECTION)

    def open_product(
        self, product_id: int, amount: float, location_id=None, specific_stock_entry_id="default", transaction_id=None,
        allow_subproduct_substitution=False,
    ) -> str:
        self._require_product(product_id)
        product = self.db.get("products", product_id)
        amount = float(amount)
        if product.get("disable_open") == 1:
            raise GrocyError("Product can't be opened")
        if product["enable_tare_weight_handling"] == 1:
            raise GrocyError("Opening tare weight handling enabled products is not supported")

        entries = self.get_product_stock_entries(product_id, location_id, True, allow_subproduct_substitution)
        if location_id is None:
            unopened = self.db.scalar("SELECT IFNULL(SUM(amount), 0) FROM stock WHERE product_id = ? AND open = 0", (product_id,))
        else:
            unopened = self.db.scalar(
                "SELECT IFNULL(SUM(amount), 0) FROM stock WHERE product_id = ? AND open = 0 AND location_id = ?",
                (product_id, location_id),
            )
        if allow_subproduct_substitution:
            unopened = sum(e["amount"] for e in entries)
        if amount > unopened + 1e-9:
            raise GrocyError(
                "Amount to be opened cannot be > current unopened stock amount (if supplied, at the desired location)"
            )
        if specific_stock_entry_id not in (None, "", "default"):
            entries = [e for e in entries if e["stock_id"] == specific_stock_entry_id]

        transaction_id = transaction_id or uniqid()
        with self.db.transaction():
            for entry in entries:
                if amount <= 1e-12:
                    break
                new_bbd = entry["best_before_date"]
                days_after_open = product.get("default_best_before_days_after_open") or 0
                if days_after_open > 0:
                    new_bbd = min(days_from_today(days_after_open), entry["best_before_date"])
                    if product.get("auto_reprint_stock_label") == 1 and new_bbd != entry["best_before_date"]:
                        self._print_label(product, entry, new_bbd)

                if allow_subproduct_substitution and entry["product_id"] != product_id:
                    sub_product = self.db.get("products", entry["product_id"])
                    factor = self._conversion_factor(entry["product_id"], product["qu_id_stock"], sub_product["qu_id_stock"])
                    if factor is not None:
                        amount *= factor

                log = dict(
                    product_id=entry["product_id"],
                    best_before_date=entry["best_before_date"],
                    purchased_date=entry["purchased_date"],
                    stock_id=entry["stock_id"],
                    location_id=entry["location_id"],
                    shopping_location_id=entry["shopping_location_id"],
                    transaction_type=TRANSACTION_TYPE_PRODUCT_OPENED,
                    price=entry["price"],
                    opened_date=today(),
                    transaction_id=transaction_id,
                    note=entry["note"],
                )
                if amount >= entry["amount"]:
                    self._log(**log, amount=entry["amount"])
                    self.db.update("stock", entry["id"], {"open": 1, "opened_date": today(), "best_before_date": new_bbd})
                    opened_amount = entry["amount"]
                    amount -= entry["amount"]
                else:
                    # Split: the rest stays unopened in a new stock entry
                    self.db.insert(
                        "stock",
                        {
                            "product_id": entry["product_id"],
                            "amount": entry["amount"] - amount,
                            "best_before_date": entry["best_before_date"],
                            "purchased_date": entry["purchased_date"],
                            "location_id": entry["location_id"],
                            "shopping_location_id": entry["shopping_location_id"],
                            "stock_id": uniqid(),
                            "price": entry["price"],
                            "note": entry["note"],
                        },
                    )
                    self._log(**log, amount=amount)
                    self.db.update(
                        "stock",
                        entry["id"],
                        {"amount": amount, "open": 1, "opened_date": today(), "best_before_date": new_bbd},
                    )
                    opened_amount = amount
                    amount = 0

                if product.get("move_on_open") == 1:
                    to_location = product.get("default_consume_location_id")
                    if to_location and to_location != entry["location_id"]:
                        self.transfer_product(
                            entry["product_id"], opened_amount, entry["location_id"], to_location, entry["stock_id"], transaction_id
                        )
            self._auto_add_missing_to_shopping_list()
        return transaction_id

    def transfer_product(
        self, product_id: int, amount: float, location_id_from: int, location_id_to: int, specific_stock_entry_id="default",
        transaction_id=None,
    ) -> str:
        self._require_product(product_id)
        if not self._location_exists(location_id_from):
            raise GrocyError("Source location does not exist")
        if not self._location_exists(location_id_to):
            raise GrocyError("Destination location does not exist")
        details = self.get_product_details(product_id)
        product = details["product"]
        if product["enable_tare_weight_handling"] == 1:
            raise GrocyError("Transferring tare weight enabled products is not yet possible")

        amount = float(amount)
        available = self.db.scalar(
            "SELECT IFNULL(SUM(amount), 0) FROM stock WHERE product_id = ? AND location_id = ?", (product_id, location_id_from)
        )
        if amount > available + 1e-9:
            raise GrocyError("Amount to be transferred cannot be > current stock amount at the source location")
        entries = self.get_product_stock_entries(product_id, location_id_from)
        if specific_stock_entry_id not in (None, "", "default"):
            entries = [e for e in entries if e["stock_id"] == specific_stock_entry_id]

        loc_from = self.db.get("locations", location_id_from)
        loc_to = self.db.get("locations", location_id_to)
        transaction_id = transaction_id or uniqid()
        with self.db.transaction():
            for entry in entries:
                if amount <= 1e-12:
                    break
                new_bbd = entry["best_before_date"]
                if self.cfg.feature_flag_stock_product_freezing:
                    freeze = product.get("default_best_before_days_after_freezing") or 0
                    thaw = product.get("default_best_before_days_after_thawing") or 0
                    if loc_from["is_freezer"] == 0 and loc_to["is_freezer"] == 1 and (freeze > 0 or freeze == -1):
                        new_bbd = NEVER_DUE if freeze == -1 else days_from_today(freeze)
                    if loc_from["is_freezer"] == 1 and loc_to["is_freezer"] == 0 and thaw > 0:
                        new_bbd = days_from_today(thaw)
                    if product.get("auto_reprint_stock_label") == 1 and new_bbd != entry["best_before_date"]:
                        self._print_label(product, entry, new_bbd)

                correlation_id = uniqid()
                moved = min(amount, entry["amount"])
                common = dict(
                    product_id=entry["product_id"],
                    purchased_date=entry["purchased_date"],
                    stock_id=entry["stock_id"],
                    price=entry["price"],
                    opened_date=entry["opened_date"],
                    shopping_location_id=entry["shopping_location_id"],
                    correlation_id=correlation_id,
                    transaction_id=transaction_id,
                    note=entry["note"],
                )
                self._log(
                    **common, amount=-moved, best_before_date=entry["best_before_date"],
                    transaction_type=TRANSACTION_TYPE_TRANSFER_FROM, location_id=entry["location_id"],
                )
                self._log(
                    **common, amount=moved, best_before_date=new_bbd,
                    transaction_type=TRANSACTION_TYPE_TRANSFER_TO, location_id=location_id_to,
                )
                if amount >= entry["amount"]:
                    self.db.update("stock", entry["id"], {"location_id": location_id_to, "best_before_date": new_bbd})
                    amount -= entry["amount"]
                else:
                    self.db.update("stock", entry["id"], {"amount": entry["amount"] - amount})
                    self.db.insert(
                        "stock",
                        {
                            "product_id": entry["product_id"],
                            "amount": amount,
                            "best_before_date": new_bbd,
                            "purchased_date": entry["purchased_date"],
                            "stock_id": entry["stock_id"],
                            "price": entry["price"],
                            "location_id": location_id_to,
                            "shopping_location_id": entry["shopping_location_id"],
                            "open": entry["open"],
                            "opened_date": entry["opened_date"],
                            "note": entry["note"],
                        },
                    )
                    amount = 0
        return transaction_id

    # ------------------------------------------------------------------ undo

    def _mark_undone(self, log_id):
        self.db.update("stock_log", log_id, {"undone": 1, "undone_timestamp": now()})

    def undo_booking(self, booking_id, skip_correlated_bookings=False):
        log = self.db.fetchone("SELECT * FROM stock_log WHERE id = ? AND undone = 0", (booking_id,))
        if log is None:
            raise GrocyError("Booking does not exist or was already undone")

        with self.db.transaction():
            if not skip_correlated_bookings and log["correlation_id"]:
                for booking in self.db.fetchall(
                    "SELECT id FROM stock_log WHERE undone = 0 AND correlation_id = ? ORDER BY id DESC", (log["correlation_id"],)
                ):
                    self.undo_booking(booking["id"], True)
                return

            has_subsequent = self.db.scalar(
                "SELECT COUNT(*) FROM stock_log WHERE stock_id = ? AND id > ? AND undone = 0 "
                "AND (correlation_id IS NULL OR correlation_id != IFNULL(?, ''))",
                (log["stock_id"], log["id"], log["correlation_id"]),
            )
            if has_subsequent:
                raise GrocyError("Booking has subsequent dependent bookings, undo not possible")

            ttype = log["transaction_type"]
            if ttype in (TRANSACTION_TYPE_PURCHASE, TRANSACTION_TYPE_SELF_PRODUCTION) or (
                ttype == TRANSACTION_TYPE_INVENTORY_CORRECTION and log["amount"] > 0
            ):
                self.db.execute("DELETE FROM stock WHERE stock_id = ?", (log["stock_id"],))
            elif ttype == TRANSACTION_TYPE_CONSUME or (ttype == TRANSACTION_TYPE_INVENTORY_CORRECTION and log["amount"] < 0):
                self.db.insert(
                    "stock",
                    {
                        "product_id": log["product_id"],
                        "amount": -log["amount"],
                        "best_before_date": log["best_before_date"],
                        "purchased_date": log["purchased_date"],
                        "stock_id": log["stock_id"],
                        "price": log["price"],
                        "opened_date": log["opened_date"],
                        "open": int(log["opened_date"] is not None),
                        "location_id": log["location_id"],
                        "note": log["note"],
                        "shopping_location_id": log["shopping_location_id"],
                    },
                )
            elif ttype == TRANSACTION_TYPE_TRANSFER_TO:
                row = self.db.fetchone(
                    "SELECT * FROM stock WHERE stock_id = ? AND location_id = ?", (log["stock_id"], log["location_id"])
                )
                if row is None:
                    raise GrocyError("Booking does not exist or was already undone")
                new_amount = row["amount"] - log["amount"]
                if abs(new_amount) < 1e-9:
                    self.db.delete("stock", row["id"])
                else:
                    self.db.update("stock", row["id"], {"amount": new_amount})
            elif ttype == TRANSACTION_TYPE_TRANSFER_FROM:
                row = self.db.fetchone(
                    "SELECT * FROM stock WHERE stock_id = ? AND location_id = ?", (log["stock_id"], log["location_id"])
                )
                if row is None:
                    self.db.insert(
                        "stock",
                        {
                            "product_id": log["product_id"],
                            "amount": -log["amount"],
                            "best_before_date": log["best_before_date"],
                            "purchased_date": log["purchased_date"],
                            "stock_id": log["stock_id"],
                            "price": log["price"],
                            "opened_date": log["opened_date"],
                            "open": int(log["opened_date"] is not None),
                            "location_id": log["location_id"],
                            "note": log["note"],
                            "shopping_location_id": log["shopping_location_id"],
                        },
                    )
                else:
                    self.db.update("stock", row["id"], {"amount": row["amount"] - log["amount"]})
            elif ttype == TRANSACTION_TYPE_PRODUCT_OPENED:
                row = self.db.fetchone(
                    "SELECT id FROM stock WHERE stock_id = ? AND amount = ? AND purchased_date = ? LIMIT 1",
                    (log["stock_id"], log["amount"], log["purchased_date"]),
                )
                if row:
                    self.db.update(
                        "stock", row["id"], {"open": 0, "opened_date": None, "best_before_date": log["best_before_date"]}
                    )
            elif ttype == TRANSACTION_TYPE_STOCK_EDIT_NEW:
                pass
            elif ttype == TRANSACTION_TYPE_STOCK_EDIT_OLD:
                row = self.db.get("stock", log["stock_row_id"])
                if row is None:
                    raise GrocyError("Booking does not exist or was already undone")
                self.db.update(
                    "stock",
                    row["id"],
                    {
                        "amount": log["amount"],
                        "best_before_date": log["best_before_date"],
                        "purchased_date": log["purchased_date"],
                        "price": log["price"],
                        "location_id": log["location_id"],
                        "open": int(log["opened_date"] is not None),
                        "opened_date": log["opened_date"],
                        "note": log["note"],
                    },
                )
            else:
                raise GrocyError("This booking cannot be undone")
            self._mark_undone(log["id"])

    def undo_transaction(self, transaction_id):
        bookings = self.db.fetchall(
            "SELECT id FROM stock_log WHERE undone = 0 AND transaction_id = ? ORDER BY id DESC", (transaction_id,)
        )
        if not bookings:
            raise GrocyError("This transaction was not found or already undone")
        with self.db.transaction():
            for booking in bookings:
                self.undo_booking(booking["id"], True)

    # ------------------------------------------------------------------ products

    def merge_products(self, keep_id: int, remove_id: int):
        if not self._product_exists(keep_id):
            raise GrocyError("productIdToKeep does not exist or is inactive")
        if not self._product_exists(remove_id):
            raise GrocyError("productIdToRemove does not exist or is inactive")
        if keep_id == remove_id:
            raise GrocyError("productIdToKeep cannot equal productIdToRemove")
        keep = self.db.get("products", keep_id)
        remove = self.db.get("products", remove_id)
        factor = self._conversion_factor(remove_id, remove["qu_id_stock"], keep["qu_id_stock"]) or 1.0
        p = {"keep": keep_id, "remove": remove_id, "factor": factor}
        with self.db.transaction():
            for sql in (
                "UPDATE stock SET product_id = :keep, amount = amount * :factor WHERE product_id = :remove",
                "UPDATE stock_log SET product_id = :keep, amount = amount * :factor WHERE product_id = :remove",
                "UPDATE product_barcodes SET product_id = :keep WHERE product_id = :remove",
                "UPDATE quantity_unit_conversions SET product_id = :keep WHERE product_id = :remove",
                "UPDATE recipes_pos SET product_id = :keep, amount = amount * :factor WHERE product_id = :remove",
                "UPDATE recipes SET product_id = :keep WHERE product_id = :remove",
                "UPDATE meal_plan SET product_id = :keep, product_amount = product_amount * :factor WHERE product_id = :remove",
                "UPDATE shopping_list SET product_id = :keep, amount = amount * :factor WHERE product_id = :remove",
                "DELETE FROM products WHERE id = :remove",
            ):
                self.db.execute(sql, {k: v for k, v in p.items() if ":" + k in sql})

    _COPY_PRODUCT_COLUMNS = (
        "description, product_group_id, active, location_id, shopping_location_id, qu_id_purchase, qu_id_stock, "
        "min_stock_amount, default_best_before_days, default_best_before_days_after_open, "
        "default_best_before_days_after_freezing, default_best_before_days_after_thawing, picture_file_name, "
        "enable_tare_weight_handling, tare_weight, not_check_stock_fulfillment_for_recipes, parent_product_id, calories, "
        "cumulate_min_stock_amount_of_sub_products, due_type, quick_consume_amount, hide_on_stock_overview, "
        "default_stock_label_type, should_not_be_frozen, treat_opened_as_out_of_stock, no_own_stock, "
        "default_consume_location_id, move_on_open, row_created_timestamp, qu_id_consume, auto_reprint_stock_label, "
        "quick_open_amount, qu_id_price, disable_open, default_purchase_price_type"
    )

    def copy_product(self, product_id: int) -> int:
        product = self.db.get("products", product_id)
        if product is None:
            raise GrocyError("Product does not exist")
        cols = self._COPY_PRODUCT_COLUMNS
        with self.db.transaction():
            new_id = self.db.execute(
                f"INSERT INTO products (name, {cols}) SELECT ?, {cols} FROM products WHERE id = ?",
                (f"Copy of {product['name']}", product_id),
            ).lastrowid
            # Remove conversions auto created by triggers, then copy the product specific ones
            self.db.execute("DELETE FROM quantity_unit_conversions WHERE product_id = ?", (new_id,))
            self.db.execute(
                """INSERT INTO quantity_unit_conversions (product_id, from_qu_id, to_qu_id, factor)
                SELECT ?, from_qu_id, to_qu_id, factor FROM quantity_unit_conversions q
                WHERE q.product_id = ? AND q.id = (
                    SELECT MIN(q2.id) FROM quantity_unit_conversions q2
                    WHERE q2.product_id = q.product_id
                    AND MIN(q2.from_qu_id, q2.to_qu_id) = MIN(q.from_qu_id, q.to_qu_id)
                    AND MAX(q2.from_qu_id, q2.to_qu_id) = MAX(q.from_qu_id, q.to_qu_id))""",
                (new_id, product_id),
            )
            self.db.execute(
                "INSERT INTO userfield_values (field_id, object_id, value) SELECT id, ?, value "
                "FROM userfield_values_resolved WHERE entity = 'products' AND object_id = ?",
                (new_id, product_id),
            )
        return new_id

    def compact_stock_entries(self, product_id=None):
        if product_id is None:
            splits = self.db.fetchall("SELECT * FROM stock_splits")
        else:
            splits = self.db.fetchall("SELECT * FROM stock_splits WHERE product_id = ?", (product_id,))
        for split in splits:
            with self.db.transaction():
                keep_stock_id = split["stock_id_to_keep"]
                for stock_id in str(split["stock_id_group"]).split(","):
                    if stock_id != keep_stock_id:
                        self.db.execute("UPDATE stock SET stock_id = ? WHERE stock_id = ?", (keep_stock_id, stock_id))
                        self.db.execute("UPDATE stock_log SET stock_id = ? WHERE stock_id = ?", (keep_stock_id, stock_id))
                for entry_id in str(split["id_group"]).split(","):
                    if int(entry_id) != int(split["id_to_keep"]):
                        self.db.delete("stock", int(entry_id))
                    else:
                        self.db.update("stock", int(entry_id), {"amount": split["total_amount"]})

    # ------------------------------------------------------------------ shopping list

    def add_missing_products_to_shopping_list(self, list_id: int = 1):
        self._require_shopping_list(list_id)
        with self.db.transaction():
            for missing in self.get_missing_products():
                amount = round(missing["amount_missing"], 2)
                existing = self.db.fetchone("SELECT * FROM shopping_list WHERE product_id = ?", (missing["id"],))
                if existing:
                    if existing["amount"] < amount:
                        self.db.update("shopping_list", existing["id"], {"amount": amount, "shopping_list_id": list_id})
                else:
                    self.db.insert(
                        "shopping_list",
                        {
                            "product_id": missing["id"],
                            "amount": amount,
                            "shopping_list_id": list_id,
                            "qu_id": missing["product"]["qu_id_purchase"],
                        },
                    )

    def _add_due_products(self, products, list_id):
        self._require_shopping_list(list_id)
        with self.db.transaction():
            for row in products:
                if not self.db.fetchone("SELECT 1 FROM shopping_list WHERE product_id = ?", (row["product_id"],)):
                    self.db.insert(
                        "shopping_list",
                        {
                            "product_id": row["product_id"],
                            "amount": 1,
                            "shopping_list_id": list_id,
                            "qu_id": row["product"]["qu_id_purchase"],
                        },
                    )

    def add_overdue_products_to_shopping_list(self, list_id: int = 1):
        self._add_due_products(self.get_due_products(-1), list_id)

    def add_expired_products_to_shopping_list(self, list_id: int = 1):
        self._add_due_products(self.get_due_products(1, False, 2), list_id)

    def add_product_to_shopping_list(self, product_id, amount=1, qu_id=-1, note=None, list_id=1):
        self._require_shopping_list(list_id)
        self._require_product(product_id)
        if qu_id in (None, -1, "-1"):
            qu_id = self.db.get("products", product_id)["qu_id_purchase"]
        existing = self.db.fetchone(
            "SELECT * FROM shopping_list WHERE product_id = ? AND shopping_list_id = ?", (product_id, list_id)
        )
        if existing:
            self.db.update(
                "shopping_list", existing["id"], {"amount": existing["amount"] + float(amount), "note": note}
            )
        else:
            self.db.insert(
                "shopping_list",
                {"product_id": product_id, "amount": amount, "qu_id": qu_id, "shopping_list_id": list_id, "note": note},
            )

    def remove_product_from_shopping_list(self, product_id, amount=1, list_id=1):
        self._require_shopping_list(list_id)
        row = self.db.fetchone(
            "SELECT * FROM shopping_list WHERE product_id = ? AND shopping_list_id = ?", (product_id, list_id)
        )
        if not row:
            return
        decimals = int(self.user_setting("stock_decimal_places_amounts") or 4)
        new_amount = row["amount"] - float(amount)
        if new_amount < 10 ** -decimals:
            self.db.delete("shopping_list", row["id"])
        else:
            self.db.update("shopping_list", row["id"], {"amount": new_amount})

    def copy_shopping_list(self, list_id: int) -> int:
        self._require_shopping_list(list_id)
        source = self.db.get("shopping_lists", list_id)
        with self.db.transaction():
            new_id = self.db.insert(
                "shopping_lists", {"name": f"Copy of {source['name']}", "description": source.get("description")}
            )
            self.db.execute(
                "INSERT INTO shopping_list (shopping_list_id, product_id, note, amount, done, qu_id) "
                "SELECT ?, product_id, note, amount, done, qu_id FROM shopping_list WHERE shopping_list_id = ?",
                (new_id, list_id),
            )
        return new_id

    def clear_shopping_list(self, list_id=1, done_only=False):
        self._require_shopping_list(list_id)
        if done_only:
            self.db.execute("DELETE FROM shopping_list WHERE shopping_list_id = ? AND IFNULL(done, 0) = 1", (list_id,))
        else:
            self.db.execute("DELETE FROM shopping_list WHERE shopping_list_id = ?", (list_id,))

    def get_shopping_list_printable(self, list_id=1) -> list[str]:
        self._require_shopping_list(list_id)
        quantities, names = [], []
        for row in self.db.fetchall("SELECT * FROM uihelper_shopping_list WHERE shopping_list_id = ?", (list_id,)):
            if row.get("product_id"):
                product = self.db.get("products", row["product_id"])
                factor = self._conversion_factor(product["id"], product["qu_id_stock"], row["qu_id"]) or 1.0
                amount = round(row["amount"] * factor)
                note = f" ({row['note']})" if self.cfg.tprinter_print_notes and row.get("note") else ""
                if self.cfg.tprinter_print_quantity_name:
                    qu = row["qu_name_plural"] if amount > 1 else row["qu_name"]
                    quantities.append(f"{amount} {qu}")
                else:
                    quantities.append(str(amount))
                names.append(f"{row['product_name']}{note}")
            else:
                quantities.append(str(round(row["amount"])))
                names.append(row.get("note") or "")
        width = max([1] + [len(q) for q in quantities])
        return [f"{q.ljust(width)}  {n}" for q, n in zip(quantities, names)]
