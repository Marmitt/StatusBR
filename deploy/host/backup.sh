#!/bin/bash
# Nightly database backup to S3, run by statusbr-backup.timer (03:00 Brasília).
#
# The server may only ADD files under backups/ in the bucket. It cannot list,
# read or delete them, so a break-in cannot wipe the backups it has made.
set -euo pipefail
REGION=sa-east-1
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
cd /opt/statusbr

BUCKET=$(aws ssm get-parameter --region "$REGION" --with-decryption \
  --name /statusbr/backup-bucket --query Parameter.Value --output text)
KEY="backups/statusbr-$(date -u +%Y-%m-%dT%H%MZ).dump"

TMP=$(mktemp /var/lib/statusbr/backup.XXXXXX)
trap 'rm -f "$TMP"' EXIT

# Row count first: the dump holds at least this many (the checker may add more).
ROWS=$($COMPOSE exec -T db psql -U statusbr -d statusbr -tAc "select count(*) from checks")

# Custom format: compressed, and pg_restore can restore it table by table.
$COMPOSE exec -T db pg_dump -U statusbr -d statusbr --format=custom > "$TMP"

# A file pg_restore cannot read is not a backup: check before uploading.
$COMPOSE exec -T db pg_restore --list < "$TMP" > /dev/null

aws s3 cp "$TMP" "s3://$BUCKET/$KEY" --region "$REGION" --only-show-errors \
  --metadata "rows=$ROWS"

# The monitor reads this to report how old the last good backup is.
date -u +%s > /var/lib/statusbr/last-backup
echo "uploaded $KEY: $(stat -c %s "$TMP") bytes, at least $ROWS rows"
