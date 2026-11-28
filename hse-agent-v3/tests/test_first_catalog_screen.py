import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from harness.generated import ExperimentTools


class FirstCatalogScreen(unittest.TestCase):
    def test_fresh_historical_and_explicit_selection(self):
        engine = SimpleNamespace(shared=0, files=None, trace=None, context={},
                                 contract=Mock(), dispatch=Mock())
        engine.contract.describe.return_value = {"families": {"old": "", "new": "", "never_ran": ""}}
        tools = ExperimentTools(engine, {"sandbox": {}}, None, float("inf"))
        tools.catalog_only = True
        tools.dispatch("screen_families", {})
        engine.dispatch.assert_called_with("screen_families", {})
        tools.previous_coverage = [{"families": {"old": {"executed_inputs": 8},
                                                 "never_ran": {"executed_inputs": 0}}}]
        self.assertEqual(tools.context["default_first_screen_families"], ["new", "never_ran"])
        tools.dispatch("screen_families", {"seed": 7})
        engine.dispatch.assert_called_with("screen_families", {"seed": 7, "families": ["new", "never_ran"]})
        explicit = {"families": ["old"]}
        tools.dispatch("screen_families", explicit)
        engine.dispatch.assert_called_with("screen_families", explicit)
        engine.shared = 1
        tools.dispatch("screen_families", {})
        engine.dispatch.assert_called_with("screen_families", {})

    def test_model_family_and_case_names_do_not_start_a_python_helper(self):
        engine = SimpleNamespace(shared=1, files=None, trace=None, contract=Mock(), dispatch=Mock())
        engine.contract.describe.return_value = {"families": {"vertex_neighborhoods": ""}}
        engine.dispatch.return_value = {"tested": 1}
        factory = Mock(side_effect=AssertionError("unexpected Python helper"))
        tools = ExperimentTools(engine, {"sandbox": {}}, None, float("inf"), factory=factory)
        args = {"count": 1, "seed": 1, "target": "10-5"}
        error = tools.dispatch("generate_family", {**args, "source": "case-0033"})
        self.assertIn("inspect_observation", error["error"])
        engine.dispatch.assert_not_called()
        chosen = tools.dispatch("generate_family", {**args, "source": "vertex_neighborhoods"})
        self.assertEqual(chosen, {"tested": 1, "resolved_family": "vertex_neighborhoods"})
        engine.dispatch.assert_called_once_with("run_family", {**args, "family": "vertex_neighborhoods"})
