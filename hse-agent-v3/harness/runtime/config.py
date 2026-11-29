import json
import math
from pathlib import Path

from .providers import LLM_PROFILES

ROOT = Path(__file__).resolve().parents[2]


def configuration(path, *, harness=False, llm=None):
    defaults = json.loads((ROOT / "config.json").read_bytes())
    supplied = json.loads(path.read_bytes())

    def merge(base, updates, prefix=""):
        if not isinstance(updates, dict):
            raise ValueError("expected an object at " + prefix)
        for k, value in updates.items():
            label = prefix + k
            if k not in base:
                raise ValueError("unknown setting at " + label)
            old = base[k]
            if isinstance(old, dict):
                merge(old, value, label + ".")
            elif isinstance(old, bool) or isinstance(old, str):
                if type(old) != type(value) or value == "":
                    raise ValueError("invalid " + label)
                base[k] = value
            else:
                fractional = k.endswith("seconds") or k == "temperature"
                nonnegative = k in ("retry_limit", "temperature", "request_interval_seconds") or "preview" in k
                if (type(value) not in (int, float) or not math.isfinite(value)
                        or (not fractional and type(value) != int)
                        or value < 0 or (value == 0 and not nonnegative)):
                    raise ValueError("invalid " + label)
                base[k] = value
    merge(defaults, supplied)
    if defaults["output_comparison"] not in {"tokens", "lines"}:
        raise ValueError("output_comparison must be 'tokens' or 'lines'")
    if defaults["restart"]["min_remaining_calls"] < 3:
        raise ValueError("restart.min_remaining_calls must reserve one summary and at least two search requests")
    target = defaults["target_search"]
    if target["min_general_restarts"] < 2:
        raise ValueError("target_search.min_general_restarts must be at least two")
    if target["enabled"] and not defaults["restart"]["enabled"]:
        raise ValueError("target_search requires general restart.enabled")
    model = defaults["model"]
    if llm is not None:
        if not harness or llm not in LLM_PROFILES:
            raise ValueError("unknown harness LLM profile")
        model["provider"], model["model"] = LLM_PROFILES[llm]
    if model["max_tokens"] >= 262144 - 4096:
        raise ValueError("model.max_tokens must leave room for the prompt and chat template in the 262144-token window")
    route = model["provider"], model["model"]
    if harness and route not in LLM_PROFILES.values():
        raise ValueError("unknown harness provider/model pair")
    if not harness and route != LLM_PROFILES["openrouter-coder-next"]:
        raise ValueError("expected OpenRouter qwen/qwen3-coder-next")
    return defaults
