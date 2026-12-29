# Ops & Sentinel Pack (`packs/ops-sentinel`)

Optional Phase 2 monitoring, network self-healing, hardware discovery, vision-action automation, and updater utilities.

All cluster addresses, hostnames, and notification topics are externalized via environment variables or `$HOME/.config/raylab-agent-os/cluster.json`. Push notifications via `ntfy.sh` are **disabled by default** until `NTFY_TOPIC` is set.

## Contents

- `raylab_sentinel.py` — Multi-node cluster heartbeat & state-transition monitor (reads `CATALYST_CLUSTER_CONFIG` or `$HOME/.config/raylab-agent-os/cluster.json`, falls back to RFC 5737 doc IPs).
- `sentinel/` — Lightweight zero-dependency outside-in watchdog daemon:
  - `sentinel.py` (uses `NTFY_SERVER`, `NTFY_TOPIC`, `SENTINEL_TARGETS_FILE`, or `SENTINEL_PRIMARY_HOST` / `SENTINEL_EDGE_HOST`)
  - `raylab-sentinel.service.tmpl` (systemd unit template with `__USER__` and `__HOME__` placeholders)
  - `startup-script.sh` (bootstrap helper for a dedicated watchdog VM)
- `lan_guard.py` — Network auto-refresh watchdog (`LAN_GATEWAY_IP` env var).
- `antigravity_quota_sentinel.py` — Connect-RPC quota tracker (`QUOTA_STATE_FILE`, `NTFY_SERVER`, `NTFY_TOPIC`).
- `mcu_pulse.py` — USB/serial MCU port scanner (`ESP32_HID_IP` optional env var).
- `vision_actuator.py` — Multi-node screen capture & HID action runner (`CATALYST_CLUSTER_CONFIG`, `ESP32_HID_ENDPOINT`, `RAYLAB_SECRETS_ENV`).
- `updater/` — Desktop/CLI updater utilities:
  - `update_antigravity.py` (`NTFY_SERVER`, `NTFY_TOPIC`, `ANTIGRAVITY_UPDATE_STATE_FILE`)
  - `antigravity_updater_gui.py` (GTK3 frontend)
  - `install.sh` (installs symlinks, sudoers/PolKit rules, and `.desktop` launcher)

## Environment Variables

```bash
export CATALYST_CLUSTER_CONFIG="$HOME/.config/raylab-agent-os/cluster.json"
export NTFY_SERVER="https://ntfy.sh"   # optional; override for self-hosted ntfy
export NTFY_TOPIC=""                   # set to your private topic to enable alerts
export LAN_GATEWAY_IP="192.0.2.1"      # set to your router IP if using lan_guard.py
export ESP32_HID_IP=""                 # optional; ESP32-S3 HID bridge IP
export ESP32_HID_ENDPOINT=""           # optional; e.g. http://<esp32-ip>/api/hid
```

## Rendering the Systemd Unit Template

```bash
sed -e "s|__USER__|$USER|g" -e "s|__HOME__|$HOME|g" \
  packs/ops-sentinel/sentinel/raylab-sentinel.service.tmpl \
  > /etc/systemd/system/raylab-sentinel.service
```

> **Note:** Check `ProtectHome=true` in the unit file if you store runtime files under `$HOME`; systemd loads `EnvironmentFile=-__HOME__/.config/raylab-agent-os/secrets.env` before applying sandbox restrictions.
