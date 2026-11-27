"""Shared launch options and collection-mode dispatch."""
import json
from pathlib import Path
import runpy
import sys

from .config import check_config, LLM_PROFILES
from .provider import load_provider_key


DEFAULT_LLM = "openrouter-coder-next"
SHIPPED_PROFILE = Path(__file__).resolve().parents[1] / "profile.json"


def add_profile_arguments(parser):
    parser.add_argument("--config", type=Path,
                        help="runtime settings (default: shipped profile.json)")
    parser.add_argument("--llm", choices=LLM_PROFILES,
                        help=f"override provider and model (shipped default: {DEFAULT_LLM})")


def load_profile(args):
    config = json.loads((args.config or SHIPPED_PROFILE).read_bytes())
    llm = args.llm
    if args.config is None and llm is None:
        llm = DEFAULT_LLM
    if llm is not None and isinstance(config, dict):
        config["provider"], config["model"] = LLM_PROFILES[llm]
    config = check_config(config)
    load_provider_key(config["provider"])
    return config


def dispatch_collection(package):
    """Let the collector own parsing, signals and exit status in batch mode."""
    options = sys.argv[1:sys.argv.index("--")] if "--" in sys.argv else sys.argv[1:]
    if "--collect" in options:
        sys.argv.remove("--collect")
        runpy.run_module(package + ".collector", run_name="__main__", alter_sys=True)
