#!/bin/bash
# Update the server to the latest code on GitHub, from your laptop.
# Uses Systems Manager: no SSH, no open port. Run from the repo root.
set -euo pipefail
REGION=sa-east-1
ID=$(terraform -chdir=infra/main output -raw instance_id)
# Same path as the pipeline: the statusbr-deploy document, with the commit that
# is on GitHub's main right now (push first). It rolls back if unhealthy.
git fetch --quiet origin main
COMMIT=$(git rev-parse origin/main)
CID=$(aws ssm send-command --region "$REGION" --instance-ids "$ID" \
  --document-name statusbr-deploy --parameters "commit=$COMMIT" \
  --query Command.CommandId --output text)
echo "Deploying $COMMIT ($CID). Waiting..."
aws ssm wait command-executed --region "$REGION" --command-id "$CID" --instance-id "$ID" || true
aws ssm get-command-invocation --region "$REGION" --command-id "$CID" --instance-id "$ID" \
  --query '[Status, StandardOutputContent, StandardErrorContent]' --output text
