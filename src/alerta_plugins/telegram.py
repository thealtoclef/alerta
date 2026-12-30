"""Telegram notification plugin for Alerta.

The bundled alerta-telegram plugin only implements post_receive. This plugin
also sends status transitions (ack, close, expired, etc.) so resolved alerts
reach operators through the same channel. Housekeeping expiry is skipped when
the alert was already closed to avoid duplicate resolved notifications.
"""

from __future__ import annotations

import html
import logging
from typing import Any

import requests
from alerta.plugins import PluginBase

LOG = logging.getLogger("alerta.plugins.telegram")

DEFAULT_API_BASE = "https://api.telegram.org"
DEFAULT_TIMEOUT = 10.0
MAX_MESSAGE_LENGTH = 4000
RESOLVED_STATUSES = {"closed", "expired"}


def _setting(key: str, default: Any, config: Any) -> Any:
    config_values = config if isinstance(config, dict) or hasattr(config, "get") else {}
    return PluginBase.get_config(key, default=default, config=config_values)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in str(value).split(",") if item.strip()]


def _severity(alert: Any) -> str:
    return str(getattr(alert, "severity", "") or "").strip().lower()


def _should_skip_post_receive(alert: Any, config: Any) -> bool:
    severity = _severity(alert)
    disabled = {item.lower() for item in _as_list(_setting("TELEGRAM_DISABLE_NOTIFICATION_SEVERITY", [], config))}
    if severity and severity in disabled:
        return True

    previous = str(getattr(alert, "previous_severity", "") or "").strip().lower()
    return severity in {"ok", "normal", "cleared", "none"} and previous in disabled


def _notification_disabled_for_severity(severity: str, config: Any) -> bool:
    sound_severities = {item.lower() for item in _as_list(_setting("TELEGRAM_SOUND_NOTIFICATION_SEVERITY", [], config))}
    if not sound_severities:
        return False
    return severity.lower() not in sound_severities


def _notification_disabled(alert: Any, config: Any) -> bool:
    return _notification_disabled_for_severity(_severity(alert), config)


def _format_message(alert: Any, status: str, text: str, config: Any) -> str:
    severity = _severity(alert).capitalize()
    environment = str(getattr(alert, "environment", "") or "")
    event = str(getattr(alert, "event", "") or "")
    resource = str(getattr(alert, "resource", "") or "")
    status_label = str(status or "").strip().capitalize()

    title = f"[{status_label}] {environment} {severity}".strip()
    lines = [
        f"<b>{html.escape(title)}</b>",
        f"{html.escape(event)} on <code>{html.escape(resource)}</code>",
    ]
    body = str(text or getattr(alert, "text", "") or "").strip()
    if body:
        lines.extend(["", html.escape(body)])

    dashboard_url = str(_setting("DASHBOARD_URL", "", config) or "").rstrip("/")
    alert_id = str(getattr(alert, "id", "") or "")
    if dashboard_url and alert_id:
        lines.extend(["", f'<a href="{html.escape(dashboard_url)}/#/alert/{html.escape(alert_id)}">Open in Alerta</a>'])

    message = "\n".join(lines)
    if len(message) > MAX_MESSAGE_LENGTH:
        message = message[: MAX_MESSAGE_LENGTH - 20] + "\n...[truncated]"
    return message


def _should_skip_status_change(alert: Any, status: str) -> bool:
    new_status = str(status or "").strip().lower()
    previous_status = str(getattr(alert, "status", "") or "").strip().lower()
    return new_status == "expired" and previous_status == "closed"


def _build_keyboard(alert: Any, status: str, config: Any) -> dict[str, Any] | None:
    webhook_url = str(_setting("TELEGRAM_WEBHOOK_URL", "", config) or "")
    alert_id = str(getattr(alert, "id", "") or "")
    if not webhook_url or not alert_id or str(status).strip().lower() in RESOLVED_STATUSES:
        return None
    return {
        "inline_keyboard": [
            [
                {"text": "ack", "callback_data": f"/ack {alert_id}"},
                {"text": "close", "callback_data": f"/close {alert_id}"},
                {"text": "blackout", "callback_data": f"/blackout {alert_id}"},
            ]
        ]
    }


def _runtime_config() -> Any:
    try:
        from flask import current_app

        return current_app.config
    except Exception:
        return {}


