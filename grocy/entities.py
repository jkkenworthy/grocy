"""Which database objects the generic /api/objects endpoints expose (from the OpenAPI spec)."""

from __future__ import annotations

import json
from functools import lru_cache

from .config import ROOT_DIR

OPENAPI_PATH = ROOT_DIR / "grocy.openapi.json"


@lru_cache(maxsize=1)
def openapi_spec() -> dict:
    return json.loads(OPENAPI_PATH.read_text(encoding="utf-8"))


def _enum(name: str) -> set[str]:
    return set(openapi_spec()["components"]["schemas"][name]["enum"])


def exposed() -> set[str]:
    return _enum("ExposedEntity")


def no_listing() -> set[str]:
    return _enum("ExposedEntityNoListing")


def no_edit() -> set[str]:
    return _enum("ExposedEntityNoEdit")


def no_delete() -> set[str]:
    return _enum("ExposedEntityNoDelete")


def edit_requires_admin() -> set[str]:
    return _enum("ExposedEntityEditRequiresAdmin")
