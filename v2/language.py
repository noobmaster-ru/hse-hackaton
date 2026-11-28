"""Select the sandbox toolchain for a single-file contest program."""

from enum import Enum
from pathlib import Path


class Language(str, Enum):
    CPP = "cpp"
    PYTHON = "py"

    @classmethod
    def from_path(cls, path):
        # Older manifests also use extensionless paths for C++ programs.
        return cls.PYTHON if Path(path).suffix.lower() == ".py" else cls.CPP
