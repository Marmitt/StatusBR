#!/bin/bash
# Installs this repo's systemd timers on the server. Safe to run again: it is
# run after every deploy and by the boot script on a new server, so the
# server's scheduled jobs are versioned in git like the rest of the code.
set -euo pipefail
cd "$(dirname "$0")"
install -d -m 700 /var/lib/statusbr

changed=false
for unit in statusbr-backup.service statusbr-backup.timer \
            statusbr-monitor.service statusbr-monitor.timer \
            statusbr-collector-creds.service statusbr-collector-creds.timer; do
  if ! cmp -s "$unit" "/etc/systemd/system/$unit"; then
    install -m 644 "$unit" /etc/systemd/system/
    changed=true
  fi
done
if $changed; then systemctl daemon-reload; fi

systemctl enable --now statusbr-backup.timer statusbr-monitor.timer \
  statusbr-collector-creds.timer 2> /dev/null
echo "timers: backup $(systemctl is-active statusbr-backup.timer), monitor $(systemctl is-active statusbr-monitor.timer), collector credentials $(systemctl is-active statusbr-collector-creds.timer)"
