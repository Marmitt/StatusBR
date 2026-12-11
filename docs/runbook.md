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
   # Do not save plans with -out here: a saved plan contains the state,
   # passwords included, and this folder may be backed up or synced.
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

### If the deploy says "Not authorized to perform sts:AssumeRoleWithWebIdentity"

GitHub's token did not match the deploy role's trust policy. Compare what
GitHub sends with what the role expects:

```bash
gh api repos/Marmitt/StatusBR/actions/oidc/customization/sub   # sub_claim_prefix
grep -A3 'variable "github_oidc_subject_prefix"' infra/main/variables.tf
```

About 5 minutes after the failure, CloudTrail also shows the subject each
refused token carried:

```bash
aws cloudtrail lookup-events --region sa-east-1 --max-results 5 \
  --lookup-attributes AttributeKey=EventName,AttributeValue=AssumeRoleWithWebIdentity \
  --output json | jq -r '.Events[].CloudTrailEvent | fromjson
    | [.eventTime, (.errorCode // "OK"), .userIdentity.userName] | @tsv'
```

Fix the expected value; never widen it with a wildcard. See the
[postmortem](postmortems/2026-12-09-first-deploy-refused.md).

## Change the database schema

1. Add a new file in `db/init/migrations/`, numbered after the last one, for
   example `002-what-it-does.sql`. Never edit a file that has been deployed:
   add another one.
2. Make it safe to run again and safe for the code that is still running:
   `ADD COLUMN IF NOT EXISTS`, new columns nullable or with a default. To
   remove or rename a column, use two releases: first stop using it, then
   drop it.
3. Push. On every deploy the one-shot `migrate` service applies all files
   before the new web app and checker start. Each file is one transaction. If
   one fails, the deploy fails and the server goes back to the previous code.
   See the error with `docker compose logs migrate`.

New databases (a rebuilt server, the restore drill, a fresh local setup) get
every migration when they are created, from `db/init/03-migrations.sh`.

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

## Backups

Every night at about 03:00 Brasília the server runs `deploy/host/backup.sh`:
`pg_dump`, a check that `pg_restore` can read the file, and an upload to the
private backup bucket, kept for 30 days. The server can only add files there;
reading them needs your own login.

Run one now, in a shell on the server:

```bash
sudo systemctl start statusbr-backup.service
journalctl -u statusbr-backup.service -n 5 --no-pager
```

### Restore drill (monthly)

A backup that has never been restored is not a backup. On the laptop:

```bash
BUCKET=$(aws ssm get-parameter --region sa-east-1 --with-decryption \
  --name /statusbr/backup-bucket --query Parameter.Value --output text)
KEY=$(aws s3api list-objects-v2 --region sa-east-1 --bucket "$BUCKET" --prefix backups/ \
  --query 'sort_by(Contents,&LastModified)[-1].Key' --output text)
(umask 077; aws s3api get-object --region sa-east-1 --bucket "$BUCKET" --key "$KEY" \
  backups/latest.dump --query Metadata.rows)        # rows at backup time

# A brand-new database from our own image: schema and roles from db/init.
docker run -d --name statusbr-restore-test \
  -e POSTGRES_USER=statusbr -e POSTGRES_DB=statusbr \
  -e POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
  -e CHECKER_PASSWORD="$(openssl rand -hex 16)" -e WEB_PASSWORD="$(openssl rand -hex 16)" \
  -v statusbr-restore-test:/var/lib/postgresql/data \
  -v "$PWD/db/init:/docker-entrypoint-initdb.d:ro" statusbr-db:latest
docker exec -i statusbr-restore-test pg_restore -U statusbr -d statusbr --data-only --exit-on-error < backups/latest.dump
docker exec statusbr-restore-test psql -U statusbr -d statusbr \
  -c "select count(*), min(checked_at), max(checked_at) from checks"
docker stop statusbr-restore-test && docker rm statusbr-restore-test && docker volume rm statusbr-restore-test
```

The count must match the `rows` metadata. Last drill: 9 Dec 2026, 235 of 235
rows, sequence and roles intact.

### If the server is lost

`terraform apply` builds a new one with an empty database (schema and roles
from `db/init`). Then load the latest backup with `pg_restore --data-only`, as
in the drill, inside the server's `db` container.

## Alarms

The server publishes four numbers every 5 minutes (`deploy/host/monitor.sh`).
Each alarm emails when it goes bad and again when it recovers.

| Alarm | Means | Look first at |
|---|---|---|
| `statusbr-checker-stalled` | No new check for 15+ minutes, or the server stopped reporting at all | `docker compose ps`, `docker compose logs checker db`; no numbers at all: EC2 console, status checks |
| `statusbr-site-down` | The public page did not answer over HTTPS | `docker compose logs caddy web`, certificate renewal |
| `statusbr-backup-missing` | No good backup in 26 hours | `journalctl -u statusbr-backup.service` |
| `statusbr-disk-filling` | Disk over 80% | `docker system df`, `docker builder prune` |

Send a test email (it returns to its real state within minutes):

```bash
aws cloudwatch set-alarm-state --region sa-east-1 --alarm-name statusbr-site-down \
  --state-value ALARM --state-reason "test of the alert email"
```

Right after a new server starts, `statusbr-checker-stalled` is in ALARM until
the first numbers arrive (about 10 minutes): no numbers is treated as down.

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
3. Keep a final copy: download the latest backup as in the
   [restore drill](#restore-drill-monthly) and check its row count. Optionally
   also export a CSV through the tunnel ([Copy the database to the laptop](#copy-the-database-to-the-laptop)).
4. Allow the backup bucket to be deleted, then destroy the app:
   ```bash
   # in infra/main/terraform.tfvars: allow_destroying_backups = true
   terraform -chdir=infra/main apply                    # only flips that setting
   terraform -chdir=infra/main destroy                  # read the plan, then type yes
   ```
   This removes the server, its disk, its IP, the VPC, the stored passwords,
   the alarms and the backups. Costs stop within the hour.
5. Check that nothing is left: EC2 → Instances, Volumes, Elastic IPs in
   sa-east-1 should be empty. Check the bill the next day.
6. Optional: the bootstrap stack (state bucket and guardrails) costs about $0.
   Keep the guardrails. To delete the bucket, empty all its versions first.

## Security checks to repeat

```bash
.venv/bin/pip-audit -r requirements.txt
docker scout quickview local://statusbr-web:latest   # also statusbr-db, statusbr-caddy
# CI runs all of these plus ShellCheck and Trivy on every push
checkov -d . --framework terraform dockerfile --skip-path .venv
```
