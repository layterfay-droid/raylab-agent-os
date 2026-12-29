# Hardware Flashing SOP & EDA Safety Rules

Tier-2 reference manual for microcontroller flashing safety, serial port preparation, and KiCad PCB editing guardrails.

---

## 1. Mandatory Hardware Flash Hard-Stop

> [!CAUTION]
> **AI agents must NEVER flash firmware automatically.**
> Before running any flashing tool (`esptool`, `pio run -t upload`, `stcgal`, `stcflash`, `avrdude`, etc.), stop and ask the user to confirm the physical target host and serial port.

Required confirmation prompt:
> *"Which machine and serial port is the board connected to?"*

Only proceed after the user explicitly confirms both the host and port (e.g., `node-primary:/dev/ttyACM0` or `node-mobile:/dev/ttyUSB0`).

---

## 2. Serial Freeze Protocol

Before opening a serial port for flashing, temporarily pause background serial consumers and clear stale locks:

```bash
#!/usr/bin/env bash
set -euo pipefail

PORT="${1:-/dev/ttyACM0}"
SERIAL_SERVICE="${2:-}"   # Optional user systemd service holding the port

cleanup() {
    if [[ -n "$SERIAL_SERVICE" ]]; then
        echo "[SOP] Restoring ${SERIAL_SERVICE}..."
        systemctl --user start "$SERIAL_SERVICE" 2>/dev/null || true
    fi
}
trap cleanup EXIT

if [[ -n "$SERIAL_SERVICE" ]]; then
    echo "[SOP] Freezing ${SERIAL_SERVICE}..."
    systemctl --user stop "$SERIAL_SERVICE" 2>/dev/null || true
fi

echo "[SOP] Clearing lingering locks on ${PORT}..."
fuser -k "${PORT}" 2>/dev/null || true
sleep 1

if [[ ! -e "${PORT}" ]]; then
    echo "[ERROR] Device ${PORT} not found. Verify cable and port." >&2
    exit 1
fi

echo "[SOP] Port ${PORT} is ready for flashing."
# Invoke your approved flashing command here.
```

---

## 3. Common Board-Specific Gotchas

Always inspect the project's `./AGENTS.md` and flashing guide before touching a board:

### 3.1 ESP32-S3 Flash Mode (`dio` vs. `qio`)
- **Required when using GPIO 9–11**: Flash with `--flash_mode dio` (or `dio_opi`), **not** `qio`.
- **Why**: On many ESP32-S3 boards, I2S DAC audio chips (e.g., MAX98357A / PCM5102) or peripherals wire onto **GPIO 9, GPIO 10, GPIO 11**. Flashing in `qio` mode reserves those pins for Quad SPI flash and causes boot loops or dead audio.

### 3.2 Legacy ESP Boards with I2C OLEDs
- Verify I2C bus pins (commonly GPIO 4/5) before re-assigning outputs.
- Avoid rapid repeated DTR/RTS toggles that can latch auto-reset circuits.

---

## 4. EDA / PCB Editing Safety Rules

1. **Never edit `.kicad_pcb` or `.kicad_sch` with raw regex or text replacements**:
   - KiCad S-expression files are sensitive to formatting and UUID integrity.
   - Use the **KiCad Python API (`pcbnew`)** or the optional `packs/eda-kicad/` tools (`catalyst_pcb_stage`, `catalyst_pcb_route`).
2. **Placement & Routing Hygiene**:
   - Respect RF / Wi-Fi antenna keepout zones.
   - Avoid routing high-speed signals underneath crystal oscillators.
   - Require **0 DRC errors** before exporting Gerbers or BOM files.
