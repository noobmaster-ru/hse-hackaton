"""Construct the initial task message from this session alone."""
import json
from pathlib import Path


PROMPT = Path(__file__).with_name("prompts") / "search-task.prompt.md"


def initial_messages(context, state):
    examples = PROMPT.with_name("search-few-shots.md").read_text(encoding="utf-8")
    instructions = PROMPT.read_text(encoding="utf-8").rstrip() + "\n\n" + examples
    return [{"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps({**context, "state": state}, ensure_ascii=False, allow_nan=False)}]
