"""Tests for data export (#13)."""

from __future__ import annotations

import csv
import io
import json
import time
from pathlib import Path

import aiosqlite
import pytest
from typer.testing import CliRunner

from context_analyzer_tool.cli import app
from context_analyzer_tool.config import CATConfig
from context_analyzer_tool.db import anomalies as db_anomalies
from context_analyzer_tool.db import events as db_events
from context_analyzer_tool.db import tasks as db_tasks
from context_analyzer_tool.db.export import (
    fetch_export_rows,
    format_rows_as_csv,
    format_rows_as_json,
)
from context_analyzer_tool.db.schema import open_db, run_migrations


@pytest.mark.asyncio
async def test_fetch_export_rows_respects_days_filter(
    db_connection: aiosqlite.Connection,
) -> None:
    now_ms = int(time.time() * 1000)
    old_ms = now_ms - (10 * 86400 * 1000)

    await db_events.insert_event(
        db_connection,
        session_id="s1",
        event_type="PostToolUse",
        timestamp_ms=old_ms,
        payload_json="{}",
    )
    await db_events.insert_event(
        db_connection,
        session_id="s1",
        event_type="PostToolUse",
        timestamp_ms=now_ms,
        payload_json="{}",
    )

    rows = await fetch_export_rows(db_connection, "events", days=7)

    assert len(rows) == 1
    assert rows[0]["timestamp_ms"] == now_ms


@pytest.mark.asyncio
async def test_fetch_export_rows_snapshots_table_alias(
    db_connection: aiosqlite.Connection,
) -> None:
    ts = int(time.time() * 1000)
    await db_events.insert_snapshot(
        db_connection,
        session_id="s1",
        timestamp_ms=ts,
        total_input_tokens=100,
        total_output_tokens=20,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        context_window_size=200_000,
        used_percentage=1.0,
        total_cost_usd=0.01,
        model_id="claude-test",
    )

    rows = await fetch_export_rows(db_connection, "snapshots")

    assert len(rows) == 1
    assert rows[0]["session_id"] == "s1"
    assert rows[0]["total_input_tokens"] == 100


def test_format_rows_as_csv_and_json() -> None:
    rows = [{"task_type": "Bash", "call_count": 2, "total_tokens": 6000}]

    csv_text = format_rows_as_csv(rows)
    parsed = list(csv.DictReader(io.StringIO(csv_text)))
    assert parsed[0]["task_type"] == "Bash"
    assert parsed[0]["total_tokens"] == "6000"

    json_text = format_rows_as_json(rows)
    assert json.loads(json_text) == rows


@pytest.mark.asyncio
async def test_export_tasks_includes_estimated_tokens(
    db_connection: aiosqlite.Connection,
) -> None:
    ts = int(time.time() * 1000)
    event_id = await db_events.insert_event(
        db_connection,
        session_id="s1",
        event_type="PostToolUse",
        timestamp_ms=ts,
        payload_json="{}",
        tool_name="Read",
    )
    await db_tasks.insert_task(
        db_connection,
        session_id="s1",
        event_id=event_id,
        task_type="Read",
        timestamp_ms=ts,
        estimated_tokens=1234,
    )

    rows = await fetch_export_rows(db_connection, "tasks")

    assert len(rows) == 1
    assert rows[0]["estimated_tokens"] == 1234


@pytest.mark.asyncio
async def test_export_anomalies_round_trip(
    db_connection: aiosqlite.Connection,
) -> None:
    ts = int(time.time() * 1000)
    await db_anomalies.insert_anomaly(
        db_connection,
        session_id="s1",
        task_type="Bash",
        token_cost=9000,
        z_score=3.5,
        cause="Large output",
        severity="high",
        suggestion="Use ripgrep",
        timestamp_ms=ts,
    )

    rows = await fetch_export_rows(db_connection, "anomalies")

    assert len(rows) == 1
    assert rows[0]["task_type"] == "Bash"
    assert rows[0]["cause"] == "Large output"


def test_cli_export_writes_csv_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _seed() -> None:
        db = await open_db(str(tmp_path / "test.db"))
        await run_migrations(db)
        ts = int(time.time() * 1000)
        await db_events.insert_event(
            db,
            session_id="s-cli",
            event_type="PostToolUse",
            timestamp_ms=ts,
            payload_json='{"tool":"Read"}',
            tool_name="Read",
        )
        await db.close()

    import asyncio

    asyncio.run(_seed())

    cfg = CATConfig()
    cfg.collector.db_path = str(tmp_path / "test.db")
    monkeypatch.setattr("context_analyzer_tool.cli.load_config", lambda: cfg)

    out_file = tmp_path / "events.csv"
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["export", "--table", "events", "--format", "csv", "--output", str(out_file)],
    )

    assert result.exit_code == 0, result.output
    assert out_file.exists()
    rows = list(csv.DictReader(out_file.open(encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["session_id"] == "s-cli"
    assert rows[0]["tool_name"] == "Read"


def test_cli_export_json_to_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _seed() -> None:
        db = await open_db(str(tmp_path / "test.db"))
        await run_migrations(db)
        ts = int(time.time() * 1000)
        await db_anomalies.insert_anomaly(
            db,
            session_id="s-json",
            task_type="Edit",
            token_cost=500,
            z_score=2.1,
            cause=None,
            severity="medium",
            suggestion=None,
            timestamp_ms=ts,
        )
        await db.close()

    import asyncio

    asyncio.run(_seed())

    cfg = CATConfig()
    cfg.collector.db_path = str(tmp_path / "test.db")
    monkeypatch.setattr("context_analyzer_tool.cli.load_config", lambda: cfg)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["export", "--table", "anomalies", "--format", "json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert len(payload) == 1
    assert payload[0]["session_id"] == "s-json"
    assert payload[0]["task_type"] == "Edit"
