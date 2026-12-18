from __future__ import annotations

from ..security import hash_password
from ..util import GrocyError, now
from . import BaseService


def resolve_user_setting(db, cfg, user_id, key):
    if user_id is not None:
        row = db.fetchone("SELECT value FROM user_settings WHERE user_id = ? AND key = ?", (user_id, key))
        if row is not None:
            return row["value"]
    return cfg.default_user_settings.get(key)


class UsersService(BaseService):
    def create_user(self, username, first_name, last_name, password, picture_file_name=None) -> int:
        if not username:
            raise GrocyError("A username is required")
        with self.db.transaction():
            user_id = self.db.insert(
                "users",
                {
                    "username": username,
                    "first_name": first_name,
                    "last_name": last_name,
                    "password": hash_password(password),
                    "picture_file_name": picture_file_name,
                },
            )
            perms = self.cfg.default_permissions or []
            if perms:
                rows = self.db.fetchall(
                    "SELECT id FROM permission_hierarchy WHERE name IN ({})".format(",".join("?" for _ in perms)),
                    perms,
                )
                for perm in rows:
                    self.db.insert("user_permissions", {"user_id": user_id, "permission_id": perm["id"]})
        return user_id

    def edit_user(self, user_id, username, first_name, last_name, password=None, picture_file_name=None):
        if self.db.get("users", user_id) is None:
            raise GrocyError("User does not exist")
        values = {
            "username": username,
            "first_name": first_name,
            "last_name": last_name,
            "picture_file_name": picture_file_name,
        }
        if password:
            values["password"] = hash_password(password)
        self.db.update("users", user_id, values)

    def delete_user(self, user_id):
        self.db.delete("users", user_id)

    def get_users_as_dto(self) -> list[dict]:
        return self.db.fetchall("SELECT * FROM users_dto")

    def get_user_setting(self, user_id, key):
        return resolve_user_setting(self.db, self.cfg, user_id, key)

    def get_user_settings(self, user_id) -> dict:
        settings = dict(self.cfg.default_user_settings)
        for row in self.db.fetchall("SELECT key, value FROM user_settings WHERE user_id = ?", (user_id,)):
            settings[row["key"]] = row["value"]
        return settings

    def set_user_setting(self, user_id, key, value):
        row = self.db.fetchone("SELECT id FROM user_settings WHERE user_id = ? AND key = ?", (user_id, key))
        if row:
            self.db.update("user_settings", row["id"], {"value": value, "row_updated_timestamp": now()})
        else:
            self.db.insert("user_settings", {"user_id": user_id, "key": key, "value": value})

    def delete_user_setting(self, user_id, key):
        self.db.execute("DELETE FROM user_settings WHERE user_id = ? AND key = ?", (user_id, key))

    # --- permissions --------------------------------------------------------

    def has_permission(self, user_id, permission: str) -> bool:
        return (
            self.db.fetchone(
                "SELECT 1 FROM user_permissions_resolved WHERE user_id = ? AND permission_name = ?",
                (user_id, permission),
            )
            is not None
        )

    def list_permissions(self, user_id) -> list[dict]:
        return self.db.fetchall("SELECT * FROM user_permissions WHERE user_id = ?", (user_id,))

    def add_permission(self, user_id, permission_id):
        self.db.insert("user_permissions", {"user_id": user_id, "permission_id": permission_id})

    def set_permissions(self, user_id, permission_ids):
        with self.db.transaction():
            self.db.execute("DELETE FROM user_permissions WHERE user_id = ?", (user_id,))
            for pid in permission_ids:
                self.db.insert("user_permissions", {"user_id": user_id, "permission_id": pid})
