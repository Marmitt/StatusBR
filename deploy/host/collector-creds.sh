#!/bin/bash
# Every 30 minutes (statusbr-collector-creds.timer): fresh AWS credentials for
# the collector container, valid for 1 hour, from a role that can only read and
# delete messages on the Lambda results queue (statusbr-collector, Terraform).
#
# Why not let the container use the server's own role: that role can read the
# database passwords, so containers are kept away from it (instance metadata
# hop limit 1). This script runs on the host, where the server's role is
# available, and hands the container only the narrow one. A leaked copy can
# read our check results for an hour at most, and nothing else.
#
# The file lives in /run (memory only, gone at reboot), readable by root and
# the collector's user only. It is replaced in one step (write, then rename),
# so the collector never reads half a file. The folder is mounted into the
# container, not the file: a mounted single file keeps pointing at the old copy
# after a rename.
set -euo pipefail
REGION=sa-east-1
ROLE_NAME=statusbr-collector
DIR=/run/statusbr-collector
COLLECTOR_UID=10001 # the collector container's user (docker-compose.prod.yml)

# The account id is looked up, so it is never written in the repo.
account=$(aws sts get-caller-identity --region "$REGION" --query Account --output text)

install -d "$DIR"
chown root:"$COLLECTOR_UID" "$DIR"
chmod 750 "$DIR"

tmp=$(mktemp "$DIR/.credentials.XXXXXX") # created 600, root only
trap 'rm -f "$tmp"' EXIT
# The JSON shape boto3's credential_process expects: Version 1 + four fields.
aws sts assume-role --region "$REGION" \
  --role-arn "arn:aws:iam::$account:role/$ROLE_NAME" \
  --role-session-name statusbr-collector --duration-seconds 3600 \
  --query '{Version: `1`, AccessKeyId: Credentials.AccessKeyId, SecretAccessKey: Credentials.SecretAccessKey, SessionToken: Credentials.SessionToken, Expiration: Credentials.Expiration}' \
  --output json > "$tmp"
chown root:"$COLLECTOR_UID" "$tmp"
chmod 440 "$tmp"
mv -f "$tmp" "$DIR/credentials.json"
trap - EXIT
# Only the expiry is printed: never the keys.
grep -o '"Expiration": "[^"]*"' "$DIR/credentials.json"
