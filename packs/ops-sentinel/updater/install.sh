#!/usr/bin/env bash
set -euo pipefail

# Directory of this script
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="${SUDO_USER:-$USER}"
USER_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
if [ -z "$USER_HOME" ]; then
    USER_HOME="/home/$TARGET_USER"
fi

echo "[+] Installing Antigravity Updater from $DIR for user $TARGET_USER ($USER_HOME)..."

# 1. Ensure scripts are executable
chmod +x "$DIR/update_antigravity.py" "$DIR/antigravity_updater_gui.py"

# 2. Sudo wrapper helper
run_sudo() {
    if [ "$EUID" -eq 0 ]; then
        "$@"
    elif sudo -n true 2>/dev/null; then
        sudo -n "$@"
    else
        sudo "$@"
    fi
}

# 3. Create symlinks in /usr/local/bin
echo "[+] Creating system symlinks in /usr/local/bin..."
run_sudo ln -sf "$DIR/update_antigravity.py" /usr/local/bin/update-antigravity
run_sudo ln -sf "$DIR/antigravity_updater_gui.py" /usr/local/bin/update-antigravity-gui

# 4. Install sudoers configuration for passwordless updates
echo "[+] Configuring sudoers rule in /etc/sudoers.d/antigravity-updater..."
SUDOERS_FILE="/etc/sudoers.d/antigravity-updater"
TMP_SUDOERS="$(mktemp)"

# Primary requested specification (wildcard in args)
SUDOERS_CONTENT="%sudo ALL=(ALL) NOPASSWD: /usr/local/bin/update-antigravity, /usr/bin/python3 */update_antigravity.py"
echo "$SUDOERS_CONTENT" > "$TMP_SUDOERS"

# Fallback for sudo implementations like sudo-rs that do not permit wildcards in arguments
if ! visudo -c -f "$TMP_SUDOERS" >/dev/null 2>&1; then
    echo "[!] Notice: visudo rejected argument wildcards (e.g. sudo-rs). Using exact script paths..."
    SUDOERS_CONTENT="%sudo ALL=(ALL) NOPASSWD: /usr/local/bin/update-antigravity, $DIR/update_antigravity.py, /usr/bin/python3 $DIR/update_antigravity.py"
    echo "$SUDOERS_CONTENT" > "$TMP_SUDOERS"
fi

if visudo -c -f "$TMP_SUDOERS" >/dev/null 2>&1; then
    run_sudo cp -f "$TMP_SUDOERS" "$SUDOERS_FILE"
    run_sudo chmod 0440 "$SUDOERS_FILE"
    echo "[+] Sudoers rule installed successfully."
else
    echo "[-] Error: Failed to validate sudoers syntax with visudo!" >&2
    exit 1
fi
rm -f "$TMP_SUDOERS"

# 5. Install PolKit rule if /etc/polkit-1/rules.d exists
POLKIT_RULES_DIR="/etc/polkit-1/rules.d"
if [ -d "$POLKIT_RULES_DIR" ]; then
    echo "[+] Installing PolKit rule in $POLKIT_RULES_DIR/90-antigravity-updater.rules..."
    POLKIT_FILE="$POLKIT_RULES_DIR/90-antigravity-updater.rules"
    TMP_POLKIT="$(mktemp)"
    cat << 'EOF' > "$TMP_POLKIT"
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.policykit.exec" &&
        action.lookup("program") == "/usr/local/bin/update-antigravity" &&
        subject.isInGroup("sudo")) {
        return polkit.Result.YES;
    }
});
EOF
    run_sudo cp -f "$TMP_POLKIT" "$POLKIT_FILE"
    run_sudo chmod 0644 "$POLKIT_FILE"
    rm -f "$TMP_POLKIT"
    echo "[+] PolKit rule installed successfully."
else
    echo "[*] PolKit rules directory not present ($POLKIT_RULES_DIR), skipping PolKit rule."
fi

# 6. Install desktop application entry
APP_DIR="$USER_HOME/.local/share/applications"
mkdir -p "$APP_DIR"
DESKTOP_FILE="$APP_DIR/antigravity-updater.desktop"

cat << 'EOF' > "$DESKTOP_FILE"
[Desktop Entry]
Name=Antigravity Updater
Comment=Google Antigravity Desktop & CLI Updater
Exec=/usr/local/bin/update-antigravity-gui
Icon=antigravity
Terminal=false
Type=Application
Categories=Development;System;Settings;
StartupNotify=true
EOF

chmod +x "$DESKTOP_FILE"
chown "$TARGET_USER:$TARGET_USER" "$DESKTOP_FILE" 2>/dev/null || true

# 7. Desktop shortcut if ~/Desktop exists
DESKTOP_DIR="$USER_HOME/Desktop"
if [ -d "$DESKTOP_DIR" ]; then
    echo "[+] Installing shortcut to Desktop..."
    cp -f "$DESKTOP_FILE" "$DESKTOP_DIR/antigravity-updater.desktop"
    chmod +x "$DESKTOP_DIR/antigravity-updater.desktop"
    chown "$TARGET_USER:$TARGET_USER" "$DESKTOP_DIR/antigravity-updater.desktop" 2>/dev/null || true
    if command -v gio >/dev/null 2>&1; then
        if [ "$EUID" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
            su - "$TARGET_USER" -c "gio set '$DESKTOP_DIR/antigravity-updater.desktop' metadata::trusted true" 2>/dev/null || true
        else
            gio set "$DESKTOP_DIR/antigravity-updater.desktop" metadata::trusted true 2>/dev/null || true
        fi
    fi
fi

echo "[+] Installation complete."
