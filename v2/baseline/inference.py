"""Generate one candidate using only the problem statement and the submitted source."""
import hashlib
import json
from pathlib import Path
import time
import uuid

from ..language import Language
from ..provider import ProviderError, ResponseError
from ..roles import Agents, VALIDATOR_VERSION
from ..trace import Trace


class InferenceTrace(Trace):
    """Also retain the usage and prompt identity from the generator's own event."""

    usage = None
    prompt_sha256 = None

    def event(self, name, inputs, outputs, **kwargs):
        if kwargs.get("kind") == "generation":
            self.usage = kwargs.get("usage") or None
            messages = inputs["request"]["messages"]
            serialized = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            self.prompt_sha256 = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        super().event(name, inputs, outputs, **kwargs)


def infer(statement, submission, config, state, *, transport=None, language=Language.CPP):
    """Persist one inference before returning. Reference and execution data have no input slot."""
    run_id = uuid.uuid4().hex
    directory = Path(state) / "runs" / run_id
    directory.mkdir(mode=0o700, parents=True)
    trace = InferenceTrace(run_id, directory, {**config, "experiment": "single_llm_baseline"})
    agents = Agents(config, trace, transport=transport)
    artifacts = {"report": "report.json", "log": "events.jsonl"}
    report = {"run_id": run_id, "status": "missing_input", "hypothesis": None,
              "artifacts": artifacts, "generation_seconds": 0.0, "prompt_schema_sha256": VALIDATOR_VERSION,
              "configuration": trace.config}
    try:
        for key, filename, value in (("statement", "statement.txt", statement),
                                     ("submission", f"submission.{Language(language).value}", submission)):
            if value is not None:
                (directory / filename).write_bytes(value.encode("utf-8"))
                artifacts[key] = filename
        if statement is not None and submission is not None:
            start = time.monotonic()
            try:
                draft = agents.generate(statement, submission, previous=None, rule=None, iteration=0)
            finally:
                report["generation_seconds"] = time.monotonic() - start
            report["status"] = "no_candidate"
            if draft["input"] is not None:
                (directory / "candidate.input").write_bytes(draft["input"].encode("utf-8"))
                artifacts["candidate"] = "candidate.input"
                report.update(status="candidate_generated", hypothesis=draft["hypothesis"])
    except (ProviderError, ResponseError) as error:
        report["status"] = "provider_error" if isinstance(error, ProviderError) else "malformed_response"
        # The sanitized generation event contains the underlying response and error detail.
        report["error"] = type(error).__name__
    except KeyboardInterrupt:
        report["status"] = "interrupted"
        raise
    except Exception as error:
        report.update(status="infrastructure_error", error=type(error).__name__)
    finally:
        report.update(llm_calls=agents.call_count, usage=trace.usage, prompt_sha256=trace.prompt_sha256)
        report["trace"] = trace.finish(report["status"])
        pending = directory / "report.json.tmp"
        pending.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(directory / "report.json")
    return report
