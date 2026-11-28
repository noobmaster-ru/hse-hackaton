from dataclasses import dataclass

from harness.runtime.config import ROOT, configuration
from harness.runtime.limits import limit

ROLES = ("reference", "submission")


@dataclass
class Task:
    problem_id: str
    submission_id: str
    statement: bytes
    sources: dict
    languages: dict
    limits: dict

    @classmethod
    def load(cls, args, settings):
        if args.problem:
            if any((args.statement, args.reference, args.submission)):
                raise ValueError("choose either --problem or three explicit files")
            statement = args.problem / "statement.md"
            paths = {}
            for role in ROLES:
                files = list(args.problem.glob(role + ".*"))
                if len(files) != 1:
                    raise ValueError("expected exactly one " + role + " file")
                paths[role] = files[0]
        else:
            if not all((args.statement, args.reference, args.submission)):
                raise ValueError("expected --statement, --submission and --reference")
            statement = args.statement
            paths = {role: getattr(args, role) for role in ROLES}
        languages = {role: path.suffix[1:] for role, path in paths.items()}
        if set(languages.values()) - {"py", "cpp"}:
            raise ValueError("expected .py or .cpp for each program")
        raw = statement.read_bytes()
        text = raw.decode("utf-8")
        sources = {role: p.read_bytes() for role, p in paths.items()}
        for source in sources.values():
            source.decode("utf-8")
        limits = {"cpu": limit(text, "cpu", settings["default_time_limit_seconds"]),
                  "memory": limit(text, "memory", settings["default_memory_limit_mib"] * 2**20)}
        return cls(args.problem_id or statement.resolve().parent.name,
                   args.submission_id or paths["submission"].stem, raw, sources, languages, limits)
