#!/bin/bash
# Update the server to the latest code on GitHub, from your laptop.
# Uses Systems Manager: no SSH, no open port. Run from the repo root.
set -euo pipefail
REGION=sa-east-1
ID=$(terraform -chdir=infra/main output -raw instance_id)
CMD='cd /opt/statusbr && git pull --ff-only && docker compose -f docker-compose.yml -f docker-compose.prod.yml build --pull && docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d && docker compose ps'
CID=$(aws ssm send-command --region "$REGION" --instance-ids "$ID" \
  --document-name AWS-RunShellScript --parameters "commands=[\"$CMD\"]" \
  --query Command.CommandId --output text)
echo "Sent ($CID). Waiting..."
aws ssm wait command-executed --region "$REGION" --command-id "$CID" --instance-id "$ID" || true
aws ssm get-command-invocation --region "$REGION" --command-id "$CID" --instance-id "$ID" \
  --query '[Status, StandardOutputContent, StandardErrorContent]' --output text
