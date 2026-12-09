#!/bin/bash
# Every 5 minutes (statusbr-monitor.timer): publish four health numbers to
# CloudWatch. Alarms email us when a number goes bad, and also when the numbers
# stop arriving, which means the server itself is down. This is the part that
# watches the watcher.
#
# No `set -e`: a failed measurement becomes a bad value, and is still sent.
set -uo pipefail
REGION=sa-east-1
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
# No set -e here, so stop explicitly: in the wrong folder every number is wrong.
cd /opt/statusbr || exit 1
SITE_HOST=$(grep '^SITE_HOST=' .env | cut -d= -f2)

# Minutes since the newest check; 999 if the database does not answer.
age=$($COMPOSE exec -T db psql -U statusbr -d statusbr -tAc \
  "select coalesce(floor(extract(epoch from now() - max(checked_at)) / 60), 999)::int from checks" 2>/dev/null)
[[ "$age" =~ ^[0-9]+$ ]] || age=999

# 1 if the public page answers over HTTPS (Caddy, certificate and app).
if curl -fsS -m 10 -o /dev/null "https://$SITE_HOST/healthz"; then site=1; else site=0; fi

disk=$(df --output=pcent / | tail -1 | tr -dc '0-9')

# Hours since the last good backup; 999 if there has never been one.
if [ -f /var/lib/statusbr/last-backup ]; then
  backup=$(( ($(date -u +%s) - $(cat /var/lib/statusbr/last-backup)) / 3600 ))
else
  backup=999
fi

aws cloudwatch put-metric-data --region "$REGION" --namespace StatusBR --metric-data \
  "MetricName=CheckAgeMinutes,Value=$age" \
  "MetricName=SiteHealthy,Value=$site" \
  "MetricName=DiskUsedPercent,Value=$disk,Unit=Percent" \
  "MetricName=BackupAgeHours,Value=$backup"
echo "check age ${age} min, site ${site}, disk ${disk}%, backup ${backup} h"
