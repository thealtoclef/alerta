from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from alerta_plugins import runlore


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


def make_alert(**overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "id": "12345678-1234-1234-1234-123456789abc",
        "event": "PodCrashLooping",
        "resource": "homelab/api-0",
        "environment": "Production",
        "severity": "critical",
        "status": "open",
        "text": "api pod is crash looping",
        "tags": ["namespace=api", "team=platform"],
        "attributes": {"namespace": "api"},
        "raw_data": {
            "status": "firing",
            "labels": {"alertname": "PodCrashLooping", "namespace": "api"},
            "annotations": {"summary": "pod crash loop"},
            "startsAt": "2026-12-30T08:00:00Z",
            "fingerprint": "raw-fingerprint",
        },
        "create_time": datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
        "repeat": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_build_payload_preserves_alertmanager_shape() -> None:
    alert = make_alert()

    payload = runlore._build_alertmanager_payload(alert, alert.raw_data, resolved=False)

    assert payload["status"] == "firing"
    assert payload["receiver"] == "alerta"
    assert payload["alerts"][0]["labels"]["alertname"] == "PodCrashLooping"
    assert payload["alerts"][0]["labels"]["namespace"] == "api"
    assert payload["alerts"][0]["annotations"]["summary"] == "pod crash loop"
    assert payload["alerts"][0]["fingerprint"] == "raw-fingerprint"


def test_post_receive_forwards_and_skips_repeats(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        calls.append({"url": url, **kwargs})
        return FakeResponse()

    monkeypatch.setattr(runlore.requests, "post", fake_post)
    monkeypatch.setenv("ALERTA_RUNLORE_URL", "http://runlore.example/webhook")
    monkeypatch.setenv("ALERTA_RUNLORE_TOKEN", "secret-token")
    plugin = runlore.RunLore()
    alert = make_alert()

    plugin.post_receive(alert)
    plugin.post_receive(make_alert(repeat=True))

    assert len(calls) == 1
    assert calls[0]["url"] == "http://runlore.example/webhook"
    assert calls[0]["headers"]["Authorization"] == "Bearer secret-token"
    assert calls[0]["json"]["alerts"][0]["status"] == "firing"


def test_status_change_only_forwards_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        calls.append({"url": url, **kwargs})
        return FakeResponse()

    monkeypatch.setattr(runlore.requests, "post", fake_post)
    plugin = runlore.RunLore()
    alert = make_alert()

    plugin.status_change(alert, "ack", "acknowledged")
    assert calls == []

    plugin.status_change(alert, "closed", "resolved")
    assert len(calls) == 1
    assert calls[0]["json"]["status"] == "resolved"
    assert calls[0]["json"]["alerts"][0]["status"] == "resolved"


def test_webhook_attaches_finding_to_matching_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    notes: list[str] = []

    class FakeAlert:
        id = "12345678-1234-1234-1234-123456789abc"
        event = "PodCrashLooping"
        resource = "api-0"
        environment = "Production"
        severity = "critical"
        status = "open"
        tags = ["namespace=api"]
        attributes = {"namespace": "api"}
        raw_data = {}
        create_time = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)
        last_receive_time = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)

        def get_alert_notes(self, **_: Any) -> list[Any]:
            return []

        def add_note(self, text: str) -> None:
            notes.append(text)

    monkeypatch.setattr(runlore.Alert, "find_all", lambda: [FakeAlert()])

    result = runlore.RunLoreFindings().incoming(
        "",
        {},
        {
            "alert_name": "PodCrashLooping",
            "title": "Pod is crash looping",
            "resource": "api-0",
            "namespace": "api",
            "environment": "Production",
            "confidence": 0.9,
            "verdict": "root cause",
            "text": "The container is OOMKilled.",
        },
    )

    assert result["status"] == "ok"
    assert result["matched"] == 1
    assert len(notes) == 1
    assert "[RunLore] Pod is crash looping" in notes[0]
    assert "confidence: 0.90" in notes[0]
    assert "The container is OOMKilled." in notes[0]


def test_webhook_ignores_unmatched_finding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runlore.Alert, "find_all", lambda: [])

    result = runlore.RunLoreFindings().incoming("", {}, {"alert_name": "Missing", "title": "Nope"})

    assert result == {"status": "ignored", "reason": "no matching alert", "alert_name": "Missing"}


def test_webhook_notifies_via_alerta_once_per_new_finding(monkeypatch: pytest.MonkeyPatch) -> None:
    notes: list[str] = []
    notifications: list[tuple[dict[str, Any], Any]] = []

    class FakeAlert:
        id = "12345678-1234-1234-1234-123456789abc"
        event = "PodCrashLooping"
        resource = "api-0"
        environment = "Production"
        severity = "critical"
        status = "open"
        tags = ["namespace=api"]
        attributes = {"namespace": "api"}
        raw_data = {}
        create_time = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)
        last_receive_time = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)

        def get_alert_notes(self, **_: Any) -> list[Any]:
            return [SimpleNamespace(text=text) for text in notes]

        def add_note(self, text: str) -> None:
            notes.append(text)

    monkeypatch.setattr(runlore.Alert, "find_all", lambda: [FakeAlert()])
    monkeypatch.setattr(
        runlore,
        "send_finding",
        lambda payload, alert: notifications.append((payload, alert)) or True,
    )
    payload = {
        "alert_name": "PodCrashLooping",
        "title": "Pod is crash looping",
        "resource": "api-0",
        "namespace": "api",
        "environment": "Production",
        "severity": "critical",
        "confidence": 0.9,
        "verdict": "root cause",
        "text": "The container is OOMKilled.",
    }

    result = runlore.RunLoreFindings().incoming("", {}, payload)
    duplicate = runlore.RunLoreFindings().incoming("", {}, payload)

    assert result["attached"] == [FakeAlert.id]
    assert duplicate["attached"] == []
    assert len(notifications) == 1
    assert notifications[0][0] == payload
    assert notifications[0][1].id == FakeAlert.id
