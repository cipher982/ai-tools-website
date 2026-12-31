"""File storage helpers backed by DATA_DIR."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from typing import Iterator


def data_dir() -> Path:
    """Return the configured data directory."""
    return Path(os.getenv("DATA_DIR", "data"))


def data_path(*parts: str | os.PathLike[str]) -> Path:
    """Resolve a relative file path below DATA_DIR."""
    return data_dir().joinpath(*parts)


def read_json(relative_path: str | os.PathLike[str], default: Any) -> Any:
    """Read JSON from DATA_DIR, returning a copy of default when missing."""
    path = data_path(relative_path)
    if not path.exists():
        return json.loads(json.dumps(default))
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(relative_path: str | os.PathLike[str], payload: Any) -> None:
    """Atomically write JSON below DATA_DIR."""
    content = json.dumps(payload, indent=2).encode("utf-8")
    write_bytes(relative_path, content)


def write_bytes(relative_path: str | os.PathLike[str], content: bytes) -> None:
    """Atomically write bytes to a file below DATA_DIR."""
    path = data_path(relative_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def read_text(relative_path: str | os.PathLike[str]) -> str | None:
    """Read a UTF-8 text file below DATA_DIR, returning None when missing."""
    path = data_path(relative_path)
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


@contextmanager
def exclusive_lock(lock_name: str = "data.lock") -> Iterator[None]:
    """Hold an exclusive advisory lock on a lock file in DATA_DIR."""
    lock_path = data_path(lock_name)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
