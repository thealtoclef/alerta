"""Alerta plugin and webhook adapter for RunLore.

The plugin forwards firing/resolved alerts to RunLore's Alertmanager webhook.
The custom webhook receives RunLore findings and attaches them as notes to the
matching Alerta alert.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

import requests
from alerta.models.alert import Alert
from alerta.plugins import PluginBase
from alerta.webhooks import WebhookBase

from alerta_plugins.telegram import send_finding

LOG = logging.getLogger("alerta.plugins.runlore")

DEFAULT_RUNLORE_URL = "http://runlore.agent.svc.cluster.local:8080/webhook/alertmanager"
RESOLVED_SEVERITIES = {"normal", "ok", "cleared"}
RESOLVED_STATUSES = {"closed", "expired"}


def _parse_raw_data(alert: Any) -> dict[str, Any]:
    raw = getattr(alert, "raw_data", None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return {}
    return raw if isinstance(raw, dict) else {}


def _attrs(alert: Any) -> dict[str, Any]:
    attrs = getattr(alert, "attributes", None)
    return attrs if isinstance(attrs, dict) else {}


def _labels_for_alert(alert: Any) -> dict[str, str]:
    raw = _parse_raw_data(alert)
    labels: dict[str, str] = {}

    raw_labels = raw.get("labels")
    if isinstance(raw_labels, dict):
        labels.update({str(k): str(v) for k, v in raw_labels.items()})

    for tag in getattr(alert, "tags", None) or []:
        if isinstance(tag, str) and "=" in tag:
            key, value = tag.split("=", 1)
            if key and key not in labels:
                labels[key] = value

    if alert.event:
        labels.setdefault("alertname", str(alert.event))
    if alert.severity:
        labels.setdefault("severity", str(alert.severity))
    if alert.environment:
        labels.setdefault("environment", str(alert.environment))
    return labels


def _is_resolved(alert: Any, raw: dict[str, Any]) -> bool:
    raw_status = str(raw.get("status", "")).lower()
    if raw_status == "resolved":
        return True
    if raw_status == "firing":
        return False
    return str(getattr(alert, "severity", "")).lower() in RESOLVED_SEVERITIES


def _iso_time(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value) if value else ""


def _fingerprint(alert: Any, labels: dict[str, str]) -> str:
    raw = _parse_raw_data(alert)
    for source in (raw, _attrs(alert)):
        value = source.get("fingerprint")
        if value:
            return str(value)

    identity = "|".join(
        str(value or "")
        for value in (
            alert.resource,
            alert.event,
            alert.environment,
            labels.get("namespace", ""),
        )
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def _build_alertmanager_payload(alert: Any, raw: dict[str, Any], resolved: bool) -> dict[str, Any]:
    labels = _labels_for_alert(alert)
    annotations: dict[str, str] = {}

    raw_annotations = raw.get("annotations")
    if isinstance(raw_annotations, dict):
        annotations.update({str(k): str(v) for k, v in raw_annotations.items() if v is not None})

    if getattr(alert, "text", None):
        annotations.setdefault("description", str(alert.text))

    attrs = _attrs(alert)
    starts_at = raw.get("startsAt") or attrs.get("startsAt") or _iso_time(getattr(alert, "create_time", None))
    ends_at = raw.get("endsAt") or attrs.get("endsAt") or ""
    status = "resolved" if resolved else "firing"

    alert_payload = {
        "status": status,
        "labels": labels,
        "annotations": annotations,
        "startsAt": starts_at,
        "endsAt": ends_at,
        "generatorURL": raw.get("generatorURL", ""),
        "fingerprint": _fingerprint(alert, labels),
    }
    group_key = labels.get("alertgroup") or labels.get("alertname") or str(getattr(alert, "event", "alerta"))

    return {
        "receiver": "alerta",
        "status": status,
        "alerts": [alert_payload],
        "groupKey": f"alerta/{group_key}",
        "externalURL": os.getenv("DASHBOARD_URL", "https://alerta.thealtoclef.com"),
        "version": "4",
        "groupLabels": {"alertname": labels.get("alertname", "")},
        "commonLabels": labels,
        "commonAnnotations": annotations,
    }


def _format_note(payload: dict[str, Any]) -> str:
    title = str(payload.get("title") or "RunLore finding")
    lines = [f"[RunLore] {title}"]

    meta: list[str] = []
    confidence = payload.get("confidence")
    if confidence is not None:
        try:
            meta.append(f"confidence: {float(confidence):.2f}")
        except (TypeError, ValueError):
            meta.append(f"confidence: {confidence}")
    for key, label in (
        ("verdict", "verdict"),
        ("severity", "severity"),
        ("occurrences", "occurrences"),
    ):
        value = payload.get(key)
        if value not in (None, ""):
            meta.append(f"{label}: {value}")
    if meta:
        lines.append(" · ".join(meta))

    text = str(payload.get("text") or "").strip()
    if text:
        lines.append(text)

    curated_url = payload.get("curated_url")
    if curated_url:
        lines.append(f"Knowledge base: {curated_url}")

    note = "\n\n".join(lines)
    if len(note) > 20000:
        note = note[:19980] + "\n\n...[truncated]"
    return note


def _match_alerts(
    alert_name: str,
    title: str,
    resource: str,
    resource_ref: str,
    namespace: str,
    environment: str,
) -> list[Any]:
    expected_event = alert_name or title
    if not expected_event:
        return []

    candidates = [alert for alert in Alert.find_all() if str(getattr(alert, "event", "") or "") == expected_event]
    if not candidates:
        return []

    scored: list[tuple[int, Any]] = []
    for alert in candidates:
        labels = _labels_for_alert(alert)
        score = 0

        if environment and str(getattr(alert, "environment", "") or "").lower() == environment.lower():
            score += 2

        if namespace and labels.get("namespace") == namespace:
            score += 4

        names = {str(getattr(alert, "resource", "") or "")}
        for key in (
            "pod",
            "deployment",
            "statefulset",
            "daemonset",
            "node",
            "instance",
            "job_name",
            "workload",
        ):
            value = labels.get(key)
            if value:
                names.add(value)

        if resource and resource in names:
            score += 8

        ref_ns, _, ref_name = str(resource_ref or "").partition("/")
        if ref_name and ref_name in names:
            score += 6
        if ref_ns and labels.get("namespace") == ref_ns:
            score += 2

        if str(getattr(alert, "status", "") or "").lower() not in RESOLVED_STATUSES:
            score += 1

        scored.append((score, alert))

    max_score = max(score for score, _ in scored)
    best = [alert for score, alert in scored if score == max_score]

    if max_score == 0 and len(best) > 1:
        best.sort(
            key=lambda alert: str(alert.last_receive_time or alert.create_time or ""),
            reverse=True,
        )
        best = best[:1]

    return best


class RunLore(PluginBase):
    """Forward Alerta alerts to RunLore and receive RunLore findings."""

    def __init__(self, name: str | None = None) -> None:
        super().__init__(name)
        self.url = os.getenv("ALERTA_RUNLORE_URL", DEFAULT_RUNLORE_URL)
        self.token = os.getenv("ALERTA_RUNLORE_TOKEN", "")
        self.timeout = float(os.getenv("ALERTA_RUNLORE_TIMEOUT", "5"))

    def _forward(self, alert: Any, raw: dict[str, Any], resolved: bool) -> None:
        payload = _build_alertmanager_payload(alert, raw, resolved)
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        response = requests.post(
            self.url,
            json=payload,
            headers=headers,
            timeout=self.timeout,
        )
        if response.status_code >= 300:
            LOG.warning(
                "runlore: forward failed id=%s status=%s body=%s",
                getattr(alert, "id", None),
                response.status_code,
                response.text[:300],
            )
            return
        LOG.info(
            "runlore: forwarded id=%s event=%s state=%s status=%s",
            getattr(alert, "id", None),
            getattr(alert, "event", None),
            "resolved" if resolved else "firing",
            response.status_code,
        )

    def pre_receive(self, alert: Any, **kwargs: Any) -> Any:
        return alert

    def post_receive(self, alert: Any, **kwargs: Any) -> None:
        try:
            raw = _parse_raw_data(alert)
            resolved = _is_resolved(alert, raw)
            if not resolved and getattr(alert, "repeat", False):
                LOG.debug(
                    "runlore: skipping duplicate alert id=%s event=%s",
                    getattr(alert, "id", None),
                    getattr(alert, "event", None),
                )
                return
            self._forward(alert, raw, resolved)
        except Exception:
            LOG.exception(
                "runlore: failed to forward id=%s event=%s",
                getattr(alert, "id", None),
                getattr(alert, "event", None),
            )
        return None

    def status_change(self, alert: Any, status: str, text: str, **kwargs: Any) -> None:
        if str(status).lower() not in RESOLVED_STATUSES:
            return None
        try:
            self._forward(alert, _parse_raw_data(alert), True)
        except Exception:
            LOG.exception(
                "runlore: failed to forward resolution id=%s event=%s",
                getattr(alert, "id", None),
                getattr(alert, "event", None),
            )
        return None


class RunLoreFindings(WebhookBase):
    """Receive RunLore findings and attach them as notes to Alerta alerts."""

    def incoming(self, path: str, query_string: Any, payload: Any) -> dict[str, Any]:
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8")
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object from RunLore")

        alert_name = str(payload.get("alert_name") or "").strip()
        title = str(payload.get("title") or "").strip()
        resource = str(payload.get("resource") or "").strip()
        resource_ref = str(payload.get("resource_ref") or "").strip()
        namespace = str(payload.get("namespace") or "").strip()
        environment = str(payload.get("environment") or "").strip()

        matches = _match_alerts(
            alert_name,
            title,
            resource,
            resource_ref,
            namespace,
            environment,
        )
        if not matches:
            LOG.warning(
                "runlore: finding did not match an Alerta alert title=%s alert_name=%s",
                title,
                alert_name,
            )
            return {
                "status": "ignored",
                "reason": "no matching alert",
                "alert_name": alert_name,
            }

        note = _format_note(payload)
        attached: list[str] = []
        for alert in matches:
            existing = {
                text for text in (getattr(n, "text", None) for n in alert.get_alert_notes(page_size=100)) if text
            }
            if note in existing:
                continue
            alert.add_note(note)
            attached.append(alert.id)
            LOG.info(
                "runlore: attached finding to alert id=%s event=%s",
                alert.id,
                alert.event,
            )

        if attached:
            target = next((alert for alert in matches if alert.id in attached), None)
            try:
                send_finding(payload, target)
            except Exception:
                LOG.exception("runlore: failed to notify finding title=%s", title)

        return {
            "status": "ok",
            "matched": len(matches),
            "attached": attached,
        }
