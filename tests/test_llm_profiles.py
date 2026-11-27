import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from v2.config import check_config
from v2.cli import SHIPPED_PROFILE, add_profile_arguments, load_profile


class LaunchProfileTests(unittest.TestCase):
    def test_default_old_config_and_explicit_override(self):
        parser = argparse.ArgumentParser()
        add_profile_arguments(parser)
        shipped = json.loads(SHIPPED_PROFILE.read_bytes())
        with tempfile.TemporaryDirectory() as folder, patch("v2.cli.load_provider_key") as load_key:
            default = load_profile(parser.parse_args([]))
            self.assertEqual(default, check_config(shipped))
            self.assertEqual((default["provider"], default["model"]), ("openrouter", "qwen/qwen3-coder-next"))
            old = {**shipped, "model": "qwen/qwen3.6-27b", "repairs": {**shipped["repairs"], "input": 0}}
            old["knowledge"] = {"retrieval_mode": "tags_only"}
            path = Path(folder) / "old.json"
            path.write_text(json.dumps(old))
            self.assertEqual(load_profile(parser.parse_args(["--config", str(path)])), check_config(old))
            override = load_profile(parser.parse_args(["--llm", "openrouter-coder-next", "--config", str(path)]))
            self.assertEqual(override, {**check_config(old), "model": default["model"]})
            self.assertEqual([call.args for call in load_key.call_args_list], [("openrouter",)] * 3)

    def test_unsupported_pair_fails_before_key_loading(self):
        parser = argparse.ArgumentParser()
        add_profile_arguments(parser)
        with tempfile.TemporaryDirectory() as folder, patch("v2.cli.load_provider_key") as load_key:
            path = Path(folder) / "invalid.json"
            config = json.loads(SHIPPED_PROFILE.read_bytes())
            path.write_text(json.dumps({**config, "model": "unknown"}))
            with self.assertRaisesRegex(ValueError, "provider and model"):
                load_profile(parser.parse_args(["--config", str(path)]))
            load_key.assert_not_called()
