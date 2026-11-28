"""Native tool schemas for the current task session."""

SEED = {"type": "integer", "minimum": 0, "maximum": 2**32 - 1}
COUNT = {"type": "integer", "minimum": 1, "maximum": 200}
SCALE = {"type": "integer", "minimum": 1, "maximum": 100}
STRING = {"type": "string"}
INPUTS = {"type": "array", "minItems": 1, "maxItems": 200, "items": STRING}


def function(name, description, properties, required=()):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required),
                           "additionalProperties": False}}}


def choice(values):
    return {"type": "string", "enum": list(values)}


def experiment_tools(families, targets, *, stage, registered, shared_remaining,
                     directed_targets, reducible, observations, generator_slots):
    if stage == "FINISH":
        return []
    if stage == "PREPARE":
        controls = {"type": "array", "minItems": 2, "maxItems": 10, "items": {"type": "object",
                    "properties": {k: STRING for k in ("stdin", "valid", "invalid", "alternative")},
                    "required": ["stdin", "valid", "invalid"], "additionalProperties": False}}
        tools = [function("register_contract", "Write Python contract(mode, stdin, ref, out) for UTF-8 strings. "
                          "For 'valid', return True or False, or {status:'inconclusive',detail:str} when "
                          "validity cannot be determined. For 'judge', return "
                          "{status:'match'|'wrong_answer'|'inconclusive',detail:str}. "
                          "Supply 2–10 distinct controls, including alternative correct answers where applicable.",
                          {"source": STRING, "controls": controls}, ["source", "controls"])]
        if registered:
            tools.append(function("check_contract", "Qualify the current contract on its controls and "
                                  "actual reference output. Passing freezes this version.", {}))
        return tools

    tools = []
    directed = stage == "TARGET" and directed_targets
    if shared_remaining or directed:
        params = {"seed": SEED, "count": COUNT, "scale": SCALE}
        required = [] if shared_remaining else ["target"]
        if directed:
            params["target"] = choice(directed_targets)
        if generator_slots:
            tools.append(function("generate_family", "Register Python generate(seed, count, scale) -> list[str]. "
                                  "Run the generator and test the resulting inputs on all open solutions. "
                                  "Reuse the returned generator_id as family.",
                                  {"source": STRING, **params}, ["source", "seed", "count", *required]))
        tools.append(function("run_family", "Rerun a session generator, or select explicit and provide inputs. "
                              "Each new valid input is tested against all open solutions.",
                              {"family": choice(["explicit", *families]), **params, "inputs": INPUTS},
                              ["family", *required]))
    if families and shared_remaining:
        tools.append(function("screen_families", "Rerun selected session generators in a shared batch. "
                              "Omit families to screen all registered generators.",
                              {"families": {"type": "array", "minItems": 1, "uniqueItems": True,
                                            "items": choice(families)},
                               "count_per_family": COUNT, "scale": SCALE, "seed": SEED}))
    if stage == "TARGET" and targets:
        tools.append(function("read_submission", "Read the supplied source of one open solution.",
                              {"target": choice(targets)}, ["target"]))
    if observations:
        tools.append(function("inspect_observation", "Inspect measured outcomes and output previews "
                              "from a current-session observation.",
                              {"id": choice(observations), "target": STRING}, ["id"]))
    if reducible:
        tools.append(function("shrink_case", "Try smaller valid inputs for a locally verified case.",
                              {"id": choice(sorted(set(reducible.values()))), "target": choice(reducible),
                               "inputs": {**INPUTS, "maxItems": 8}}, ["id", "target"]))
    return tools
