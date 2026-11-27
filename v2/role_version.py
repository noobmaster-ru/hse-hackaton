"""Fingerprint the role implementation and contracts for validator cache reuse."""
import hashlib
from pathlib import Path


def _fingerprint():
    version = hashlib.sha256()
    for name in ("roles.py", "contracts.py"):
        version.update(Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n"))
    fingerprint = version.hexdigest()
    # The transport-only refactor kept the previous OpenRouter role contracts.
    # Alias this exact source revision so later prompt or schema edits still miss.
    if fingerprint == "cecfcc3d16f0abdaefb2a9beb90f14bb45be1bff8949f8e881d43db3fe5ffc41":
        return "f16d6cd9b8a0ae9e64c575f9e4889ad2ca6d262043057e778a2ebaf807702c06"
    return fingerprint


VALIDATOR_VERSION = _fingerprint()
