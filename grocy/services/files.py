from __future__ import annotations

import base64
import re
from pathlib import Path

from ..util import GrocyError
from . import BaseService

_VALID_GROUP = re.compile(r"^[A-Za-z0-9_\-]+$")


class FilesService(BaseService):
    @property
    def base(self) -> Path:
        return self.cfg.files_path

    def get_file_path(self, group: str, file_name_b64: str) -> Path:
        """File names are passed base64 encoded in the API (like the PHP version)."""
        if not _VALID_GROUP.match(group or ""):
            raise GrocyError("Invalid file group")
        try:
            file_name = base64.b64decode(file_name_b64, validate=False).decode()
        except Exception as ex:
            raise GrocyError("Invalid filename") from ex
        if not file_name or "/" in file_name or "\\" in file_name or file_name in (".", ".."):
            raise GrocyError("Invalid filename")
        folder = self.base / group
        folder.mkdir(parents=True, exist_ok=True)
        return folder / file_name

    def save(self, group, file_name_b64, data: bytes):
        self.get_file_path(group, file_name_b64).write_bytes(data)

    def delete(self, group, file_name_b64):
        path = self.get_file_path(group, file_name_b64)
        if path.exists():
            path.unlink()
