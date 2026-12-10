#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $EUID -eq 0 ]] || { echo 'ERROR: Run as root (sudo).' >&2; exit 1; }
DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
for f in tc-wp-maintenance install.sh update-server.sh update-from-github.sh; do
    bash -n "$DIR/$f"
done
# Installer must not replace scripts while maintenance or migration is running.
exec 9>/run/lock/tc-wp-maintenance.lock
flock -n 9 || { echo 'ERROR: WordPress maintenance/migration is currently running.' >&2; exit 1; }
for command in python3 tar gzip ionice nice flock; do
    command -v "$command" >/dev/null 2>&1 || {
        echo "ERROR: Missing dependency: $command" >&2
        exit 1
    }
done
if systemctl is-active --quiet tc-wp-maintenance.service; then
    echo 'ERROR: Maintenance service is currently running. Try again after completion.' >&2
    exit 1
fi
STAMP="$(date +%Y%m%d-%H%M%S)"
SAFE_DIR="/var/backups/tc-wordpress/updater-installs/$STAMP"
install -d -o root -g root -m 700 "$SAFE_DIR"
for file in /usr/local/sbin/tc-wp-maintenance \
            /etc/systemd/system/tc-wp-maintenance.service \
            /etc/systemd/system/tc-wp-maintenance.timer; do
    [[ -f "$file" ]] && cp -a -- "$file" "$SAFE_DIR/"
done
# Python helper scripts are part of the same deployment and do not contain secrets.
python3 -m py_compile "$DIR/tc-wp-mail-report.py" "$DIR/tc-wp-prune-backups.py" \
    "$DIR/tc-wp-backup.py" "$DIR/tc-wp-migrate-backups.py" "$DIR/tc-wp-core-policy.py" "$DIR/tc-wp-login-url.py"
for script in tc-wp-mail-report.py tc-wp-prune-backups.py tc-wp-backup.py tc-wp-migrate-backups.py tc-wp-core-policy.py tc-wp-login-url.py; do
    [[ -f "/usr/local/sbin/$script" ]] && cp -a -- "/usr/local/sbin/$script" "$SAFE_DIR/"
    install -o root -g root -m 750 "$DIR/$script" "/usr/local/sbin/$script"
done
install -o root -g root -m 750 "$DIR/tc-wp-maintenance" /usr/local/sbin/tc-wp-maintenance
install -o root -g root -m 644 "$DIR/tc-wp-maintenance.service" /etc/systemd/system/tc-wp-maintenance.service
install -o root -g root -m 644 "$DIR/tc-wp-maintenance.timer" /etc/systemd/system/tc-wp-maintenance.timer
systemctl daemon-reload
printf 'Installed. Previous configuration backed up under %s\n' "$SAFE_DIR"
echo 'Timer state unchanged. Verify with:'
echo '  /usr/local/sbin/tc-wp-maintenance --check'
echo '  systemctl list-timers --all | grep tc-wp'
