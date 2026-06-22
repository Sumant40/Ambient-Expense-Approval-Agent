"""Run agents-cli local metrics without requiring real Google credentials."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path


def main() -> None:
    credentials = {
        "type": "authorized_user",
        "client_id": "local-groq-eval",
        "client_secret": "local-groq-eval",
        "refresh_token": "local-groq-eval",
        "quota_project_id": "local-groq-eval",
    }
    with tempfile.TemporaryDirectory(prefix="groq-eval-") as temp_dir:
        credentials_path = Path(temp_dir) / "application_default_credentials.json"
        credentials_path.write_text(json.dumps(credentials), encoding="utf-8")
        env = os.environ.copy()
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(credentials_path)
        env["GOOGLE_CLOUD_PROJECT"] = "local-groq-eval"
        subprocess.run(
            [
                "agents-cli",
                "eval",
                "grade",
                "--traces",
                "artifacts/traces/generated_traces.json",
                "--config",
                "tests/eval/eval_config.yaml",
                "--project",
                "local-groq-eval",
            ],
            check=True,
            env=env,
        )


if __name__ == "__main__":
    main()
