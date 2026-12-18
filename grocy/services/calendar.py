"""Calendar events (stock due dates, chores, batteries, tasks, meal plan) and iCal export."""

from __future__ import annotations

from datetime import datetime, timezone

from . import BaseService
from .batteries import BatteriesService
from .chores import ChoresService
from .stock import StockService
from .tasks import TasksService


class CalendarService(BaseService):
    def get_events(self) -> list[dict]:
        cfg = self.cfg
        events: list[dict] = []
        if cfg.feature_flag_stock:
            for row in StockService(self.db, cfg).get_current_stock():
                if row.get("best_before_date") and row["best_before_date"] != "2999-12-31":
                    events.append(
                        {
                            "title": f"Product due: {row['product']['name']}",
                            "start": row["best_before_date"],
                            "date_format": "date",
                            "type": "product",
                        }
                    )
        if cfg.feature_flag_tasks:
            for task in TasksService(self.db, cfg).get_current():
                if task.get("due_date"):
                    events.append({"title": f"Task due: {task['name']}", "start": task["due_date"], "date_format": "date", "type": "task"})
        if cfg.feature_flag_chores:
            for chore in ChoresService(self.db, cfg).get_current():
                if chore.get("next_estimated_execution_time") and not str(chore["next_estimated_execution_time"]).startswith("2999"):
                    events.append(
                        {
                            "title": f"Chore due: {chore.get('chore_name') or chore['chore_id']}",
                            "start": chore["next_estimated_execution_time"],
                            "date_format": "datetime",
                            "type": "chore",
                        }
                    )
        if cfg.feature_flag_batteries:
            for bat in BatteriesService(self.db, cfg).get_current():
                if bat.get("next_estimated_charge_time") and not str(bat["next_estimated_charge_time"]).startswith("2999"):
                    name = bat["battery"]["name"] if bat.get("battery") else bat["battery_id"]
                    events.append(
                        {
                            "title": f"Battery charge cycle due: {name}",
                            "start": bat["next_estimated_charge_time"],
                            "date_format": "datetime",
                            "type": "battery",
                        }
                    )
        if cfg.feature_flag_recipes_mealplan:
            for row in self.db.fetchall(
                "SELECT mp.day, mp.type, mp.note, r.name AS recipe_name, p.name AS product_name FROM meal_plan mp "
                "LEFT JOIN recipes r ON r.id = mp.recipe_id LEFT JOIN products p ON p.id = mp.product_id"
            ):
                title = row["recipe_name"] or row["product_name"] or row["note"] or "Meal plan"
                events.append({"title": f"Meal plan: {title}", "start": row["day"], "date_format": "date", "type": "mealplan"})
        return events

    def get_ical(self) -> str:
        def esc(value: str) -> str:
            return str(value).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//grocy//Grocy//EN"]
        for i, ev in enumerate(self.get_events()):
            start = str(ev["start"])
            lines += ["BEGIN:VEVENT", f"UID:grocy-{ev['type']}-{i}-{start.replace(' ', 'T')}", f"DTSTAMP:{stamp}"]
            if ev["date_format"] == "date" or len(start) <= 10:
                lines.append(f"DTSTART;VALUE=DATE:{start[:10].replace('-', '')}")
            else:
                lines.append("DTSTART:" + start.replace("-", "").replace(":", "").replace(" ", "T")[:15])
            lines += [f"SUMMARY:{esc(ev['title'])}", "END:VEVENT"]
        lines.append("END:VCALENDAR")
        return "\r\n".join(lines) + "\r\n"
