"""API keys and login sessions."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from ..util import now, random_hex
from . import BaseService

API_KEY_TYPE_DEFAULT = "default"
API_KEY_TYPE_SPECIAL_PURPOSE_CALENDAR_ICAL = "special-purpose-calendar-ical"

SESSION_TOKEN_TYPE_ACCESS = 1
SESSION_TOKEN_TYPE_REMEMBER_ME = 2
SESSION_COOKIE_ACCESS = "grocy_session_access_token"
SESSION_COOKIE_REMEMBER_ME = "grocy_session_remember_me_token"
SESSION_EXPIRATION = {
    SESSION_TOKEN_TYPE_ACCESS: 864000,  # 10 days
    SESSION_TOKEN_TYPE_REMEMBER_ME: 15552000,  # 180 days
}


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


class ApiKeyService(BaseService):
    def create_api_key(self, key_type=API_KEY_TYPE_DEFAULT, description=None, user_id=None) -> str:
        key = random_hex(24)
        self.db.insert(
            "api_keys",
            {
                "api_key": key,
                "user_id": user_id if user_id is not None else self.user_id,
                "expires": "2999-12-31 23:59:59",
                "key_type": key_type,
                "description": description,
            },
        )
        return key

    def get_or_create_api_key(self, key_type):
        if key_type == API_KEY_TYPE_DEFAULT:
            return None
        row = self.db.fetchone("SELECT api_key FROM api_keys WHERE key_type = ? AND expires > ?", (key_type, now()))
        return row["api_key"] if row else self.create_api_key(key_type)

    def is_valid_api_key(self, key, key_type=API_KEY_TYPE_DEFAULT) -> bool:
        if not key:
            return False
        row = self.db.fetchone(
            "SELECT id FROM api_keys WHERE api_key = ? AND expires > ? AND key_type = ?", (key, now(), key_type)
        )
        if row is None:
            return False
        self.db.update("api_keys", row["id"], {"last_used": now()})
        return True

    def get_user_by_api_key(self, key):
        row = self.db.fetchone("SELECT user_id FROM api_keys WHERE api_key = ?", (key,))
        return self.db.get("users", row["user_id"]) if row else None

    def remove_api_key(self, key):
        self.db.execute("DELETE FROM api_keys WHERE api_key = ?", (key,))


class SessionService(BaseService):
    def create_token(self, token_type: int, user_id: int, client_info: str) -> str:
        token = random_hex(32)
        expires = datetime.now() + timedelta(seconds=SESSION_EXPIRATION.get(token_type, 0))
        self.db.insert(
            "sessions",
            {
                "user_id": user_id,
                "token_type": token_type,
                "token_hash": _sha256(token),
                "expires": _ts(expires),
                "client_info": client_info,
                "last_used": now(),
            },
        )
        self._delete_expired()
        return token

    def delete_token(self, token_type: int, token: str):
        self.db.execute("DELETE FROM sessions WHERE token_type = ? AND token_hash = ?", (token_type, _sha256(token)))
        self._delete_expired()

    def get_user_by_valid_token(self, token_type: int, token: str | None):
        if not token:
            return None
        row = self.db.fetchone(
            "SELECT id, user_id FROM sessions WHERE token_type = ? AND token_hash = ? AND expires > ?",
            (token_type, _sha256(token), now()),
        )
        if row is None:
            return None
        self.db.update("sessions", row["id"], {"last_used": now()})
        return self.db.get("users", row["user_id"])

    def get_default_user(self):
        return self.db.fetchone("SELECT * FROM users ORDER BY id LIMIT 1")

    def _delete_expired(self):
        self.db.execute("DELETE FROM sessions WHERE expires < ?", (now(),))
