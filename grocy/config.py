"""Application configuration.

Settings are read from environment variables prefixed with ``GROCY_`` and,
optionally, from ``<data path>/config.json``. Environment variables win.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent.parent


def _default_user_settings() -> dict:
    return {
        "night_mode": "follow-system",
        "auto_night_mode_enabled": False,
        "auto_night_mode_time_range_from": "20:00",
        "auto_night_mode_time_range_to": "07:00",
        "auto_night_mode_time_range_goes_over_midnight": True,
        "night_mode_enabled_internal": False,
        "auto_reload_on_db_change": False,
        "show_clock_in_header": False,
        "keep_screen_on": False,
        "keep_screen_on_when_fullscreen_card": False,
        "product_presets_location_id": -1,
        "product_presets_product_group_id": -1,
        "product_presets_qu_id": -1,
        "product_presets_default_due_days": 0,
        "product_presets_treat_opened_as_out_of_stock": True,
        "product_presets_default_stock_label_type": 0,
        "product_presets_default_due_type": 1,
        "stock_decimal_places_amounts": 4,
        "stock_decimal_places_prices_input": 2,
        "stock_decimal_places_prices_display": 2,
        "stock_auto_decimal_separator_prices": False,
        "stock_due_soon_days": 5,
        "stock_default_purchase_amount": 0,
        "stock_default_consume_amount": 1,
        "stock_default_consume_amount_use_quick_consume_amount": False,
        "scan_mode_consume_enabled": False,
        "scan_mode_purchase_enabled": False,
        "show_icon_on_stock_overview_page_when_product_is_on_shopping_list": True,
        "show_purchased_date_on_purchase": False,
        "show_warning_on_purchase_when_due_date_is_earlier_than_next": True,
        "shopping_list_to_stock_workflow_auto_submit_when_prefilled": False,
        "shopping_list_show_calendar": False,
        "shopping_list_round_up": False,
        "shopping_list_auto_add_below_min_stock_amount": False,
        "shopping_list_auto_add_below_min_stock_amount_list_id": 1,
        "shopping_list_print_show_header": True,
        "shopping_list_print_group_by_product_group": True,
        "shopping_list_print_layout_type": "table",
        "recipe_ingredients_group_by_product_group": False,
        "chores_due_soon_days": 5,
        "chores_overview_swap_tracking_buttons": False,
        "batteries_due_soon_days": 5,
        "tasks_due_soon_days": 5,
        "show_clock_in_header": False,
        "quagga2_numofworkers": 4,
        "datatables_state_": "",
        "locale": "",
    }


@dataclass
class Config:
    mode: str = "production"  # production | dev | demo
    data_path: str = str(ROOT_DIR / "data")
    default_locale: str = "en"
    currency: str = "USD"
    energy_unit: str = "kcal"
    base_path: str = ""
    # Name of a request header holding the URL prefix the app is served under,
    # e.g. "X-Ingress-Path" behind Home Assistant ingress. Only set this when a
    # reverse proxy always sets (or strips) that header.
    base_path_header: str = ""
    # Name of a request header holding the username of an already authenticated
    # user (reverse proxy authentication). Unknown users are created on first use.
    # Only set this when a reverse proxy always sets (or strips) that header.
    reverse_proxy_auth_header: str = ""
    entry_page: str = "stock"
    disable_auth: bool = False
    api_key_header_name: str = "GROCY-API-KEY"
    default_permissions: list = field(default_factory=lambda: ["ADMIN"])
    calendar_first_day_of_week: str = ""
    label_printer_webhook: str = ""
    label_printer_run_server: bool = True
    label_printer_params: dict = field(default_factory=lambda: {"font_family": "Source Sans Pro (Regular)"})
    label_printer_hook_json: bool = True
    tprinter_print_quantity_name: bool = True
    tprinter_print_notes: bool = True

    feature_flag_stock: bool = True
    feature_flag_shoppinglist: bool = True
    feature_flag_recipes: bool = True
    feature_flag_chores: bool = True
    feature_flag_tasks: bool = True
    feature_flag_batteries: bool = True
    feature_flag_equipment: bool = True
    feature_flag_calendar: bool = True
    feature_flag_label_printer: bool = False
    feature_flag_stock_price_tracking: bool = True
    feature_flag_stock_location_tracking: bool = True
    feature_flag_stock_best_before_date_tracking: bool = True
    feature_flag_stock_product_opened_tracking: bool = True
    feature_flag_stock_product_freezing: bool = True
    feature_flag_shoppinglist_multiple_lists: bool = True
    feature_flag_recipes_mealplan: bool = True
    feature_flag_chores_assignments: bool = True

    default_user_settings: dict = field(default_factory=_default_user_settings)

    @property
    def db_path(self) -> Path:
        return Path(self.data_path) / "grocy.db"

    @property
    def files_path(self) -> Path:
        return Path(self.data_path) / "storage"

    def public_dict(self) -> dict:
        """Settings exposed via /api/system/config (upper case, like the PHP version)."""
        out = {}
        for f in fields(self):
            if f.name in ("default_user_settings",):
                continue
            key = f.name.upper()
            if f.name.startswith("feature_flag_"):
                key = "FEATURE_FLAG_" + f.name[len("feature_flag_"):].upper()
            out[key] = getattr(self, f.name)
        return out


def _coerce(name: str, value: str, current):
    if isinstance(current, bool):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        return int(value)
    if isinstance(current, (list, dict)):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            log.warning("Ignoring GROCY_%s: not valid JSON", name.upper())
            return current
        if not isinstance(parsed, type(current)):
            log.warning("Ignoring GROCY_%s: expected a JSON %s", name.upper(), type(current).__name__)
            return current
        return parsed
    return value


def load_config(**overrides) -> Config:
    cfg = Config()
    data_path = overrides.get("data_path") or os.environ.get("GROCY_DATA_PATH")
    if data_path:
        cfg.data_path = data_path

    config_file = Path(cfg.data_path) / "config.json"
    if config_file.exists():
        for key, value in json.loads(config_file.read_text()).items():
            key = key.lower()
            if key == "default_user_settings":
                cfg.default_user_settings.update(value)
            elif hasattr(cfg, key):
                setattr(cfg, key, value)

    for f in fields(cfg):
        env = os.environ.get("GROCY_" + f.name.upper())
        if env is not None and f.name != "data_path":
            setattr(cfg, f.name, _coerce(f.name, env, getattr(cfg, f.name)))

    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg
