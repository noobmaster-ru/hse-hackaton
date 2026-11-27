"""Launch configuration shared by single-pair and collection commands."""
from copy import deepcopy
import math

from .generation import generation_config, knowledge_config


LLM_PROFILES = {
    "openrouter-coder-next": ("openrouter", "qwen/qwen3-coder-next"),
    "openrouter-qwen36": ("openrouter", "qwen/qwen3.6-27b"),
    "hse-coder-next": ("hse", "Qwen/Qwen3-Coder-Next"),
}


def check_config(config):
    config = deepcopy(config)
    if not isinstance(config, dict):
        raise ValueError("Expected a profile object")
    config["generation"] = generation_config(config.get("generation", {
        "strategies": {"logic": True, "boundary": True}, "max_rounds": 3, "max_unique_inputs": 12}))
    if isinstance(config.get("sandbox"), dict):
        config["sandbox"].setdefault("generated_input_bytes", 1024 * 1024)
        config["sandbox"].setdefault("memory_mib", 2048)
    if isinstance(config.get("repairs"), dict):
        config["repairs"].setdefault("validator_response", 2)
    if "validator_review" not in config and isinstance(config.get("model_settings"), dict):
        initial = config["model_settings"].get("max_tokens")
        if type(initial) is int:
            config["validator_review"] = {"max_tokens": initial, "retry_max_tokens": max(16384, initial)}
    groups = {"modules": {"input_validation", "output_validation", "submission", "validator_cache"},
              "model_settings": {"temperature", "max_tokens", "timeout_seconds"},
              "repairs": {"input", "validator", "validator_response"},
              "validator_review": {"max_tokens", "retry_max_tokens"},
              "sandbox": {"image", "docker_timeout_seconds", "time_seconds", "memory_mib", "compile_seconds", "compile_memory_mib",
                          "validator_seconds", "validator_memory_mib", "pids", "output_bytes", "generated_input_bytes", "executable_bytes"},
              "tracing": {"enabled", "base_url", "timeout_seconds"}}
    required = {"agent_mode": "multi_agent",
                "api_type": "openai_chat_completions", "tool_calling": False}
    if "knowledge" in config or config["generation"]["strategies"]["knowledge_guided"]:
        config["knowledge"] = knowledge_config(config.get("knowledge", {}))
    if config.keys() - {"knowledge"} != {*required, *groups, "provider", "model", "generation", "prompt_version"}:
        raise ValueError("Expected the top-level fields in profile.json")
    if (config["provider"], config["model"]) not in LLM_PROFILES.values():
        raise ValueError("Unsupported provider and model pair")
    for group, fields in groups.items():
        if not isinstance(config[group], dict) or set(config[group]) != fields:
            raise ValueError(f"Unexpected or missing fields in {group}")
    for name, value in required.items():
        if type(config.get(name)) != type(value) or config[name] != value:
            raise ValueError(f"Unsupported {name}")
    for name in ("input_validation", "output_validation", "submission", "validator_cache"):
        if type(config["modules"][name]) is not bool:
            raise ValueError(f"Invalid module switch {name}")
    for name in ("input", "validator", "validator_response"):
        value = config["repairs"][name]
        if type(value) is not int or not 0 <= value <= 8:
            raise ValueError(f"Invalid repair budget: {name}")
    for name in ("docker_timeout_seconds", "time_seconds", "memory_mib", "compile_seconds", "compile_memory_mib",
                 "validator_seconds", "validator_memory_mib", "pids", "output_bytes", "generated_input_bytes", "executable_bytes"):
        value = config["sandbox"][name]
        if type(value) not in (int, float) or not 0 < value <= 2**40:
            raise ValueError(f"Invalid sandbox limit: {name}")
    for key in ("output_bytes", "generated_input_bytes", "pids", "executable_bytes"):
        if type(config["sandbox"][key]) is not int:
            raise ValueError(f"Expected an integer for {key}")
    settings, tracing = config["model_settings"], config["tracing"]
    if type(settings["max_tokens"]) is not int or not 1 <= settings["max_tokens"] <= 131072:
        raise ValueError("Invalid model token limit")
    review = config["validator_review"]
    if any(type(limit) is not int for limit in review.values()) or not (
            1 <= review["max_tokens"] <= review["retry_max_tokens"] <= 131072):
        raise ValueError("Invalid validator review token limits")
    if type(settings["temperature"]) not in (int, float) or not 0 <= settings["temperature"] <= 2:
        raise ValueError("Invalid model temperature")
    for timeout in (settings["timeout_seconds"], tracing["timeout_seconds"]):
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be a finite positive number")
    if type(tracing["enabled"]) is not bool or not isinstance(tracing["base_url"], str):
        raise ValueError("Invalid tracing configuration")
    for string in (config["prompt_version"], config["sandbox"]["image"]):
        if not isinstance(string, str) or not string.strip():
            raise ValueError("Prompt version and sandbox image must be nonempty strings")

    return config
