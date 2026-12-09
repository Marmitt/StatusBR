# Runbook

How to run, deploy, back up, check costs and shut down StatusBR.
Commands run from the repo root unless a step says otherwise.

## Before any AWS command

```bash
aws login                      # temporary credentials; no access keys on disk
aws sts get-caller-identity    # Arn must end in :user/<name>, never :root
```

Tools on the laptop: Terraform 1.10+, Docker, AWS CLI v2, and the
[Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
for shells and port forwarding. There is no SSH.

## Run locally

```bash
cp .env.example .env                    # then set real passwords; chmod 600 .env
docker compose up -d --build
open http://127.0.0.1:8000
docker compose logs -f checker          # one round every 5 minutes
.venv/bin/pytest -q && .venv/bin/ruff check .
```

## First deploy to AWS

1. **State bucket and account guardrails** (once per account):
   ```bash
   cd infra/bootstrap && terraform init && terraform plan && terraform apply
   ```
   Note the `state_bucket` output.
2. **The app:**
   ```bash
   cd infra/main
   cp backend.hcl.example backend.hcl    # put the bucket name in it (git-ignored)
   terraform init -backend-config=backend.hcl
   terraform plan                        # read it: about 24 resources, nothing destroyed
   terraform apply
   terraform output url                  # https://<ip-with-dashes>.sslip.io
   ```
3. The server installs Docker, clones this repo and starts the containers by
   itself. The HTTPS certificate takes a minute or two after boot.
4. **Turn on automatic deploys** (once). The role ARN goes straight from
   Terraform into a GitHub secret, so the account id is never printed:
   ```bash
   R=Marmitt/StatusBR
   echo '{"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}' \
     | gh api -X PUT repos/$R/environments/production --input -
   gh api -X POST repos/$R/environments/production/deployment-branch-policies -f name=main -f type=branch
   terraform -chdir=infra/main output -raw github_deploy_role_arn | gh secret set AWS_DEPLOY_ROLE_ARN --env production
   gh variable set AWS_INSTANCE_ID --body "$(terraform -chdir=infra/main output -raw instance_id)"
   gh variable set SITE_URL --body "$(terraform -chdir=infra/main output -raw url)"
   gh variable set DEPLOY_ENABLED --body true
   ```
5. 24 hours later, check the bill (see [Costs](#costs)).

## Deploy a change

Push to `main`. The CI/CD workflow lints, tests and scans the commit; if
everything passes, it deploys exactly that commit through Systems Manager. On
the server, `infra/main/deploy.sh` rolls back to the previous commit by itself
if the new containers are not healthy, and the workflow turns red.

To deploy what is on `main` by hand: `./deploy/update.sh` (same script, same
rollback).

## Open a shell on the server

```bash
aws ssm start-session --region sa-east-1 --target "$(terraform -chdir=infra/main output -raw instance_id)"
sudo -i && cd /opt/statusbr && docker compose ps
```

Commands sent with `aws ssm send-command` run under `sh` (dash on Ubuntu),
not bash. Start them with a `#!/bin/bash` line if they use bash features such
as `set -o pipefail`.

## Copy the database to the laptop

The database listens on `127.0.0.1:5433` on the server only. A Systems Manager
tunnel brings that port to the laptop without opening anything to the internet.

```bash
# Terminal 1: keep open
aws ssm start-session --region sa-east-1 \
  --target "$(terraform -chdir=infra/main output -raw instance_id)" \
  --document-name AWS-StartPortForwardingSession \
  --parameters portNumber=5433,localPortNumber=15433

# Terminal 2
export PGPASSWORD="$(aws ssm get-parameter --region sa-east-1 --with-decryption \
  --name /statusbr/db/postgres-password --query Parameter.Value --output text)"
mkdir -p backups && chmod 700 backups
pg_dump -h 127.0.0.1 -p 15433 -U statusbr -d statusbr --table=checks -Fc \
  -f "backups/statusbr-$(date +%F).dump"
psql -h 127.0.0.1 -p 15433 -U statusbr -d statusbr \
  -c "\copy checks to 'backups/checks-$(date +%F).csv' csv header"
unset PGPASSWORD
```

The `.dump` file restores into Postgres with `pg_restore`. The `.csv` file
opens in any spreadsheet. It holds only public check results, so it is safe
to publish (for example as a GitHub release asset).

## Restore a dump

```bash
pg_restore -h <host> -p <port> -U statusbr -d statusbr --data-only backups/<file>.dump
```

Then compare row counts and `max(id)` on both sides. A backup that has never
been restored is not a backup.

## Costs

- Free: AWS Billing console → Bills, and Cost Explorer in the console.
- The Cost Explorer **API** costs $0.01 per request, so check costs in the console.
- Budget `monthly-limit` emails at 25% and 100% of $20, and when the forecast
  passes $20. Cost Anomaly Detection emails for anything over $5.
- Prices and totals: about $5.50/month until 31 Dec 2026 while t4g.small is on
  the free trial, about $15/month on t4g.micro after that.

## Before 31 Dec 2026: move to t4g.micro

1. Lower container memory limits so they fit 1 GiB (db, web, checker, caddy).
2. Set `instance_type = "t4g.micro"` and run `terraform plan`. It must say
   **update in-place**, not replace. Then `terraform apply`.
3. A change of type stops and starts the server: a few minutes of downtime,
   which the page will show as a gap. The Elastic IP keeps the address and the
   certificate the same.

## Stop everything

Order matters: save the data first, then destroy.

1. `aws login`.
2. Take screenshots of the status page and write the outage report.
3. [Copy the database to the laptop](#copy-the-database-to-the-laptop) and
   check the row count in the dump.
4. Destroy the app:
   ```bash
   terraform -chdir=infra/main destroy    # read the plan, then type yes
   ```
   This removes the server, its disk, its public IP, the VPC and the stored
   passwords. Costs stop within the hour.
5. Check that nothing is left: EC2 → Instances, Volumes, Elastic IPs in
   sa-east-1 should be empty. Check the bill the next day.
6. Optional: the bootstrap stack (state bucket and guardrails) costs about $0.
   Keep the guardrails. To delete the bucket, empty all its versions first.

## Security checks to repeat

```bash
.venv/bin/pip-audit -r requirements.txt
docker scout quickview local://statusbr-web:latest   # also statusbr-db, statusbr-caddy
checkov -d . --framework terraform dockerfile --skip-path .venv
```
