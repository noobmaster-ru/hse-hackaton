"""Atomic artifact publication and explicit diagnostics for storage failures."""
import os
from pathlib import Path
import tempfile


class StorageError(Exception):
    def __init__(self, path, cause):
        super().__init__(f"{path}: {cause}")
        self.path = Path(path)


def atomic_bytes(target, data):
    temporary = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        os.replace(temporary, target)
    except OSError as exc:
        raise StorageError(target, exc) from exc
    finally:
        if temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as exc:
                raise StorageError(temporary, exc) from exc
