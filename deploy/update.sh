#!/usr/bin/env bash
set -Eeuo pipefail
APP_DIR="${APP_DIR:-/opt/multidonate-stats}"
BRANCH="${DEPLOY_BRANCH:-prod}"
SERVICE="${SERVICE_NAME:-multidonate-stats}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:80/api/status}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-60}"
HEALTH_INTERVAL="${HEALTH_INTERVAL:-2}"
exec 9>/run/lock/multidonate-stats-update.lock
flock -n 9 || { echo "Update already running; skip."; exit 0; }
git_cmd() { git -c "safe.directory=$APP_DIR" -C "$APP_DIR" "$@"; }
# The app opens its SQLite files (and may VACUUM the chat database) before it accepts
# connections, so a fixed short pause would roll back a healthy release on a slow start.
wait_for_health() {
 local deadline=$((SECONDS + HEALTH_TIMEOUT))
 while :; do
  if systemctl is-active --quiet "$SERVICE" \
   && { ! command -v curl >/dev/null 2>&1 || curl --fail --silent --max-time 5 "$HEALTH_URL" >/dev/null 2>&1; }; then
   return 0
  fi
  if (( SECONDS >= deadline )); then
   echo "Service did not become healthy within ${HEALTH_TIMEOUT}s" >&2
   return 1
  fi
  sleep "$HEALTH_INTERVAL"
 done
}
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
  wait_for_health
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
wait_for_health
trap - ERR
echo "Updated to ${NEW_COMMIT:0:12}"
