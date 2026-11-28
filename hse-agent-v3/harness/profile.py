"""Runtime instructions, tool selection and experiment feedback for one task."""
import copy
import hashlib
import json
from pathlib import Path

PROFILE = Path(__file__).resolve().parent


class Profile:
    def __init__(self, engine):
        self.versions = {}
        self.tool_artifacts = {}
        self.read_targets = set()
        self.attempted_targets = set()
        self.focus = None
        self.empty_requests = {}
        self.retry_shared_screen = False

        def read(path):
            raw = path.read_bytes()
            self.versions[str(path.relative_to(PROFILE))] = hashlib.sha256(raw).hexdigest()
            return raw.decode()

        rules = read(PROFILE / "AGENTS.md")
        role = read(PROFILE / "agents/search.agent.md")
        prompt = read(PROFILE / "prompts/search-task.prompt.md")
        self.skills = {path.parent.name: read(path) for path in sorted((PROFILE / "skills").glob("*/SKILL.md"))}
        tools = copy.deepcopy(engine.tools)
        for tool in tools:
            fn = tool["function"]
            instruction = PROFILE / "instructions" / (fn["name"] + ".instructions.md")
            if instruction.is_file():
                fn["description"] += "\n" + read(instruction).strip()
        tools.append({"type": "function", "function": {
            "name": "load_skill",
            "description": "Read one optional procedure for the next experiment.",
            "parameters": {"type": "object", "required": ["name"], "additionalProperties": False,
                           "properties": {"name": {"type": "string", "enum": list(self.skills)}}}}})
        self.tools = tools
        self.names = {tool["function"]["name"] for tool in tools}
        self.messages = [{"role": "system", "content": rules + "\n" + role},
                         {"role": "user", "content": prompt + "\n" + json.dumps(engine.context, ensure_ascii=False)}]

    def request_tools(self, provider, engine):
        # The shared screen includes checker qualification. The first action can
        # therefore test an entire family before the first round-trip ends.
        if len(self.messages) == 2 and "screen_families" in self.names and (
                provider == "hse" or "read_submission" in self.names):
            return [tool for tool in self.tools if tool["function"]["name"] == "screen_families"]
        if self.retry_shared_screen and "screen_families" in self.names:
            self.focus = None
            return [tool for tool in self.tools if tool["function"]["name"] == "screen_families"]
        self.focus = next((sid for sid in getattr(engine, "targets_after_screen", ())
                           if sid not in self.attempted_targets), None)
        if self.focus is not None:
            names = {"run_family", "generate_family"} if self.focus in self.read_targets else {"read_submission"}
            selected = [copy.deepcopy(t) for t in self.tools if t["function"]["name"] in names]
            for tool in selected:
                fn = tool["function"]
                fn["description"] += f" This turn is reserved for {self.focus}."
                parameters = fn["parameters"]
                parameters["properties"]["target"] = {"type": "string", "enum": [self.focus]}
                if "target" not in parameters["required"]:
                    parameters["required"].append("target")
            return selected
        reducible = getattr(engine, "reducible_cases", None)
        if reducible is None or "shrink_case" not in self.names:
            return self.tools
        selected = [tool for tool in self.tools if tool["function"]["name"] != "shrink_case"]
        eligible = engine.targets_after_screen
        if not getattr(engine, "catalog_only", False) and self.read_targets:
            selected = copy.deepcopy(selected)
            for entry in selected:
                fn = entry["function"]
                if fn["name"] in ("run_family", "generate_family"):
                    properties = fn["parameters"]["properties"]
                    if eligible:
                        properties["target"] = {"type": "string", "enum": eligible}
                    else:
                        properties.pop("target", None)
                        fn["description"] += " Use the remaining shared budget; omit target."
        if reducible:
            shrink = copy.deepcopy(next(t for t in self.tools if t["function"]["name"] == "shrink_case"))
            fn = shrink["function"]
            fn["parameters"]["properties"]["target"]["enum"] = list(reducible)
            fn["parameters"]["properties"]["id"]["enum"] = sorted(set(reducible.values()))
            fn["description"] += " Current verified cases by target: " + json.dumps(reducible)
            selected.append(shrink)
        return selected

    def dispatch(self, engine, name, args):
        if name not in self.names:
            raise ValueError("unknown tool: " + name)
        if name == "load_skill":
            if set(args) != {"name"} or not isinstance(args["name"], str) or args["name"] not in self.skills:
                raise ValueError("expected one registered skill name")
            return {"name": args["name"], "procedure": self.skills[args["name"]]}
        result = engine.dispatch(name, args)
        if name == "screen_families":
            self.retry_shared_screen = False
        elif (name in ("run_family", "generate_family") and result.get("status") == "budget_exhausted"
              and args.get("target") is not None and getattr(engine, "shared_cases_remaining", 0) > 0):
            self.retry_shared_screen = True
        if name == "read_submission" and "source" in result:
            self.read_targets.add(args["target"])
        if self.focus is not None and name in ("run_family", "generate_family"):
            # A rejected proposal still used this target's model turn. Give
            # its siblings their turn before allowing further repairs.
            self.attempted_targets.add(self.focus)
        return result

    def experiment(self, engine, name, args, fingerprint, number):
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()
        if digest in self.empty_requests:
            return {**self.empty_requests[digest], "status": "repeated_empty_experiment",
                    "next": "Select a different input or a new family."}
        result = self.dispatch(engine, name, args)
        rows = result.get("families", [result]) if name == "screen_families" else [result]
        if all(row.get("tested") == 0 for row in rows):
            reasons = [row["invalid_example"] for row in rows if row.get("invalid_example")]
            self.empty_requests[digest] = {"tested": 0, "first_call": number,
                                           "invalid_example": next(iter(reasons), None)}
            return {**result, "status": "empty_experiment",
                    "next": "No new valid input ran. Correct the validation error or change the input family."}
        return result
