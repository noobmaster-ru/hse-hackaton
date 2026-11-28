"""Trusted procedures and the current session's native tool specifications."""
import copy
import hashlib
import json
from pathlib import Path

PROFILE = Path(__file__).resolve().parent
SKILLS = ("constructive-outputs", "enumeration", "reduction", "scaling", "source-analysis")
TOOL_INSTRUCTIONS = ("register_contract", "check_contract", "generate_family", "run_family", "screen_families")


class Profile:
    def __init__(self, engine):
        self.versions = {}
        self.tool_artifacts = {}
        self.empty_requests = {}

        def read(path):
            raw = path.read_bytes()
            self.versions[str(path.relative_to(PROFILE))] = hashlib.sha256(raw).hexdigest()
            return raw.decode()

        rules = read(PROFILE / "AGENTS.md")
        role = read(PROFILE / "agents/search.agent.md")
        prompt = read(PROFILE / "prompts/search-task.prompt.md")
        self.skills = {name: read(PROFILE / "skills" / name / "SKILL.md") for name in SKILLS}
        self.instructions = {name: read(PROFILE / "instructions" / f"{name}.instructions.md").strip()
                             for name in TOOL_INSTRUCTIONS}
        self.messages = [{"role": "system", "content": rules + "\n" + role},
                         {"role": "user", "content": prompt + "\n" + json.dumps(engine.context, ensure_ascii=False)}]

    def request_tools(self, engine):
        # Take a fresh snapshot for each physical request. Earlier requests keep their original schema.
        tools = copy.deepcopy(engine.tools)
        for tool in tools:
            fn = tool["function"]
            if fn["name"] in self.instructions:
                fn["description"] += "\n" + self.instructions[fn["name"]]
        tools.append({"type": "function", "function": {
            "name": "load_skill",
            "description": "Read one optional procedure for the next experiment.",
            "parameters": {"type": "object", "required": ["name"], "additionalProperties": False,
                           "properties": {"name": {"type": "string", "enum": list(self.skills)}}}}})
        return tools

    def dispatch(self, engine, name, args):
        if name == "load_skill":
            return {"name": args["name"], "procedure": self.skills[args["name"]]}
        return engine.dispatch(name, args)

    def experiment(self, engine, name, args, fingerprint, number):
        # An implicit screen selects the live registry and can change between calls.
        cacheable = name != "screen_families" or "families" in args
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()
        if cacheable and digest in self.empty_requests:
            return {**self.empty_requests[digest], "status": "repeated_empty_experiment",
                    "next": "Select a different input or a new family."}
        result = self.dispatch(engine, name, args)
        if "error" in result:
            return result
        rows = result.get("families", [result]) if name == "screen_families" else [result]
        if all(row.get("tested") == 0 for row in rows):
            summary = {"tested": 0, "first_call": number}
            for key in ("generator_id", "invalid_example", "validation_diagnostic"):
                value = next((row[key] for row in [result, *rows] if row.get(key)), None)
                if value is not None:
                    summary[key] = value
            if cacheable and not any(row.get("validation_inconclusive") for row in rows):
                self.empty_requests[digest] = summary
            return {**result, "status": "empty_experiment",
                    "next": "No new valid input ran. Use the observation to revise the experiment."}
        return result
