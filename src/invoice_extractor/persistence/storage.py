"""Original files on disk, named by their SHA-256: the name reveals nothing and the same file is
stored once."""

from __future__ import annotations

import os
import uuid
from pathlib import Path


class FileStorage:
    def __init__(self, directory: Path) -> None:
        self._directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def save(self, sha256: str, content: bytes) -> None:
        path = self._path(sha256)
        if path.exists():
            return
        temporary = path.with_name(f"{sha256}.{uuid.uuid4().hex}.tmp")
        temporary.write_bytes(content)
        os.replace(temporary, path)

    def read(self, sha256: str) -> bytes:
        return self._path(sha256).read_bytes()

    def delete(self, sha256: str) -> None:
        self._path(sha256).unlink(missing_ok=True)

    def _path(self, sha256: str) -> Path:
        if len(sha256) != 64 or not all(c in "0123456789abcdef" for c in sha256):
            raise ValueError("Not a SHA-256")
        return self._directory / sha256
