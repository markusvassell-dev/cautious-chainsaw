"""Filesystem-backed document store.

Used for development, tests, and production deployments where a Railway volume is
attached to a single service. Note the constraint that pushed the S3 backend into
existence: a Railway volume mounts to one service only, so if the API owns the volume
the worker cannot read documents, and vice versa.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import BinaryIO

from app.storage.base import DocumentStore, StorageError, StorageUsage

logger = logging.getLogger(__name__)


class LocalDocumentStore(DocumentStore):
    name = "local"

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path_for(self, key: str) -> Path:
        """Resolve a key to a path, refusing anything that escapes the root.

        Keys are generated internally from content hashes, so traversal should be
        impossible — but this store is the last thing standing between a malformed key
        and the filesystem, so it checks anyway.
        """
        candidate = (self.root / key).resolve()
        if not candidate.is_relative_to(self.root):
            raise StorageError(f"Refusing to access {key!r}: outside the storage root.")
        return candidate

    def put(self, data: bytes, key: str, content_type: str) -> None:
        path = self._path_for(key)
        if path.exists():
            # Content-addressed: identical key means identical bytes. Nothing to do.
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temporary name and rename, so a crash mid-write cannot leave a
        # truncated file sitting at a key the database believes is complete.
        temporary = path.with_suffix(path.suffix + ".partial")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    def open(self, key: str) -> BinaryIO:
        path = self._path_for(key)
        if not path.is_file():
            raise StorageError(f"No stored object at {key!r}.")
        return path.open("rb")

    def delete(self, key: str) -> bool:
        path = self._path_for(key)
        if not path.is_file():
            return False
        path.unlink()
        # Tidy up now-empty shard directories so the tree does not accumulate cruft.
        for parent in (path.parent, path.parent.parent):
            try:
                if parent != self.root and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError:  # pragma: no cover - best effort only
                break
        return True

    def exists(self, key: str) -> bool:
        return self._path_for(key).is_file()

    def usage(self) -> StorageUsage:
        count = 0
        total = 0
        for path in self.root.rglob("*"):
            if path.is_file() and not path.name.endswith(".partial"):
                count += 1
                total += path.stat().st_size
        return StorageUsage(backend=self.name, object_count=count, total_bytes=total)
