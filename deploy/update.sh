#!/usr/bin/env bash
set -Eeuo pipefail
APP_DIR="${APP_DIR:-/opt/multidonate-stats}"
BRANCH="${DEPLOY_BRANCH:-prod}"
SERVICE="${SERVICE_NAME:-multidonate-stats}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:80/api/status}"
exec 9>/run/lock/multidonate-stats-update.lock
flock -n 9 || { echo "Update already running; skip."; exit 0; }
git_cmd() { git -c "safe.directory=$APP_DIR" -C "$APP_DIR" "$@"; }
[[ -d "$APP_DIR/.git" ]] || { echo "Repository not found: $APP_DIR" >&2; exit 1; }
export GIT_TERMINAL_PROMPT=0
git_cmd fetch --quiet --prune origin "$BRANCH"
NEW_COMMIT="$(git_cmd rev-parse FETCH_HEAD)"
OLD_COMMIT="$(git_cmd rev-parse HEAD)"
if [[ "$NEW_COMMIT" != "$OLD_COMMIT" ]]; then
 git_cmd reset --hard "$NEW_COMMIT"
fi
# Keep the installed systemd unit synchronized even when application code is already current.
UNIT_FILE=/etc/systemd/system/multidonate-stats.service
UNIT_CHANGED=0
if ! cmp -s "$APP_DIR/deploy/multidonate-stats.service" "$UNIT_FILE"; then
 install -m 0644 "$APP_DIR/deploy/multidonate-stats.service" "$UNIT_FILE"
 systemctl daemon-reload
 UNIT_CHANGED=1
fi
if [[ "$NEW_COMMIT" == "$OLD_COMMIT" ]]; then
 if [[ "$UNIT_CHANGED" -eq 1 ]]; then
  systemctl restart "$SERVICE"
  sleep 3
  systemctl is-active --quiet "$SERVICE"
  if command -v curl >/dev/null 2>&1; then curl --fail --silent --show-error --max-time 5 "$HEALTH_URL" >/dev/null; fi
  echo "Synchronized systemd unit and restarted service."
 else
  echo "Already up to date: ${OLD_COMMIT:0:12}"
 fi
 exit 0
fi
rollback() {
 local code=$?; trap - ERR
 echo "Update failed; restoring ${OLD_COMMIT:0:12}" >&2
 git_cmd reset --hard "$OLD_COMMIT" || true
 install -m 0644 "$APP_DIR/deploy/multidonate-stats.service" /etc/systemd/system/multidonate-stats.service || true
 systemctl daemon-reload || true
 [[ ! -x "$APP_DIR/.venv/bin/pip" ]] || "$APP_DIR/.venv/bin/pip" install --disable-pip-version-check -q -r "$APP_DIR/requirements.txt" || true
 systemctl restart "$SERVICE" || true
 exit "$code"
}
trap rollback ERR
"$APP_DIR/.venv/bin/pip" install --disable-pip-version-check -q -r "$APP_DIR/requirements.txt"
systemctl restart "$SERVICE"
sleep 3
systemctl is-active --quiet "$SERVICE"
if command -v curl >/dev/null 2>&1; then curl --fail --silent --show-error --max-time 5 "$HEALTH_URL" >/dev/null; fi
trap - ERR
echo "Updated to ${NEW_COMMIT:0:12}"
