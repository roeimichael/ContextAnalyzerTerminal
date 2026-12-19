"""CLI checks with temporary settings and an offline collector."""

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from context_analyzer_tool.cli import app

runner = CliRunner()


def test_install_and_uninstall_preserve_other_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / ".context-analyzer-tool"
    monkeypatch.setenv("CAT_CONFIG_DIR", str(config))
    hooks = config / "hooks"
    settings = tmp_path / "settings.json"
    other = {"matcher": "Edit", "hooks": [{"type": "command", "command": "other"}]}
    original = {"theme": "dark", "hooks": {"PostToolUse": [other]}}
    settings.write_text(json.dumps(original), encoding="utf-8")
    args = ["--claude-settings", str(settings)]

    with patch("httpx.Client.get", side_effect=httpx.ConnectError("offline")):
        result = runner.invoke(app, ["install", *args, "--hooks-dir", str(hooks)])
    assert result.exit_code == 0, result.output
    assert (hooks / "post_tool_use.py").is_file()
    assert (hooks / "statusline.py").is_file()
    installed = json.loads(settings.read_text(encoding="utf-8"))
    assert (hooks / "statusline.py").as_posix() in installed["statusLine"]["command"]
    entries = installed["hooks"]["PostToolUse"]
    assert other in entries
    assert any(
        (hooks / "post_tool_use.py").as_posix() in e["hooks"][0]["command"] for e in entries
    )

    result = runner.invoke(app, ["uninstall", *args, "--remove-hooks"])
    assert result.exit_code == 0, result.output
    assert json.loads(settings.read_text(encoding="utf-8")) == original
    assert not hooks.exists()


@pytest.mark.parametrize(
    ("command", "payload", "expected"),
    [
        ("status", {"active_sessions": [{"session_id": "abc123"}]}, "abc123"),
        ("health", {"status": "ok", "uptime_seconds": 125}, "2m 5s"),
    ],
)
def test_collector_commands(
    command: str,
    payload: dict[str, object],
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CAT_COLLECTOR_HOST", "127.0.0.1")
    url = f"http://127.0.0.1:8999/api/{command}"
    response = httpx.Response(200, json=payload, request=httpx.Request("GET", url))
    with patch("httpx.Client.get", return_value=response) as get:
        result = runner.invoke(app, [command, "--port", "8999"])
    assert result.exit_code == 0, result.output
    get.assert_called_once_with(url)
    assert expected in result.output
