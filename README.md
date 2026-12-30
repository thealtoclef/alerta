# alerta

Custom Alerta image containing the plugins used by the homelab:

- `runlore`: forwards firing/resolved Alerta alerts to RunLore and exposes the
  `/api/webhooks/runlore` webhook that attaches RunLore findings as notes.
- `telegram`: sends new alerts and all Alerta status transitions, including
  resolved (`closed` / `expired`) notifications.

The repository is named `alerta` because the release workflow derives the image
name from the repository name: `ghcr.io/thealtoclef/alerta`. The Python
distribution is `alerta-plugins` and the import package is `alerta_plugins`.

## Development

Requires `uv`.

```sh
make sync
make all
```

`make all` runs Ruff, `ty` (type checking), and pytest.

## Image

The Dockerfile extends the upstream `alerta/alerta-web:9.4.0` image, installs the
wheel into `/venv`, and removes the bundled `alerta-telegram` package so the
`telegram` entry point resolves to this repository's complete plugin.

`version.txt` is the image release version. Pushing to `main` invokes the shared
`thealtoclef/modular-automations` Docker release workflow, producing:

```text
ghcr.io/thealtoclef/alerta:latest
ghcr.io/thealtoclef/alerta:0.1.0
```

## Alerta configuration

Enable both plugins in `alertad.conf`:

```python
PLUGINS = [
    "remote_ip",
    "reject",
    "heartbeat",
    "blackout",
    "forwarder",
    "runlore",
    "telegram",
]
```

RunLore settings:

```text
ALERTA_RUNLORE_URL=http://runlore.agent.svc.cluster.local:8080/webhook/alertmanager
ALERTA_RUNLORE_TOKEN=<RunLore webhook token>
```

Telegram settings:

```text
TELEGRAM_TOKEN=<Telegram bot token>
TELEGRAM_CHAT_ID=<comma-separated chat ids>
TELEGRAM_SOUND_NOTIFICATION_SEVERITY=security,critical,major
TELEGRAM_DISABLE_NOTIFICATION_SEVERITY=indeterminate,informational,info,normal,ok,cleared,none,debug,trace,unknown
DASHBOARD_URL=https://alerta.thealtoclef.com
```

`TELEGRAM_STATUS_CHANGE` delivery is enabled automatically for every status
transition. `TELEGRAM_WEBHOOK_URL` enables the ack/close/blackout inline buttons
for active alerts.

## License

MIT
