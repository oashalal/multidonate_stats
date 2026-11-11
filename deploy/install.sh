#!/usr/bin/env bash
set -Eeuo pipefail
[[ "$EUID" -eq 0 ]] || { echo "Run as root: sudo bash deploy/install.sh" >&2; exit 1; }
APP_DIR="${APP_DIR:-/opt/multidonate-stats}"
SERVICE_USER="${SERVICE_USER:-multidonate-stats}"
id "$SERVICE_USER" >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" "$APP_DIR/data" "$APP_DIR/data/modules" "$APP_DIR/logs"
for unit in multidonate-stats.service multidonate-stats-update.service multidonate-stats-update.timer; do install -m 0644 "$APP_DIR/deploy/$unit" "/etc/systemd/system/$unit"; done
chmod 0755 "$APP_DIR/deploy/update.sh"
[[ -f "$APP_DIR/.env" ]] || { echo "Create $APP_DIR/.env from .env.example first." >&2; exit 1; }
chown "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/.env"; chmod 0600 "$APP_DIR/.env"
systemctl daemon-reload
systemctl enable multidonate-stats.service
systemctl enable --now multidonate-stats-update.timer
systemctl restart multidonate-stats.service
echo "Installed. Production branch is checked approximately every 5 minutes."
