import json

from .storage import atomic_bytes
from .trace import sanitize, environment_secrets


class Artifacts:
    def __init__(self, root):
        self.root = root

    def bytes(self, path, data):
        atomic_bytes(self.root / path, data)

    def json(self, path, obj):
        self.bytes(path, (json.dumps(sanitize(obj, environment_secrets()), ensure_ascii=True, indent=2,
                                     allow_nan=False) + "\n").encode())

    def preview(self, path, data, cap, truncated=False):
        return {"text": data[:cap].decode("utf-8", "replace"), "captured_bytes": len(data),
                "truncated": truncated or len(data) > cap, "artifact": str(path)}
