"""Live two-turn native tool protocol check on a synthetic math exercise."""
import secrets
from harness.agent import run_agent
from harness.tools.experiments import function


class Smoke:
    def __init__(self, files, trace):
        self.files, self.trace = files, trace
        self.ticket = secrets.token_hex(8)
        self.issued = False
        self.complete = False
        self.context = {"exercise": "Tool protocol smoke. First call observe_pair. In a subsequent model turn, "
                        "call submit_sum using the two returned integers and the exact returned ticket. "
                        "Those are the only two required actions."}
        self.tools = [
            function("observe_pair", "Get the two integers and their ticket.", {}, []),
            function("submit_sum", "Confirm the observation by returning its ticket and the sum of the two integers.",
                 {"ticket": {"type": "string"}, "value": {"type": "integer"}}, ["ticket", "value"])]

    def feedback(self):
        return {"state": {"pending_count": 0}}

    def dispatch(self, name, args):
        if name == "observe_pair":
            self.issued = True
            return {"a": 19, "b": 23, "ticket": self.ticket}
        if name == "submit_sum" and self.issued and args == {"ticket": self.ticket, "value": 42}:
            self.complete = True
            return {"confirmed": True}
        return {"error": "observe_pair then submit_sum with its ticket and sum"}


def smoke(files, trace, config, provider=None):
    engine = Smoke(files, trace)
    result = run_agent(engine, max_calls=5, model_config=config["model"], provider=provider)
    return {"status": "verified" if engine.complete else "error", "agent": result}
