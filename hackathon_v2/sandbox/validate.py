"""Validator ABI inside the untrusted, disposable container."""

import json
from pathlib import Path

namespace = {"__name__": "generated_validator"}
exec(compile(Path("/job/validator.py").read_bytes(), "validator.py", "exec"), namespace)
result = namespace["validate"](Path("/job/stdin").read_bytes(), Path("/job/stdout").read_bytes())
if result is not None and (not isinstance(result, str) or not result.strip()):
    raise TypeError("validate must return None or a nonempty violated rule")
print(json.dumps({"rule": result}, ensure_ascii=True))
