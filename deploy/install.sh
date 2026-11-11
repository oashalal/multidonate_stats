#!/usr/bin/env bash
set -Eeuo pipefail
[[ "$EUID" -eq 0 ]] || { echo "Run as root: sudo bash deploy/install.sh" >&2; exit 1; }
APP_DIR="${APP_DIR:-/opt/multidonate-stats}"
SERVICE_USER="${SERVICE_USER:-multidonate-stats}"
[[ -d "$APP_DIR/.git" ]] || { echo "Git repository not found in $APP_DIR; clone it there first." >&2; exit 1; }

# Install only the explicitly promoted production branch.
git -c "safe.directory=$APP_DIR" -C "$APP_DIR" fetch --quiet origin prod
git -c "safe.directory=$APP_DIR" -C "$APP_DIR" checkout -B prod origin/prod

id "$SERVICE_USER" >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" "$APP_DIR/data" "$APP_DIR/data/modules" "$APP_DIR/logs"
install -m 0644 "$APP_DIR/deploy/multidonate-stats.service" /etc/systemd/system/multidonate-stats.service
install -m 0644 "$APP_DIR/deploy/update.service" /etc/systemd/system/multidonate-stats-update.service
install -m 0644 "$APP_DIR/deploy/update.timer" /etc/systemd/system/multidonate-stats-update.timer
chmod 0755 "$APP_DIR/deploy/update.sh"
[[ -f "$APP_DIR/.env" ]] || { echo "Create $APP_DIR/.env from .env.example first." >&2; exit 1; }
chown "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/.env"; chmod 0600 "$APP_DIR/.env"
systemctl daemon-reload
systemctl enable multidonate-stats.service
systemctl enable --now multidonate-stats-update.timer
systemctl restart multidonate-stats.service
echo "Installed. Production branch is checked approximately every 5 minutes."
