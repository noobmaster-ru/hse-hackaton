"""The same native tools are available throughout a task."""

MAX_GENERATED_INPUTS = 50


def function(name, description, properties, required=None):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(properties if required is None else required),
                           "additionalProperties": False}}}


TOOLS = [
    function("test_input", "Test one complete input against the reference and every open submission.", {
        "stdin": {"type": "string", "description": "Exact UTF-8 standard input including its whitespace."},
    }),
    function("run_generator", "Generate and test several complete inputs in the sandbox.", {
        "python_code": {"type": "string", "description":
                        "Full deterministic Python defining generate(seed, count) -> list[str]."},
        "seed": {"type": "integer", "minimum": 0, "description": "Nonnegative seed supplied to generate."},
        "count": {"type": "integer", "minimum": 1, "maximum": MAX_GENERATED_INPUTS,
                  "description": "Maximum number of complete inputs to return (1–50)."},
    }),
    function("verify_candidate", "Recheck one observed candidate in a fresh sandbox under the task rules.", {
        "candidate_id": {"type": "string", "description": "ID from a previous search observation."},
        "python_code": {"type": "string", "description":
                        "Full Python defining validate_input(stdin) -> True, False or None. For an output "
                        "difference also define compare_outputs(stdin, reference_stdout, submission_stdout) "
                        "-> 'match', 'wrong_answer' or 'inconclusive'. Check validity and answer semantics "
                        "against the statement, including alternatives."},
    }),
]
