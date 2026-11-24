"""Create restricted v2-only Compose and client credentials outside the project."""
import json
import os
import secrets
from pathlib import Path

DIRECTORY = Path("/etc/hackathon-v2")
DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
os.umask(0o077)
path = DIRECTORY / "langfuse.env"
if not path.exists():
    keys = {name: secrets.token_hex(32) for name in (
        "DB_PASSWORD", "CLICKHOUSE_PASSWORD", "REDIS_PASSWORD", "MINIO_PASSWORD",
        "NEXTAUTH_SECRET", "SALT", "ENCRYPTION_KEY", "UI_PASSWORD"
    )}
    keys.update(
        LANGFUSE_PROJECT_ID="countertests-v2",
        LANGFUSE_PUBLIC_KEY="pk-lf-" + secrets.token_hex(16),
        LANGFUSE_SECRET_KEY="sk-lf-" + secrets.token_hex(32),
    )
    with path.open("x") as stream:
        stream.writelines(f"{name}={value}\n" for name, value in keys.items())
client = DIRECTORY / "langfuse-client.env"
settings = path.read_text().splitlines()
with client.open("w") as stream:
    stream.writelines(line + "\n" for line in settings if line.startswith("LANGFUSE_"))
config = dict(line.split("=", 1) for line in settings)
identity = {"name": "langfuse", "credentials": [{"accessKey": "langfuse",
            "secretKey": config["MINIO_PASSWORD"]}], "actions": ["Read", "Write", "List", "Tagging", "Admin"]}
(DIRECTORY / "s3.json").write_text(json.dumps({"identities": [identity]}))
