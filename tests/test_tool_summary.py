"""Tests for per-tool-type token aggregation (#7)."""

from __future__ import annotations

import time

import aiosqlite
import pytest
from httpx import AsyncClient

from context_analyzer_tool.db import events as db_events
from context_analyzer_tool.db import tasks as db_tasks


async def _insert_task_with_tokens(
    db: aiosqlite.Connection,
    *,
    session_id: str,
    task_type: str,
    estimated_tokens: int | None,
) -> None:
    ts = int(time.time() * 1000)
    event_id = await db_events.insert_event(
        db,
        session_id=session_id,
        event_type="PostToolUse",
        timestamp_ms=ts,
        payload_json="{}",
        tool_name=task_type,
    )
    await db_tasks.insert_task(
        db,
        session_id=session_id,
        event_id=event_id,
        task_type=task_type,
        timestamp_ms=ts,
        estimated_tokens=estimated_tokens,
    )


@pytest.mark.asyncio
async def test_get_tool_type_summary_aggregates_and_ranks(
    db_connection: aiosqlite.Connection,
) -> None:
    await _insert_task_with_tokens(
        db_connection, session_id="s1", task_type="Bash", estimated_tokens=4500
    )
    await _insert_task_with_tokens(
        db_connection, session_id="s1", task_type="Bash", estimated_tokens=1500
    )
    await _insert_task_with_tokens(
        db_connection, session_id="s1", task_type="Read", estimated_tokens=3000
    )
    await _insert_task_with_tokens(
        db_connection, session_id="s1", task_type="Edit", estimated_tokens=500
    )
    await _insert_task_with_tokens(
        db_connection, session_id="s1", task_type="Edit", estimated_tokens=None
    )

    rows = await db_tasks.get_tool_type_summary(db_connection)

    assert len(rows) == 3
    assert rows[0]["task_type"] == "Bash"
    assert rows[0]["call_count"] == 2
    assert rows[0]["total_tokens"] == 6000
    assert rows[1]["task_type"] == "Read"
    assert rows[2]["task_type"] == "Edit"
    assert rows[2]["call_count"] == 1


@pytest.mark.asyncio
async def test_get_tool_type_summary_session_filter(
    db_connection: aiosqlite.Connection,
) -> None:
    await _insert_task_with_tokens(
        db_connection, session_id="s1", task_type="Bash", estimated_tokens=1000
    )
    await _insert_task_with_tokens(
        db_connection, session_id="s2", task_type="Read", estimated_tokens=9000
    )

    rows = await db_tasks.get_tool_type_summary(db_connection, session_id="s2")

    assert len(rows) == 1
    assert rows[0]["task_type"] == "Read"
    assert rows[0]["total_tokens"] == 9000


@pytest.mark.asyncio
async def test_api_tool_summary(
    app_client: AsyncClient,
    db_connection: aiosqlite.Connection,
) -> None:
    """GET /api/tool-summary returns ranked tool aggregates."""
    await _insert_task_with_tokens(
        db_connection, session_id="s-api", task_type="Bash", estimated_tokens=4500
    )
    await _insert_task_with_tokens(
        db_connection, session_id="s-api", task_type="Read", estimated_tokens=3000
    )

    resp = await app_client.get("/api/tool-summary")

    assert resp.status_code == 200
    body = resp.json()
    assert body["total_tokens"] == 7500
    assert len(body["tools"]) == 2
    assert body["tools"][0]["task_type"] == "Bash"
    assert body["tools"][0]["total_tokens"] == 4500
