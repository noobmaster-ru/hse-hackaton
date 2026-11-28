"""Construct the initial task message from this session alone."""
import json
from pathlib import Path


PROMPT = Path(__file__).with_name("prompts") / "search-task.prompt.md"


def initial_messages(context, max_calls, task_seconds):
    payload = {**context, "physical_requests_available": max_calls, "task_seconds_remaining": task_seconds}
    return [{"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, allow_nan=False)}]
