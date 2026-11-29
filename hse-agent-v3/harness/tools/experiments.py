"""The same native tools are available throughout a task."""

MAX_GENERATED_INPUTS = 50
MAX_VERIFY_BATCH = 8


def function(name, description, properties, required=None):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(properties if required is None else required),
                           "additionalProperties": False}}}


TOOLS = [
    function("test_input", "Run a complete input against the reference and every open submission.", {
        "stdin": {"type": "string", "description": "Exact UTF-8 standard input including its whitespace."},
    }),
    function("run_generator", "Explore a hypothesis with distinct legal inputs from a deterministic Python function. "
             "For cheap cases, vary meaningful parameters systematically across 20–50 inputs when possible.", {
        "python_code": {"type": "string", "description":
                        "Full Python source defining generate(seed, count) -> list[str]. Each string is a complete input."},
        "seed": {"type": "integer", "minimum": 0, "description": "Nonnegative seed supplied to generate."},
        "count": {"type": "integer", "minimum": 1, "maximum": MAX_GENERATED_INPUTS,
                  "description": "Budget of distinct complete inputs (1–50). Use smaller batches for expensive cases."},
    }),
    function("verify_candidates", "Use only after a search has returned a pending candidate. "
             "An empty queue cannot initialize a checker. Supply the task checker on the first actual "
             "verification, then omit its code to reuse it. For a specific defect, submit revised code and revision_reason.", {
        "revision_reason": {"type": "string", "description": "For a replacement, identify the missed constraint, output rule or failed control and how the code corrects it."},
        "candidate_ids": {"type": "array", "minItems": 1, "maxItems": MAX_VERIFY_BATCH, "items": {"type": "string"},
                          "description": "Current candidate IDs to check. Omit to check a recommended batch across open targets."},
        "python_code": {"type": "string", "description":
                        "Full Python defining validate_input(stdin) -> True, False or None and "
                        "compare_outputs(stdin, reference_stdout, submission_stdout) -> "
                        "'match', 'wrong_answer' or 'inconclusive'. Implement the statement's input and output "
                        "rules for all submissions, including alternative answers. Required until a checker is ready."},
    }, required=[]),
]
