from __future__ import annotations

import subprocess
from pathlib import Path

from healthcheck import _is_sensitive_tracked_path


ROOT = Path(__file__).resolve().parents[1]


def test_gitignore_blocks_runtime_data_and_secrets() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")

    required_patterns = [
        ".env",
        ".env.*",
        "!.env.example",
        "*.db",
        "*.sqlite",
        "*.sqlite3",
        "storage/",
        "logs/",
        "*.docx",
        "*.xlsx",
        "*.pem",
        "*.key",
    ]

    for pattern in required_patterns:
        assert pattern in gitignore


def test_env_example_does_not_contain_real_token_shape() -> None:
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "TELEGRAM_BOT_TOKEN=" in env_example
    for line in env_example.splitlines():
        if line.startswith("TELEGRAM_BOT_TOKEN="):
            assert ":" not in line.split("=", 1)[1]


def test_git_index_does_not_track_runtime_or_secret_files() -> None:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    tracked = [item.decode("utf-8") for item in result.stdout.split(b"\0") if item]

    assert [path for path in tracked if _is_sensitive_tracked_path(path)] == []
