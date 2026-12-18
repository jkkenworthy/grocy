from __future__ import annotations

from ..util import GrocyError, now
from . import BaseService


class BatteriesService(BaseService):
    def _require_battery(self, battery_id):
        battery = self.db.get("batteries", battery_id)
        if battery is None:
            raise GrocyError("Battery does not exist")
        return battery

    def get_battery_details(self, battery_id: int) -> dict:
        battery = self._require_battery(battery_id)
        stats = self.db.fetchone(
            "SELECT COUNT(*) AS cnt, MAX(tracked_time) AS last FROM battery_charge_cycles WHERE battery_id = ? AND undone = 0",
            (battery_id,),
        )
        return {
            "battery": battery,
            "last_charged": stats["last"],
            "charge_cycles_count": stats["cnt"],
            "next_estimated_charge_time": self.db.scalar(
                "SELECT MIN(next_estimated_charge_time) FROM batteries_current WHERE battery_id = ?", (battery_id,)
            ),
        }

    def get_current(self) -> list[dict]:
        batteries = {b["id"]: b for b in self.db.fetchall("SELECT * FROM batteries WHERE active = 1")}
        rows = self.db.fetchall("SELECT * FROM batteries_current")
        for row in rows:
            row["battery"] = batteries.get(row["battery_id"])
        return rows

    def track_charge_cycle(self, battery_id: int, tracked_time: str) -> int:
        self._require_battery(battery_id)
        return self.db.insert("battery_charge_cycles", {"battery_id": battery_id, "tracked_time": tracked_time})

    def undo_charge_cycle(self, charge_cycle_id):
        row = self.db.fetchone("SELECT id FROM battery_charge_cycles WHERE id = ? AND undone = 0", (charge_cycle_id,))
        if row is None:
            raise GrocyError("Charge cycle does not exist or was already undone")
        self.db.update("battery_charge_cycles", row["id"], {"undone": 1, "undone_timestamp": now()})
