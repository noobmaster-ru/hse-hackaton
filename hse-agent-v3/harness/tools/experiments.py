"""OpenRouter tool interface for sandboxed contest experiments."""


def function(name, description, properties, required=()):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required),
                           "additionalProperties": False}}}


def experiment_tools(families, targets):
    target = {"type": "string", "enum": list(targets)}
    tools = [
        function("check_contract", "Test the frozen semantic checker against the reference, accepted answers "
                 "and rejected answers. Run once before testing inputs.", {}),
        function("run_family", "Run a reproducible family on open solutions. Each unique valid input is "
                 "tested against every open submission. Provide inputs only for family=explicit.",
                 {"family": {"type": "string", "enum": [*families, "explicit"]},
                  "seed": {"type": "integer", "minimum": 0, "maximum": 4294967295},
                  "count": {"type": "integer", "minimum": 1, "maximum": 200},
                  "scale": {"type": "integer", "minimum": 1, "maximum": 100},
                  "target": target,
                  "inputs": {"type": "array", "minItems": 1, "maxItems": 200, "items": {"type": "string"}}},
                 ["family"]),
        function("read_submission", "Read one open submission to guide a new algorithmic hypothesis.",
                 {"target": target}, ["target"]),
        function("inspect_observation", "Read bounded observations and exact artifact paths for a case.",
                 {"id": {"type": "string"}, "target": target}, ["id"]),
        function("shrink_case", "Try smaller legal inputs for an already confirmed observation. "
                 "A replacement must reproduce the same class in a fresh sandbox.",
                 {"id": {"type": "string"}, "target": target,
                  "inputs": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "string"}}},
                 ["id", "target"]),
    ]
    if families:
        tools.append(function("screen_families", "Test a batch of each named mathematical family against all "
            "open solutions. The default covers every family. Returns per-family verdict counts and one "
            "representative observation per family, including reference and submission output.",
            {"families": {"type": "array", "minItems": 1, "uniqueItems": True,
                          "items": {"type": "string", "enum": list(families)}},
             "count_per_family": {"type": "integer", "minimum": 1, "maximum": 200},
             "scale": {"type": "integer", "minimum": 1, "maximum": 100},
             "seed": {"type": "integer", "minimum": 0, "maximum": 4294967295}}))
    return tools
