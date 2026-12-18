"""Grocycodes: grcy:<type>:<id>[:<extra>...]"""

from __future__ import annotations

from .util import GrocyError

MAGIC = "grcy"
PRODUCT = "p"
BATTERY = "b"
CHORE = "c"
RECIPE = "r"
TYPES = (PRODUCT, BATTERY, CHORE, RECIPE)


class Grocycode:
    def __init__(self, type_: str, id_: int, extra: list[str] | None = None):
        if type_ not in TYPES:
            raise GrocyError("Unknown Grocycode type")
        self.type = type_
        self.id = int(id_)
        self.extra = list(extra or [])

    @classmethod
    def parse(cls, code: str) -> "Grocycode":
        if not validate(code):
            raise GrocyError("This is not a valid Grocycode")
        parts = code.split(":")
        return cls(parts[1], int(parts[2]), parts[3:])

    def __str__(self) -> str:
        return ":".join([MAGIC, self.type, str(self.id), *self.extra])


def validate(code: str) -> bool:
    parts = (code or "").split(":")
    return len(parts) >= 3 and parts[0] == MAGIC and parts[1] in TYPES and parts[2].isdigit()
