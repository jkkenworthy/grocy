"""Database migrations.

The schema is defined by the numbered SQL files in ``/migrations``. A handful of
migrations need application logic; those are implemented as Python functions
below and keyed by their migration number.
"""

from __future__ import annotations

from pathlib import Path

from .config import ROOT_DIR, Config
from .db import Database
from .security import hash_password
from .util import uniqid

MIGRATIONS_DIR = ROOT_DIR / "migrations"
DOALWAYS_MIGRATION_ID = 8888


def _m0027_default_user(db: Database, cfg: Config):
    db.insert("users", {"username": "admin", "password": hash_password("admin")})


def _m0031_default_master_data(db: Database, cfg: Config):
    if db.scalar("SELECT COUNT(*) FROM quantity_units") == 0:
        db.insert("quantity_units", {"name": "Piece", "name_plural": "Pieces"})
        db.insert("quantity_units", {"name": "Pack", "name_plural": "Packs"})
    if db.scalar("SELECT COUNT(*) FROM locations") == 0:
        db.insert("locations", {"name": "Fridge"})


def _m0063_default_shopping_list_name(db: Database, cfg: Config):
    db.execute("UPDATE shopping_lists SET name = ? WHERE id = 1", ("Shopping list",))


def _m0144_compact_stock(db: Database, cfg: Config):
    from .services.stock import StockService

    StockService(db, cfg).compact_stock_entries()


def _m0162_noop(db: Database, cfg: Config):
    pass  # Only relevant for a legacy PHP config setting


def _m0240_noop(db: Database, cfg: Config):
    pass  # Removed a PHP demo plugin file


def _m0242_split_opened_stock_ids(db: Database, cfg: Config):
    rows = db.fetchall(
        """SELECT s1.id FROM stock s1
        WHERE IFNULL(s1.open, 0) = 1
        AND EXISTS (SELECT 1 FROM stock s2 WHERE s2.stock_id = s1.stock_id AND IFNULL(s2.open, 0) = 0)"""
    )
    for row in rows:
        db.execute("UPDATE stock SET stock_id = ? WHERE id = ?", (uniqid(), row["id"]))


def _m8888_default_location(db: Database, cfg: Config):
    if not cfg.feature_flag_stock_location_tracking:
        if db.scalar("SELECT COUNT(*) FROM locations WHERE id = 1") == 0:
            db.insert("locations", {"id": 1, "name": "Default"})


PYTHON_MIGRATIONS = {
    27: _m0027_default_user,
    31: _m0031_default_master_data,
    63: _m0063_default_shopping_list_name,
    144: _m0144_compact_stock,
    162: _m0162_noop,
    240: _m0240_noop,
    242: _m0242_split_opened_stock_ids,
    DOALWAYS_MIGRATION_ID: _m8888_default_location,
}


def _all_migrations() -> list[tuple[int, object]]:
    items: dict[int, object] = {}
    for path in MIGRATIONS_DIR.glob("*.sql"):
        items[int(path.stem)] = path
    for number, func in PYTHON_MIGRATIONS.items():
        if number in items:
            raise RuntimeError(f"Migration {number} is defined twice")
        items[number] = func
    return sorted(items.items())


def migrate(db: Database, cfg: Config) -> int:
    db.execute(
        "CREATE TABLE IF NOT EXISTS migrations (migration INTEGER NOT NULL PRIMARY KEY UNIQUE, "
        "execution_time_timestamp DATETIME DEFAULT (datetime('now', 'localtime')))"
    )
    done = {r["migration"] for r in db.fetchall("SELECT migration FROM migrations")}
    count = 0
    for number, migration in _all_migrations():
        always = number == DOALWAYS_MIGRATION_ID
        if number in done and not always:
            continue
        if isinstance(migration, Path):
            sql = migration.read_text(encoding="utf-8")
            # executescript() runs outside of our transaction helper, so wrap it explicitly
            script = "BEGIN;\n" + sql + "\n;"
            if not always:
                script += f"\nINSERT INTO migrations (migration) VALUES ({number});"
            script += "\nCOMMIT;"
            try:
                db.executescript(script)
            except Exception:
                if db.conn.in_transaction:
                    db.execute("ROLLBACK")
                raise
        else:
            with db.transaction():
                migration(db, cfg)
                if not always:
                    db.execute("INSERT INTO migrations (migration) VALUES (?)", (number,))
        if not always:
            count += 1
    if count:
        db.execute("VACUUM")
    return count


