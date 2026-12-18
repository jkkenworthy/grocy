from __future__ import annotations

from ..util import GrocyError, find
from . import BaseService
from .users import UsersService


class TasksService(BaseService):
    def get_current(self) -> list[dict]:
        users = UsersService(self.db, self.cfg).get_users_as_dto()
        categories = self.db.fetchall("SELECT * FROM task_categories WHERE active = 1")
        tasks = self.db.fetchall("SELECT * FROM tasks_current")
        for task in tasks:
            task["assigned_to_user"] = find(users, "id", task["assigned_to_user_id"]) if task.get("assigned_to_user_id") else None
            task["category"] = find(categories, "id", task["category_id"]) if task.get("category_id") else None
        return tasks

    def _require_task(self, task_id):
        if self.db.get("tasks", task_id) is None:
            raise GrocyError("Task does not exist")

    def mark_task_as_completed(self, task_id, done_time):
        self._require_task(task_id)
        self.db.update("tasks", task_id, {"done": 1, "done_timestamp": done_time})

    def undo_task(self, task_id):
        self._require_task(task_id)
        self.db.update("tasks", task_id, {"done": 0, "done_timestamp": None})
