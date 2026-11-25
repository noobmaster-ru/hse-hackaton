"""Validator ABI inside the untrusted, disposable container."""

import json
from pathlib import Path
import sys


def load_code():
    return compile(Path("/job/validator.py").read_bytes(), "validator.py", "exec")


if sys.argv[1:] == ["--syntax-only"]:
    error = None
    try:
        load_code()
    except SyntaxError as exc:
        error = {"message": exc.msg[:512], "line": exc.lineno, "column": exc.offset,
                 "source": (exc.text or "").rstrip("\r\n")[:240]}
    print(json.dumps({"syntax_error": error}, ensure_ascii=True))
else:
    namespace = {"__name__": "generated_validator"}
    exec(load_code(), namespace)
    result = namespace["validate"](Path("/job/stdin").read_bytes(), Path("/job/stdout").read_bytes())
    if result is not None and (not isinstance(result, str) or not result.strip()):
        raise TypeError("validate must return None or a nonempty violated rule")
    print(json.dumps({"rule": result}, ensure_ascii=True))
