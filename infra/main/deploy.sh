#!/bin/bash
# Runs on the server, as root, through the "statusbr-deploy" Systems Manager
# document (see github.tf). Systems Manager replaces the commit placeholder
# below, and only accepts a 40-character hex commit id, so nothing else can be
# injected into this script.
#
# Deploys exactly the commit that passed CI. If the new version does not come
# up healthy, it goes back to the commit that was running and fails, so the
# pipeline turns red and the site stays up.
set -euo pipefail

COMMIT="{{ commit }}"
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
# Docker attaches a provenance record with a timestamp to each image by default,
# so every rebuild got a new image id and every deploy restarted all containers,
# the database too. The record helps verify images pulled from a registry; ours
# never leave this server. Without it, unchanged services keep running.
export BUILDX_NO_DEFAULT_ATTESTATIONS=1
cd /opt/statusbr

PREVIOUS=$(git rev-parse HEAD)
echo "running: $PREVIOUS"
echo "deploying: $COMMIT"

git fetch --quiet --depth 1 origin "$COMMIT"
git checkout --quiet --detach FETCH_HEAD

if $COMPOSE build --pull --quiet && $COMPOSE up -d --wait --wait-timeout 180; then
  $COMPOSE ps
  # Old images would slowly fill the 12 GB disk.
  docker image prune -f > /dev/null
  # The server's scheduled jobs (backup, health metrics) come from the repo too.
  bash deploy/host/setup.sh
  echo "deployed $COMMIT"
else
  echo "new version is not healthy: rolling back to $PREVIOUS" >&2
  git checkout --quiet --detach "$PREVIOUS"
  $COMPOSE build --quiet && $COMPOSE up -d --wait --wait-timeout 180
  $COMPOSE ps
  exit 1
fi
