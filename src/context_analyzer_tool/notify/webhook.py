"""Webhook notification module for context-analyzer-tool (Phase 3).

Sends anomaly alerts to external services (Slack, Discord, custom
webhooks) via HTTP POST. Delivery errors are logged as warnings and
async cancellation propagates.
"""

from __future__ import annotations

import datetime
import logging
from asyncio import sleep
from email.utils import parsedate_to_datetime
from typing import Any, cast

import httpx

logger = logging.getLogger("context_analyzer_tool.notify.webhook")

# ---------------------------------------------------------------------------
# Payload formatters
# ---------------------------------------------------------------------------


def format_slack_payload(
    task_type: str,
    token_delta: int,
    z_score: float,
    session_id: str,
    cause: str | None,
    severity: str | None,
    suggestion: str | None,
) -> dict[str, Any]:
    """Build a Slack Block Kit payload for an anomaly alert.

    Returns a dict ready to be serialised as JSON and POSTed to a Slack
    Incoming Webhook URL.

    Parameters
    ----------
    task_type:
        The tool/task type that triggered the anomaly (e.g. "Bash").
    token_delta:
        The token cost that triggered the anomaly.
    z_score:
        The computed z-score for the anomaly.
    session_id:
        The session where the anomaly occurred.
    cause:
        Root-cause explanation from the classifier (may be ``None``).
    severity:
        Severity level from the classifier (may be ``None``).
    suggestion:
        Actionable suggestion from the classifier (may be ``None``).

    Returns
    -------
    dict[str, Any]
        Slack-compatible JSON payload.
    """
    tokens_fmt = f"{token_delta:,}"
    z_fmt = f"{z_score:.1f}"
    severity_display = severity or "unknown"

    # Fallback text (shown in notifications / non-Block Kit clients)
    fallback_text = (
        f"\u26a0 context-analyzer-tool: {task_type} used {tokens_fmt} tokens "
        f"({z_fmt}\u03c3)"
    )

    # Build section fields
    fields: list[dict[str, str]] = [
        {"type": "mrkdwn", "text": f"*Tool:* {task_type}"},
        {"type": "mrkdwn", "text": f"*Tokens:* {tokens_fmt}"},
        {"type": "mrkdwn", "text": f"*Z-Score:* {z_fmt}"},
        {"type": "mrkdwn", "text": f"*Severity:* {severity_display}"},
    ]

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "\u26a0 Token Spike Detected",
            },
        },
        {
            "type": "section",
            "fields": fields,
        },
    ]

    # Optional cause / suggestion block
    detail_parts: list[str] = []
    if cause is not None:
        detail_parts.append(f"*Cause:* {cause}")
    if suggestion is not None:
        detail_parts.append(f"*Suggestion:* {suggestion}")

    if detail_parts:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "\n".join(detail_parts),
                },
            }
        )

    # Context block with session id
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Session: `{session_id}`",
                },
            ],
        }
    )

    return {
        "text": fallback_text,
        "blocks": blocks,
    }


def format_generic_payload(
    task_type: str,
    token_delta: int,
    z_score: float,
    session_id: str,
    cause: str | None,
    severity: str | None,
    suggestion: str | None,
) -> dict[str, Any]:
    """Build a generic JSON payload for Discord or custom webhooks.

    Returns a flat dict suitable for any service that accepts a JSON POST.

    Parameters
    ----------
    task_type:
        The tool/task type that triggered the anomaly.
    token_delta:
        The token cost that triggered the anomaly.
    z_score:
        The computed z-score for the anomaly.
    session_id:
        The session where the anomaly occurred.
    cause:
        Root-cause explanation from the classifier (may be ``None``).
    severity:
        Severity level from the classifier (may be ``None``).
    suggestion:
        Actionable suggestion from the classifier (may be ``None``).

    Returns
    -------
    dict[str, Any]
        Simple JSON payload.
    """
    return {
        "event": "token_anomaly",
        "task_type": task_type,
        "token_delta": token_delta,
        "z_score": z_score,
        "session_id": session_id,
        "cause": cause,
        "severity": severity,
        "suggestion": suggestion,
        "timestamp_iso": datetime.datetime.now(datetime.UTC).isoformat(),
    }


