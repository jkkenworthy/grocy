"""Business logic services. Each service wraps a ``Database`` and the ``Config``."""

from __future__ import annotations

from ..config import Config
from ..db import Database, current_user_id


class BaseService:
    def __init__(self, db: Database, cfg: Config):
        self.db = db
        self.cfg = cfg

    @property
    def user_id(self) -> int | None:
        return current_user_id.get()

    def user_setting(self, key: str):
        from .users import UsersService

        return UsersService(self.db, self.cfg).get_user_setting(self.user_id, key)
