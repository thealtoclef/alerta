from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from alerta_plugins import telegram


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


def make_alert(**overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "id": "12345678-1234-1234-1234-123456789abc",
        "event": "PodCrashLooping",
        "resource": "api-0",
        "environment": "Production",
        "severity": "critical",
        "status": "open",
        "text": "api pod is crash looping",
        "previous_severity": "critical",
        "repeat": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "TELEGRAM_TOKEN",
        "TELEGRAM_CHAT_ID",
        "TELEGRAM_API_BASE",
        "TELEGRAM_TIMEOUT",
        "TELEGRAM_WEBHOOK_URL",
        "TELEGRAM_DISABLE_NOTIFICATION_SEVERITY",
        "TELEGRAM_SOUND_NOTIFICATION_SEVERITY",
        "DASHBOARD_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TELEGRAM_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")


def test_post_receive_sends_new_alert(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        calls.append({"url": url, **kwargs})
        return FakeResponse()

    monkeypatch.setattr(telegram.requests, "post", fake_post)
    telegram.TelegramBot().post_receive(make_alert())

    assert len(calls) == 1
    assert calls[0]["url"] == "https://api.telegram.org/bottest-token/sendMessage"
    payload = calls[0]["json"]
    assert payload["chat_id"] == "111"
    assert payload["parse_mode"] == "HTML"
    assert "[Open]" in payload["text"]
    assert "PodCrashLooping" in payload["text"]
    assert payload["disable_notification"] is False


def test_post_receive_honors_disable_severity(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )
    monkeypatch.setenv("TELEGRAM_DISABLE_NOTIFICATION_SEVERITY", "normal,ok,cleared")
    alert = make_alert(severity="normal", previous_severity="normal")

    telegram.TelegramBot().post_receive(alert)

    assert calls == []


def test_status_change_sends_resolved_even_when_severity_disabled(
    monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )
    monkeypatch.setenv("TELEGRAM_DISABLE_NOTIFICATION_SEVERITY", "normal,ok,cleared")

    telegram.TelegramBot().status_change(make_alert(severity="normal"), "closed", "resolved by RunLore")

    assert len(calls) == 1
    payload = calls[0]["json"]
    assert "[Closed]" in payload["text"]
    assert "resolved by RunLore" in payload["text"]
    assert "reply_markup" not in payload


def test_status_change_includes_buttons_for_active_status(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )
    monkeypatch.setenv("TELEGRAM_WEBHOOK_URL", "https://alerta.example/api/webhooks/telegram")

    telegram.TelegramBot().status_change(make_alert(), "ack", "acknowledged")

    assert len(calls) == 1
    keyboard = calls[0]["json"]["reply_markup"]["inline_keyboard"][0]
    assert [button["text"] for button in keyboard] == ["ack", "close", "blackout"]


def test_status_change_skips_expired_after_closed(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )

    telegram.TelegramBot().status_change(make_alert(status="closed", severity="normal"), "expired", "expired")

    assert calls == []


def test_status_change_sends_expired_when_not_closed(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )

    telegram.TelegramBot().status_change(make_alert(status="open"), "expired", "timed out")

    assert len(calls) == 1
    assert "[Expired]" in calls[0]["json"]["text"]


def test_multiple_chat_ids_and_failure_does_not_raise(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        calls.append({"url": url, **kwargs})
        if kwargs["json"]["chat_id"] == "bad":
            return FakeResponse(status_code=500, text="boom")
        return FakeResponse()

    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111,bad,222")

    telegram.TelegramBot().post_receive(make_alert())

    assert [call["json"]["chat_id"] for call in calls] == ["111", "bad", "222"]


def test_repeat_alerts_are_not_sent(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )

    telegram.TelegramBot().post_receive(make_alert(repeat=True))

    assert calls == []


def test_send_finding_formats_and_sends(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )
    monkeypatch.setenv("DASHBOARD_URL", "https://alerta.example")

    sent = telegram.send_finding(
        {
            "title": "Pod is crash looping",
            "alert_name": "PodCrashLooping",
            "resource": "api-0",
            "severity": "critical",
            "confidence": 0.9,
            "verdict": "root cause",
            "text": "The container is OOMKilled.",
        },
        make_alert(),
    )

    assert sent is True
    assert len(calls) == 1
    payload = calls[0]["json"]
    assert payload["chat_id"] == "111"
    assert payload["parse_mode"] == "HTML"
    assert payload["disable_notification"] is False
    assert "reply_markup" not in payload
    text = payload["text"]
    assert "[RunLore] Pod is crash looping" in text
    assert "PodCrashLooping on <code>api-0</code>" in text
    assert "confidence: 0.90" in text
    assert "verdict: root cause" in text
    assert "The container is OOMKilled." in text
    assert "https://alerta.example/#/alert/12345678-1234-1234-1234-123456789abc" in text


def test_send_finding_uses_sound_severity_policy(monkeypatch: pytest.MonkeyPatch, clean_env: None) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        telegram.requests, "post", lambda url, **kwargs: calls.append({"url": url, **kwargs}) or FakeResponse()
    )
    monkeypatch.setenv("TELEGRAM_SOUND_NOTIFICATION_SEVERITY", "critical,major")

    telegram.send_finding({"title": "Critical finding", "severity": "critical", "text": "urgent"})
    telegram.send_finding({"title": "Minor finding", "severity": "minor", "text": "routine"})

    assert [call["json"]["disable_notification"] for call in calls] == [False, True]
