"""Check the pinned Docker validator ABI and reachability before the live run."""

import argparse
import hashlib
import json
import os
import ssl
from datetime import datetime, timezone
from pathlib import Path

from v2.provider import TunnelConnection
from v2.sandbox import Sandbox


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("image")
    parser.add_argument("source_manifest", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    hashes = json.loads(args.source_manifest.read_bytes())
    for name, sha in hashes.items():
        if hashlib.sha256((args.project / name).read_bytes()).hexdigest() != sha:
            raise ValueError(f"source mismatch: {name}")
    config = json.loads((args.project / "profile.json").read_bytes())
    config["sandbox"]["image"] = args.image
    sandbox = Sandbox(config)
    image_id = sandbox.validator_runtime_id()
    input_module = "def validate_input(stdin):\n    return None if stdin == b'1' else 'Expected one.'\n"
    output_module = "def validate(stdin, stdout):\n    return None if stdout == b'2' else 'Expected two.'\n"
    checks = {
        "one_argument_input": sandbox.validate_input(input_module, b"1"),
        "input_rule_reject": sandbox.validate_input(input_module, b"2"),
        "two_argument_output": sandbox.validate(output_module, b"1", b"2"),
    }
    statuses = {key: result["status"] for key, result in checks.items()}
    if statuses != {"one_argument_input": "accept", "input_rule_reject": "reject", "two_argument_output": "accept"}:
        raise RuntimeError(f"unexpected validator ABI result: {statuses}")
    expected_phases = ["validator_input", "validator_input", "validator"]
    if [result["observation"]["phase"] for result in checks.values()] != expected_phases:
        raise RuntimeError("runtime phase mismatch")
    client = TunnelConnection("openrouter.ai", timeout=15, context=ssl.create_default_context())
    try:
        client.request("GET", "/api/v1/key", headers={"Authorization": "Bearer " + os.environ["OPENROUTER_API_KEY"]})
        response = client.getresponse()
        auth_status = response.status
        response.close()
    finally:
        client.close()
    result = {
        "time_utc": datetime.now(timezone.utc).isoformat(),
        "source_files_checked": len(hashes), "image_id": image_id,
        "checks": checks, "provider_key_metadata_http_status": auth_status,
    }
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if auth_status != 200:
        raise RuntimeError(f"OpenRouter authenticated metadata request returned HTTP {auth_status}")
    print(f"Source files verified: {len(hashes)}. ABI probes passed. Provider metadata HTTP {auth_status}.")


if __name__ == "__main__":
    main()
