"""Validate the simple native argument types against the exact offered schema."""


def validate(schema, value, path="arguments"):
    kind = schema["type"]
    if type(value) is not {"object": dict, "string": str, "integer": int}[kind]:
        raise ValueError(f"{path}: expected {kind}")
    if kind == "object":
        for key in schema["required"]:
            if key not in value:
                raise ValueError(f"{path}: missing {key}")
        for key, item in value.items():
            if key not in schema["properties"]:
                raise ValueError(f"{path}: unexpected argument {key}")
            validate(schema["properties"][key], item, f"{path}.{key}")
    if kind == "integer" and (value < schema.get("minimum", value) or value > schema.get("maximum", value)):
        raise ValueError(f"{path}: integer outside advertised limits")
