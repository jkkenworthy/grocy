from __future__ import annotations

import random

from ..util import GrocyError, find, now, uniqid
from . import BaseService
from .stock import TRANSACTION_TYPE_CONSUME, StockService
from .users import UsersService

ASSIGNMENT_IN_ALPHABETICAL_ORDER = "in-alphabetical-order"
ASSIGNMENT_NO_ASSIGNMENT = "no-assignment"
ASSIGNMENT_RANDOM = "random"
ASSIGNMENT_WHO_LEAST_DID_FIRST = "who-least-did-first"

PERIOD_TYPES = ("manually", "hourly", "daily", "weekly", "monthly", "yearly", "adaptive")


class ChoresService(BaseService):
    def _require_chore(self, chore_id):
        chore = self.db.get("chores", chore_id)
        if chore is None:
            raise GrocyError("Chore does not exist")
        return chore

    def calculate_next_execution_assignment(self, chore_id):
        chore = self._require_chore(chore_id)
        next_user_id = None
        if chore.get("rescheduled_next_execution_assigned_to_user_id"):
            next_user_id = chore["rescheduled_next_execution_assigned_to_user_id"]
        else:
            last = self.db.fetchone(
                "SELECT done_by_user_id FROM chores_log WHERE chore_id = ? AND undone = 0 "
                "ORDER BY tracked_time DESC, row_created_timestamp DESC LIMIT 1",
                (chore_id,),
            )
            last_done_by = last["done_by_user_id"] if last else None
            assigned_ids = [int(x) for x in str(chore.get("assignment_config") or "").split(",") if x.strip().isdigit()]
            users = [u for u in UsersService(self.db, self.cfg).get_users_as_dto() if u["id"] in assigned_ids]
            atype = chore.get("assignment_type")
            if atype == ASSIGNMENT_RANDOM and users:
                next_user_id = random.choice(users)["id"]
            elif atype == ASSIGNMENT_IN_ALPHABETICAL_ORDER and users:
                users.sort(key=lambda u: u.get("display_name") or "")
                ids = [u["id"] for u in users]
                if last_done_by in ids and ids.index(last_done_by) + 1 < len(ids):
                    next_user_id = ids[ids.index(last_done_by) + 1]
                else:
                    next_user_id = ids[0]
            elif atype == ASSIGNMENT_WHO_LEAST_DID_FIRST:
                row = self.db.fetchone(
                    "SELECT user_id FROM chores_execution_users_statistics WHERE chore_id = ? ORDER BY execution_count LIMIT 1",
                    (chore_id,),
                )
                if row:
                    next_user_id = row["user_id"]
        self.db.update("chores", chore_id, {"next_execution_assigned_to_user_id": next_user_id})

    def get_chore_details(self, chore_id: int) -> dict:
        chore = self._require_chore(chore_id)
        users = UsersService(self.db, self.cfg).get_users_as_dto()
        stats = self.db.fetchone(
            "SELECT COUNT(*) AS cnt, MAX(tracked_time) AS last FROM chores_log WHERE chore_id = ? AND undone = 0 AND skipped = 0",
            (chore_id,),
        )
        last_row = None
        if stats["last"]:
            last_row = self.db.fetchone(
                "SELECT * FROM chores_log WHERE chore_id = ? AND tracked_time = ? AND undone = 0", (chore_id, stats["last"])
            )
        return {
            "chore": chore,
            "last_tracked": stats["last"],
            "tracked_count": stats["cnt"],
            "last_done_by": find(users, "id", last_row["done_by_user_id"]) if last_row else None,
            "next_estimated_execution_time": self.db.scalar(
                "SELECT MIN(next_estimated_execution_time) FROM chores_current WHERE chore_id = ?", (chore_id,)
            ),
            "next_execution_assigned_user": find(users, "id", chore.get("next_execution_assigned_to_user_id"))
            if chore.get("next_execution_assigned_to_user_id")
            else None,
            "average_execution_frequency_hours": self.db.scalar(
                "SELECT MIN(average_frequency_hours) FROM chores_execution_average_frequency WHERE chore_id = ?", (chore_id,)
            ),
        }

    def get_current(self) -> list[dict]:
        users = UsersService(self.db, self.cfg).get_users_as_dto()
        chores = self.db.fetchall("SELECT * FROM chores_current")
        for chore in chores:
            uid = chore.get("next_execution_assigned_to_user_id")
            chore["next_execution_assigned_user"] = find(users, "id", uid) if uid else None
        return chores

    def track_chore(self, chore_id: int, tracked_time: str, done_by=None, skipped=False) -> int:
        chore = self._require_chore(chore_id)
        done_by = done_by if done_by is not None else self.user_id
        if self.db.get("users", done_by) is None:
            raise GrocyError("User does not exist")
        if chore.get("track_date_only") == 1:
            tracked_time = tracked_time[:10] + " 00:00:00"
        if skipped and chore["period_type"] == "manually":
            raise GrocyError("Chores without a schedule can't be skipped")

        with self.db.transaction():
            if chore.get("consume_product_on_execution") == 1 and not skipped and chore.get("product_id"):
                in_stock = self.db.scalar(
                    "SELECT IFNULL(SUM(amount), 0) FROM stock WHERE product_id = ?", (chore["product_id"],)
                )
                if in_stock < chore["product_amount"]:
                    raise GrocyError("Chore has a product to consume on execution of which not enough is in stock")
                StockService(self.db, self.cfg).consume_product(
                    chore["product_id"], chore["product_amount"], False, TRANSACTION_TYPE_CONSUME, "default",
                    None, None, uniqid(), True,
                )
            scheduled = self.db.scalar(
                "SELECT next_estimated_execution_time FROM chores_current WHERE chore_id = ?", (chore_id,)
            )
            log_id = self.db.insert(
                "chores_log",
                {
                    "chore_id": chore_id,
                    "tracked_time": tracked_time,
                    "done_by_user_id": done_by,
                    "skipped": int(bool(skipped)),
                    "scheduled_execution_time": scheduled,
                },
            )
            if chore.get("rescheduled_date") or chore.get("rescheduled_next_execution_assigned_to_user_id"):
                self.db.update(
                    "chores", chore_id, {"rescheduled_date": None, "rescheduled_next_execution_assigned_to_user_id": None}
                )
            self.calculate_next_execution_assignment(chore_id)
        return log_id

    def undo_chore_execution(self, execution_id):
        log = self.db.fetchone("SELECT * FROM chores_log WHERE id = ? AND undone = 0", (execution_id,))
        if log is None:
            raise GrocyError("Execution does not exist or was already undone")
        with self.db.transaction():
            self.db.update("chores_log", log["id"], {"undone": 1, "undone_timestamp": now()})
            self.calculate_next_execution_assignment(log["chore_id"])

    def merge_chores(self, keep_id: int, remove_id: int):
        self._require_chore(keep_id)
        self._require_chore(remove_id)
        if keep_id == remove_id:
            raise GrocyError("choreIdToKeep cannot equal choreIdToRemove")
        with self.db.transaction():
            self.db.execute("UPDATE chores_log SET chore_id = ? WHERE chore_id = ?", (keep_id, remove_id))
            self.db.delete("chores", remove_id)
