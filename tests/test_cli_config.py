"""Tests for the `config show` CLI command (#4)."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from context_analyzer_tool.cli import app
from context_analyzer_tool.config import config_to_toml, load_config, load_default_config

runner = CliRunner()


def test_config_show_table_default(monkeypatch) -> None:
    """`config show` prints the config path and effective values."""
    with runner.isolated_filesystem():
        cfg_dir = Path("cfg")
        cfg_dir.mkdir()
        monkeypatch.setenv("CAT_CONFIG_DIR", str(cfg_dir))

        result = runner.invoke(app, ["config", "show"])

    assert result.exit_code == 0, result.output
    assert "Config file:" in result.output
    assert "config.toml" in result.output
    assert "Effective Configuration" in result.output
    assert "7821" in result.output


def test_config_show_toml_format(monkeypatch) -> None:
    with runner.isolated_filesystem():
        cfg_dir = Path("cfg")
        cfg_dir.mkdir()
        monkeypatch.setenv("CAT_CONFIG_DIR", str(cfg_dir))

        result = runner.invoke(app, ["config", "show", "--format", "toml"])

    assert result.exit_code == 0, result.output
    assert "[collector]" in result.output
    assert "port = 7821" in result.output


def test_config_show_highlights_env_override(monkeypatch) -> None:
    with runner.isolated_filesystem():
        cfg_dir = Path("cfg")
        cfg_dir.mkdir()
        monkeypatch.setenv("CAT_CONFIG_DIR", str(cfg_dir))
        monkeypatch.setenv("CAT_COLLECTOR_PORT", "9001")

        result = runner.invoke(app, ["config", "show"])

    assert result.exit_code == 0, result.output
    assert "9001" in result.output
    assert "override" in result.output


def test_config_show_reads_custom_file(tmp_path: Path) -> None:
    toml_file = tmp_path / "custom.toml"
    toml_file.write_text(
        "[collector]\nhost = \"10.0.0.1\"\nport = 8080\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["config", "show", "--config", str(toml_file)])

    assert result.exit_code == 0, result.output
    assert "custom.toml" in result.output
    assert "10.0.0.1" in result.output
    assert "8080" in result.output


def test_config_to_toml_round_trip_defaults() -> None:
    cfg = load_default_config()
    rendered = config_to_toml(cfg)
    assert "[collector]" in rendered
    assert 'host = "127.0.0.1"' in rendered

    reloaded = load_config(Path("/nonexistent/config.toml"))
    # load_config on missing file returns defaults; compare key fields
    assert reloaded.collector.host == cfg.collector.host