def _format_finding(payload: dict[str, Any], alert: Any | None, config: Any) -> str:
    title = str(payload.get("title") or "RunLore finding").strip()
    lines = [f"<b>{html.escape(f'[RunLore] {title}')}</b>"]

    alert_name = str(payload.get("alert_name") or getattr(alert, "event", "") or "").strip()
    resource = str(payload.get("resource") or getattr(alert, "resource", "") or "").strip()
    if alert_name and resource:
        lines.append(f"{html.escape(alert_name)} on <code>{html.escape(resource)}</code>")
    elif alert_name or resource:
        lines.append(html.escape(alert_name or resource))

    meta: list[str] = []
    confidence = payload.get("confidence")
    if confidence is not None:
        try:
            meta.append(f"confidence: {float(confidence):.2f}")
        except (TypeError, ValueError):
            meta.append(f"confidence: {confidence}")
    for key in ("verdict", "severity", "occurrences"):
        value = payload.get(key)
        if value not in (None, ""):
            meta.append(f"{key}: {value}")
    if meta:
        lines.append(html.escape(" · ".join(meta)))

    body = str(payload.get("text") or "").strip()
    if body:
        lines.extend(["", html.escape(body)])

    curated_url = str(payload.get("curated_url") or "").strip()
    if curated_url:
        lines.extend(["", f'Knowledge base: <a href="{html.escape(curated_url, quote=True)}">Knowledge base</a>'])

    dashboard_url = str(_setting("DASHBOARD_URL", "", config) or "").rstrip("/")
    alert_id = str(getattr(alert, "id", "") or "") if alert is not None else ""
    if dashboard_url and alert_id:
        lines.extend(
            [
                "",
                f'<a href="{html.escape(dashboard_url)}/#/alert/{html.escape(alert_id)}">Open in Alerta</a>',
            ]
        )

    message = "\n".join(lines)
    if len(message) > MAX_MESSAGE_LENGTH:
        message = message[: MAX_MESSAGE_LENGTH - 20] + "\n...[truncated]"
    return message


def _send_message(
    *,
    message: str,
    config: Any,
    disable_notification: bool,
    status: str,
    alert_id: Any = None,
    reply_markup: dict[str, Any] | None = None,
) -> bool:
    token = str(_setting("TELEGRAM_TOKEN", "", config) or "").strip()
    chat_ids = _as_list(_setting("TELEGRAM_CHAT_ID", "", config))
    if not token or not chat_ids:
        LOG.warning("telegram: TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is not configured")
        return False

    api_base = str(_setting("TELEGRAM_API_BASE", DEFAULT_API_BASE, config) or DEFAULT_API_BASE).rstrip("/")
    timeout_value = _setting("TELEGRAM_TIMEOUT", DEFAULT_TIMEOUT, config)
    timeout = float(timeout_value) if timeout_value else DEFAULT_TIMEOUT
    payload: dict[str, Any] = {
        "text": message,
        "parse_mode": "HTML",
        "disable_notification": disable_notification,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup

    url = f"{api_base}/bot{token}/sendMessage"
    sent = False
    for chat_id in chat_ids:
        request_payload = {"chat_id": chat_id, **payload}
        try:
            response = requests.post(url, json=request_payload, timeout=timeout)
        except requests.RequestException:
            LOG.warning(
                "telegram: send failed chat_id=%s status=%s",
                chat_id,
                status,
                exc_info=True,
            )
            continue
        if response.status_code >= 300:
            LOG.warning(
                "telegram: send failed chat_id=%s status=%s http_status=%s body=%s",
                chat_id,
                status,
                response.status_code,
                response.text[:300],
            )
            continue
        sent = True
        LOG.info(
            "telegram: sent chat_id=%s alert_id=%s status=%s",
            chat_id,
            alert_id,
            status,
        )
    return sent


def send_finding(payload: dict[str, Any], alert: Any | None = None, config: Any = None) -> bool:
    """Send a RunLore finding through Alerta's Telegram configuration."""
    runtime_config = config if config is not None else _runtime_config()
    message = _format_finding(payload, alert, runtime_config)
    severity = str(payload.get("severity") or "").strip().lower()
    return _send_message(
        message=message,
        config=runtime_config,
        disable_notification=_notification_disabled_for_severity(severity, runtime_config),
        status="finding",
        alert_id=getattr(alert, "id", None) if alert is not None else None,
    )


class TelegramBot(PluginBase):
    """Send new Alerta alerts and all status transitions to Telegram."""

    def __init__(self, name: str | None = None) -> None:
        super().__init__(name)

    def pre_receive(self, alert: Any, **kwargs: Any) -> Any:
        return alert

    def post_receive(self, alert: Any, **kwargs: Any) -> None:
        config = kwargs.get("config")
        if getattr(alert, "repeat", False):
            return None
        if _should_skip_post_receive(alert, config):
            return None
        status = str(getattr(alert, "status", "") or "open")
        self._send(alert, status=status, text=str(getattr(alert, "text", "") or ""), config=config)
        return None

    def status_change(self, alert: Any, status: str, text: str, **kwargs: Any) -> None:
        if _should_skip_status_change(alert, status):
            return None
        config = kwargs.get("config")
        self._send(alert, status=str(status), text=str(text or getattr(alert, "text", "") or ""), config=config)
        return None

    def _send(self, alert: Any, *, status: str, text: str, config: Any) -> None:
        message = _format_message(alert, status, text, config)
        keyboard = _build_keyboard(alert, status, config)
        _send_message(
            message=message,
            config=config,
            disable_notification=_notification_disabled(alert, config),
            status=status,
            alert_id=getattr(alert, "id", None),
            reply_markup=keyboard,
        )
