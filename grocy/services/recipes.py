from __future__ import annotations

from ..util import GrocyError, today, uniqid
from . import BaseService
from .stock import TRANSACTION_TYPE_CONSUME, TRANSACTION_TYPE_SELF_PRODUCTION, StockService

RECIPE_TYPE_MEALPLAN_DAY = "mealplan-day"
RECIPE_TYPE_MEALPLAN_WEEK = "mealplan-week"
RECIPE_TYPE_MEALPLAN_SHADOW = "mealplan-shadow"
RECIPE_TYPE_NORMAL = "normal"


class RecipesService(BaseService):
    def _require_recipe(self, recipe_id):
        recipe = self.db.get("recipes", recipe_id)
        if recipe is None:
            raise GrocyError("Recipe does not exist")
        return recipe

    def get_recipes_pos_resolved(self, recipe_id=None) -> list[dict]:
        if recipe_id is None:
            return self.db.fetchall("SELECT * FROM recipes_pos_resolved")
        return self.db.fetchall("SELECT * FROM recipes_pos_resolved WHERE recipe_id = ?", (recipe_id,))

    def get_recipes_resolved(self, recipe_id=None) -> list[dict]:
        if recipe_id is None:
            return self.db.fetchall("SELECT * FROM recipes_resolved")
        return self.db.fetchall("SELECT * FROM recipes_resolved WHERE recipe_id = ?", (recipe_id,))

    def add_not_fulfilled_products_to_shopping_list(self, recipe_id, excluded_product_ids=None):
        recipe = self._require_recipe(recipe_id)
        excluded = set(excluded_product_ids or [])
        with self.db.transaction():
            for pos in self.get_recipes_pos_resolved(recipe_id):
                if pos["product_id"] in excluded:
                    continue
                product = self.db.get("products", pos["product_id"])
                qu_id = product["qu_id_purchase"]
                if recipe.get("not_check_shoppinglist") == 1:
                    to_order = round(pos["missing_amount"], 2)
                else:
                    to_order = round(pos["missing_amount"] - pos["amount_on_shopping_list"], 2)
                if pos.get("only_check_single_unit_in_stock") == 1:
                    factor = StockService(self.db, self.cfg)._conversion_factor(
                        pos["product_id"], pos["qu_id"], product["qu_id_stock"]
                    )
                    if factor is not None:
                        to_order *= factor
                    else:
                        qu_id = pos["qu_id"]
                        to_order = pos["missing_amount"]
                if to_order > 0:
                    existing = self.db.fetchone("SELECT * FROM shopping_list WHERE product_id = ?", (pos["product_id"],))
                    if existing:
                        self.db.update("shopping_list", existing["id"], {"amount": existing["amount"] + to_order})
                    else:
                        self.db.insert(
                            "shopping_list", {"product_id": pos["product_id"], "amount": to_order, "qu_id": qu_id}
                        )

    def consume_recipe(self, recipe_id):
        recipe = self._require_recipe(recipe_id)
        stock = StockService(self.db, self.cfg)
        transaction_id = uniqid()
        with self.db.transaction():
            for pos in self.db.fetchall("SELECT * FROM recipes_pos_resolved WHERE recipe_id = ?", (recipe_id,)):
                if pos["only_check_single_unit_in_stock"] == 0 and pos["stock_amount"] > 0:
                    amount = pos["recipe_amount"]
                    if pos["stock_amount"] < pos["recipe_amount"]:
                        amount = pos["stock_amount"]
                    if amount > 0:
                        stock.consume_product(
                            pos["product_id"], amount, False, TRANSACTION_TYPE_CONSUME, "default",
                            recipe_id, None, transaction_id, True, True,
                        )

        product_id = recipe.get("product_id")
        amount = recipe.get("desired_servings")
        if recipe["type"] == RECIPE_TYPE_MEALPLAN_SHADOW:
            meal_plan = self.db.get("meal_plan", recipe["name"].split("#")[1])
            original = self.db.get("recipes", meal_plan["recipe_id"])
            product_id = original.get("product_id")
            amount = meal_plan["recipe_servings"]
        if product_id:
            product = self.db.get("products", product_id)
            resolved = self.db.fetchone("SELECT costs_per_serving FROM recipes_resolved WHERE recipe_id = ?", (recipe_id,))
            stock.add_product(
                product_id, amount, None, TRANSACTION_TYPE_SELF_PRODUCTION, today(),
                resolved["costs_per_serving"] if resolved else None, None, None, None,
                product.get("default_stock_label_type") or 0, True, recipe["name"],
            )

    def copy_recipe(self, recipe_id) -> int:
        recipe = self._require_recipe(recipe_id)
        with self.db.transaction():
            new_id = self.db.execute(
                "INSERT INTO recipes (name, description, picture_file_name, base_servings, desired_servings, "
                "not_check_shoppinglist, type, product_id) SELECT ?, description, picture_file_name, base_servings, "
                "desired_servings, not_check_shoppinglist, type, product_id FROM recipes WHERE id = ?",
                (f"Copy of {recipe['name']}", recipe_id),
            ).lastrowid
            cols = (
                "product_id, amount, note, qu_id, only_check_single_unit_in_stock, ingredient_group, "
                "not_check_stock_fulfillment, variable_amount, price_factor"
            )
            self.db.execute(
                f"INSERT INTO recipes_pos (recipe_id, {cols}) SELECT ?, {cols} FROM recipes_pos WHERE recipe_id = ?",
                (new_id, recipe_id),
            )
            self.db.execute(
                "INSERT INTO recipes_nestings (recipe_id, includes_recipe_id, servings) "
                "SELECT ?, includes_recipe_id, servings FROM recipes_nestings WHERE recipe_id = ?",
                (new_id, recipe_id),
            )
            self.db.execute(
                "INSERT INTO userfield_values (field_id, object_id, value) SELECT id, ?, value "
                "FROM userfield_values_resolved WHERE entity = 'recipes' AND object_id = ?",
                (new_id, recipe_id),
            )
        return new_id
