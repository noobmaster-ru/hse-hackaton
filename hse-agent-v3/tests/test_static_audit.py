"""Regression guards on shipped search code, configuration and model-readable text."""
import ast
import re
import unittest

from harness.runtime.config import ROOT


RETIRED = re.compile(
    r"\b(?:KNOWN_STATEMENTS|CONTRACTS|contract_for|contract_id|CATALOG_TOOLS|catalog_only|catalog_tasks|"
    r"untested_catalog_families|default_first_screen_families|prior_coverage|previous_coverage|COHORT|"
    r"cover_catalog|semantic_sweeps|scale_controls|revalidate_revision|GeneratedContract|register_contract|"
    r"load_skill|screen_families|On known problems)\b|"
    r"--(?:catalog-tasks|previous-run)\b"
)
HASH_LITERAL = re.compile(r"(?<![a-zA-Z0-9])[a-fA-F0-9]{64}(?![a-zA-Z0-9])")
IDENTIFIERS = {"problem_id", "task_id", "pid", "submission_id", "sid", "target", "digest",
               "statement_sha256", "source_sha256", "statement_hash", "source_hash"}
REMOVED_MODULES = {"arithmetic", "constructive", "fibonacci", "geometry", "graphs", "optimization"}
SMOKE = ROOT / "harness/smoke.py"


def production_files():
    files = {ROOT / "config.json", ROOT / "run-harness.sh", ROOT / "harness_cli.py"}
    for name in ("harness", "acceptance", "sandbox"):
        for file in (ROOT / name).rglob("*"):
            if file.is_file() and "__pycache__" not in file.parts:
                files.add(file)
    return sorted(files)


def opaque_key(node):
    if isinstance(node, ast.Name):
        return node.id in IDENTIFIERS
    if isinstance(node, ast.Attribute):
        return node.attr in IDENTIFIERS
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value in IDENTIFIERS
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("int", "str"):
        return len(node.args) == 1 and opaque_key(node.args[0])
    return False


def fixed_values(node):
    """Collect literal strings and integers used to select a route."""
    if isinstance(node, ast.Constant):
        return {node.value} if type(node.value) in (str, int) else set()
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return {n.value for n in node.elts if isinstance(n, ast.Constant) and type(n.value) in (str, int)}
    return set()


class StaticAudit(unittest.TestCase):
    def test_active_files_and_model_profile_have_no_retired_entry_points_or_pinned_data(self):
        fixtures = [p for p in (ROOT / "tests/fixtures").iterdir() if p.is_file()]
        for path in [*production_files(), *fixtures]:
            with self.subTest(file=path.relative_to(ROOT)):
                source = path.read_text()
                self.assertNotRegex(str(path.relative_to(ROOT)) + "\n" + source, RETIRED)
                if path == ROOT / "sandbox/Dockerfile":
                    # Content-addressing the base image is a reproducibility control.
                    source = re.sub(r"(?m)^FROM [^\s@]+@sha256:[a-f0-9]{64}$", "", source)
                self.assertNotRegex(source, HASH_LITERAL)
                self.assertFalse(path.parent == ROOT / "harness/families" and path.stem in REMOVED_MODULES)
                if path not in (SMOKE, ROOT / "tests/fixtures/transport.py"):
                    self.assertNotRegex(source, r"\b(?:observe_pair|submit_sum)\b")
                    self.assertNotRegex(source, r"(?i)\b(?:expected_inputs|expected_outputs|known_inputs|known_outputs)\b")

    def test_no_search_import_from_test_fixtures_or_subject_modules(self):
        for path in production_files():
            if path.suffix != ".py":
                continue
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = node.module or ""
                    names = [base, *(base + "." + alias.name for alias in node.names)]
                else:
                    continue
                for name in names:
                    parts = name.split(".")
                    with self.subTest(file=path.relative_to(ROOT), line=node.lineno, imported=name):
                        self.assertTrue({"tests", "fixtures", "families", "prior"}.isdisjoint(parts))
                        self.assertFalse(parts[-1] in REMOVED_MODULES)

    def test_no_comparisons_or_match_cases_route_by_constant_task_identity(self):
        for path in production_files():
            if path.suffix != ".py":
                continue
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Match) and opaque_key(node.subject):
                    self.assertFalse(any(isinstance(pattern, ast.MatchValue)
                                         for arm in node.cases for pattern in ast.walk(arm.pattern)),
                                     f"fixed identity pattern at {path}:{node.lineno}")
                if not isinstance(node, ast.Compare):
                    continue
                left = node.left
                for op, right in zip(node.ops, node.comparators):
                    for key, value in ((left, right), (right, left)):
                        if opaque_key(key) and fixed_values(value):
                            # The reserved reference directory must never collide with a submission artifact.
                            role_filter = (path == ROOT / "harness/engine.py" and isinstance(op, ast.Eq)
                                           and isinstance(key, ast.Name) and key.id == "sid"
                                           and isinstance(value, ast.Constant) and value.value == "reference")
                            self.assertTrue(role_filter, f"literal identity comparison at {path}:{node.lineno}")
                    left = right

    def test_literal_maps_are_not_indexed_by_task_identity(self):
        for path in production_files():
            if path.suffix != ".py":
                continue
            tree = ast.parse(path.read_bytes())
            tables = {target.id for assign in ast.walk(tree) if isinstance(assign, ast.Assign)
                      and isinstance(assign.value, ast.Dict) and any(fixed_values(k) for k in assign.value.keys)
                      for target in assign.targets if isinstance(target, ast.Name)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Subscript):
                    table, key = node.value, node.slice
                elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "get" and node.args):
                    table, key = node.func.value, node.args[0]
                else:
                    continue
                if opaque_key(key):
                    literal = (isinstance(table, ast.Dict) and any(fixed_values(k) for k in table.keys)
                               or isinstance(table, ast.Name) and table.id in tables)
                    self.assertFalse(literal, f"identity selects from a literal table at {path}:{node.lineno}")

    def test_only_the_explicit_smoke_cli_requests_the_synthetic_exercise(self):
        tree = ast.parse((ROOT / "harness/batch.py").read_bytes())
        calls = {node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "smoke"}
        guarded = {child for node in ast.walk(tree) if isinstance(node, ast.If)
                   and isinstance(node.test, ast.Attribute) and node.test.attr == "smoke"
                   and isinstance(node.test.value, ast.Name) and node.test.value.id == "args"
                   for statement in node.body for child in ast.walk(statement)}
        self.assertTrue(calls)
        self.assertTrue(calls.issubset(guarded))
