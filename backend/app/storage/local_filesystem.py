from __future__ import annotations

import os
import re
import secrets
import stat
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator

from app.storage.interface import DocumentStorageError

_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def is_valid_storage_key(storage_key: str) -> bool:
    return isinstance(storage_key, str) and _KEY_PATTERN.fullmatch(storage_key) is not None


class LocalFilesystemDocumentStorage:
    """Filesystem storage using random keys and exclusive file creation."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def store(self, chunks: Iterable[bytes]) -> str:
        self._root.mkdir(parents=True, exist_ok=True)
        for _ in range(5):
            storage_key = secrets.token_urlsafe(32)
            destination = self._path_for_key(storage_key)
            shard = destination.parent
            try:
                shard.mkdir(exist_ok=True)
                if shard.is_symlink() or shard.resolve().parent != self._root.resolve():
                    raise DocumentStorageError("Storage directory is not safe")
                descriptor = os.open(
                    destination,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
            except FileExistsError:
                continue
            except DocumentStorageError:
                raise
            except OSError as exc:
                raise DocumentStorageError("Unable to create storage object") from exc

            try:
                with os.fdopen(descriptor, "wb") as output:
                    for chunk in chunks:
                        if not isinstance(chunk, bytes):
                            raise TypeError("Storage chunks must be bytes")
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                return storage_key
            except Exception:
                try:
                    destination.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    raise DocumentStorageError(
                        "Storage write failed and partial object cleanup failed"
                    ) from cleanup_error
                raise
        raise DocumentStorageError("Unable to allocate a unique storage key")

    def delete(self, storage_key: str) -> None:
        destination = self._path_for_key(storage_key)
        shard = destination.parent
        if shard.exists() and (
            shard.is_symlink() or shard.resolve().parent != self._root.resolve()
        ):
            raise DocumentStorageError("Storage directory is not safe")
        try:
            destination.unlink(missing_ok=True)
        except OSError as exc:
            raise DocumentStorageError("Unable to remove storage object") from exc

    @contextmanager
    def open_read(self, storage_key: str) -> Iterator[BinaryIO]:
        """Open only a regular object below the configured root.

        The key grammar prevents path syntax. Every directory/object component
        is checked for symlink/reparse attributes, and the opened file identity
        is compared with the checked path before the handle is returned.
        """
        destination = self._path_for_key(storage_key)
        root = self._root
        try:
            root_info = root.lstat()
            if _is_reparse(root_info) or not stat.S_ISDIR(root_info.st_mode):
                raise DocumentStorageError("Storage root is not a safe directory")
            resolved_root = root.resolve(strict=True)
            if resolved_root != root.absolute():
                raise DocumentStorageError("Storage root resolves through a redirected path")
            shard = destination.parent
            shard_info = shard.lstat()
            if _is_reparse(shard_info) or not stat.S_ISDIR(shard_info.st_mode):
                raise DocumentStorageError("Storage shard is not a safe directory")
            if shard.resolve(strict=True).parent != resolved_root:
                raise DocumentStorageError("Storage shard escaped the configured root")
            object_info = destination.lstat()
            if _is_reparse(object_info) or not stat.S_ISREG(object_info.st_mode):
                raise DocumentStorageError("Stored object is not a regular file")
            descriptor = os.open(destination, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except (FileNotFoundError, ValueError):
            raise
        except DocumentStorageError:
            raise
        except OSError as exc:
            raise DocumentStorageError("Unable to open stored object") from exc

        try:
            opened_info = os.fstat(descriptor)
            latest_info = destination.lstat()
            if (_is_reparse(latest_info) or not stat.S_ISREG(opened_info.st_mode)
                    or (opened_info.st_dev, opened_info.st_ino)
                    != (latest_info.st_dev, latest_info.st_ino)):
                raise DocumentStorageError("Stored object changed during safe open")
            resolved_object = destination.resolve(strict=True)
            if resolved_object.parent.parent != resolved_root:
                raise DocumentStorageError("Stored object escaped the configured root")
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                yield stream
        except DocumentStorageError:
            raise
        except OSError as exc:
            raise DocumentStorageError("Unable to read stored object") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def _path_for_key(self, storage_key: str) -> Path:
        if not is_valid_storage_key(storage_key):
            raise ValueError("Invalid storage key")
        return self._root / storage_key[:2] / f"{storage_key[2:]}.blob"


def _is_reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    )
