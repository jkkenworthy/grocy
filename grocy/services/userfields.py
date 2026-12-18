from __future__ import annotations

from .. import entities
from ..util import GrocyError
from . import BaseService

FIELD_TYPES = [
    "text-single-line", "text-multi-line", "number-integral", "number-decimal", "number-currency", "date",
    "datetime", "checkbox", "preset-list", "preset-checklist", "link", "link-with-title", "file", "image",
]


class UserfieldsService(BaseService):
    def get_entities(self) -> list[str]:
        user_entities = [
            "userentity-" + r["name"] for r in self.db.fetchall("SELECT name FROM userentities ORDER BY name COLLATE NOCASE")
        ]
        return sorted(set(entities.exposed()) | set(user_entities) | {"users"})

    def _require_entity(self, entity):
        if entity not in self.get_entities():
            raise GrocyError("Entity does not exist or is not exposed")

    def get_fields(self, entity) -> list[dict]:
        self._require_entity(entity)
        return self.db.fetchall(
            "SELECT * FROM userfields WHERE entity = ? ORDER BY sort_number, name COLLATE NOCASE", (entity,)
        )

    def get_all_values_by_object(self, entity) -> dict:
        self._require_entity(entity)
        data: dict = {}
        for row in self.db.fetchall("SELECT * FROM userfield_values_resolved WHERE entity = ?", (entity,)):
            data.setdefault(str(row["object_id"]), {})[row["name"]] = row["value"]
        return data

    def get_values(self, entity, object_id) -> dict:
        fields = self.get_fields(entity)
        values = {
            r["name"]: r["value"]
            for r in self.db.fetchall(
                "SELECT name, value FROM userfield_values_resolved WHERE entity = ? AND object_id = ?", (entity, str(object_id))
            )
        }
        return {f["name"]: values.get(f["name"]) for f in fields}

    def set_values(self, entity, object_id, userfields: dict):
        self._require_entity(entity)
        with self.db.transaction():
            for key, value in userfields.items():
                field = self.db.fetchone("SELECT id FROM userfields WHERE entity = ? AND name = ?", (entity, key))
                if field is None:
                    raise GrocyError(f"Field {key} is not a valid userfield of the given entity")
                existing = self.db.fetchone(
                    "SELECT id FROM userfield_values WHERE field_id = ? AND object_id = ?", (field["id"], object_id)
                )
                if existing:
                    self.db.update("userfield_values", existing["id"], {"value": value})
                else:
                    self.db.insert("userfield_values", {"field_id": field["id"], "object_id": object_id, "value": value})