# ---------------------------------------------------------------------------
# HTTP sender
# ---------------------------------------------------------------------------


_MAX_ATTEMPTS = 3
_MAX_RETRY_DELAY = 30


def _retry_after(response: httpx.Response) -> float:
    value = response.headers.get("Retry-After")
    if not value:
        return 0
    try:
        return int(value)
    except ValueError:
        try:
            deadline = cast(datetime.datetime, parsedate_to_datetime(value))
        except (TypeError, ValueError, OverflowError):
            return 0
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=datetime.UTC)
        return (deadline - datetime.datetime.now(datetime.UTC)).total_seconds()


async def send_webhook(
    url: str,
    payload: dict[str, Any],
    timeout: float = 5.0,
) -> bool:
    """POST a JSON notification with a bounded retry for transient failures.

    A 2xx response succeeds. Timeouts, 429 and 5xx responses are retryable.
    A rate-limit delay beyond the inline retry budget ends delivery for this alert.
    Other delivery errors return False. Cancellation propagates.
    """
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            for attempt in range(1, _MAX_ATTEMPTS + 1):
                retry_after = 0.0
                try:
                    response = await client.post(url, json=payload)
                except httpx.TimeoutException:
                    reason = "request timed out"
                else:
                    status = response.status_code
                    if response.is_success:
                        logger.debug("Webhook delivered (status %d)", status)
                        return True
                    reason = f"HTTP {status}"
                    if status == 429:
                        retry_after = _retry_after(response)
                    elif not 500 <= status < 600:
                        logger.warning("Webhook delivery failed (%s)", reason)
                        return False

                if attempt == _MAX_ATTEMPTS:
                    logger.warning(
                        "Webhook delivery failed after %d attempts (%s)", attempt, reason
                    )
                    return False

                delay = max(2 ** (attempt - 1), retry_after)
                if delay > _MAX_RETRY_DELAY:
                    logger.warning(
                        "Webhook delivery stopped: Retry-After exceeds %ds", _MAX_RETRY_DELAY
                    )
                    return False

                logger.warning(
                    "Webhook attempt %d/%d failed (%s), retrying in %gs",
                    attempt,
                    _MAX_ATTEMPTS,
                    reason,
                    delay,
                )
                await sleep(delay)
    except httpx.HTTPError:
        logger.warning("Webhook delivery failed because of an HTTP client error")
    except Exception:
        logger.warning("Unexpected error sending webhook")
    return False


# ---------------------------------------------------------------------------
# Convenience entry point
# ---------------------------------------------------------------------------


async def notify_webhook(
    url: str,
    task_type: str,
    token_delta: int,
    z_score: float,
    session_id: str,
    cause: str | None,
    severity: str | None,
    suggestion: str | None,
) -> bool:
    """Format and send a webhook notification.

    Auto-detects whether the URL is a Slack webhook (by checking if
    ``"slack"`` appears in the URL) and uses the appropriate payload
    format.

    Parameters
    ----------
    url:
        The webhook endpoint URL.
    task_type:
        The tool/task type that triggered the anomaly.
    token_delta:
        The token cost that triggered the anomaly.
    z_score:
        The computed z-score for the anomaly.
    session_id:
        The session where the anomaly occurred.
    cause:
        Root-cause explanation from the classifier (may be ``None``).
    severity:
        Severity level from the classifier (may be ``None``).
    suggestion:
        Actionable suggestion from the classifier (may be ``None``).

    Returns
    -------
    bool
        ``True`` if the webhook was delivered successfully.
    """
    try:
        if "slack" in url.lower():
            payload = format_slack_payload(
                task_type=task_type,
                token_delta=token_delta,
                z_score=z_score,
                session_id=session_id,
                cause=cause,
                severity=severity,
                suggestion=suggestion,
            )
        else:
            payload = format_generic_payload(
                task_type=task_type,
                token_delta=token_delta,
                z_score=z_score,
                session_id=session_id,
                cause=cause,
                severity=severity,
                suggestion=suggestion,
            )
        return await send_webhook(url, payload)
    except Exception:
        logger.warning("Unexpected error preparing webhook notification")
        return False
