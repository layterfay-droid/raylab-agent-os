#!/bin/bash
set -ex

# Log output
exec > >(tee -a /var/log/sentinel-bootstrap.log) 2>&1
echo "=== RayLab Sentinel Bootstrap Starting at $(date) ==="

# System updates & tools
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y curl ufw python3-minimal

# Install Tailscale
curl -fsSL https://tailscale.com/install.sh | sh
systemctl enable --now tailscaled

# Setup directories
mkdir -p /opt/raylab-sentinel
mkdir -p /var/lib/raylab-sentinel

# Minimize disk IOPS on pd-standard
if grep -q "Storage=" /etc/systemd/journald.conf; then
    sed -i 's/.*Storage=.*/Storage=volatile/' /etc/systemd/journald.conf
else
    echo "Storage=volatile" >> /etc/systemd/journald.conf
fi
systemctl restart systemd-journald

echo "=== RayLab Sentinel Bootstrap Completed at $(date) ==="
