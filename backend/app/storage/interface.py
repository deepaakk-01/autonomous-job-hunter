from collections.abc import Iterable
from contextlib import AbstractContextManager
from typing import BinaryIO
from typing import Protocol


class DocumentStorageError(OSError):
    """Raised when a document cannot be stored or removed safely."""


class DocumentStorage(Protocol):
    """Storage interface that keeps provider paths out of persisted metadata."""

    def store(self, chunks: Iterable[bytes]) -> str:
        """Store all chunks and return an opaque storage key."""

    def delete(self, storage_key: str) -> None:
        """Remove the object identified by a previously returned key."""

    def open_read(self, storage_key: str) -> AbstractContextManager[BinaryIO]:
        """Open a bounded sequential read handle for an opaque object key."""
