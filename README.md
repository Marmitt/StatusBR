# StatusBR

A public reliability monitor for Brazilian government services. It checks
five services every 5 minutes from São Paulo and publishes whether they are
up, slow or down, with their history.

**Live: https://18-230-1-232.sslip.io** (running on AWS since 9 Dec 2026)

[![CI/CD](https://github.com/Marmitt/StatusBR/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Marmitt/StatusBR/actions/workflows/ci.yml)

![The status page: "Tudo no ar" (everything up), five services with response time, 30-day uptime and 90 daily bars](docs/img/status-page.png)

## What it does

- **Answers "is it just me?"** for gov.br, Receita Federal, Meu INSS, Correios
  and an IBGE API, in plain Portuguese, with the reason when something fails
  (timeout, DNS, certificate, server error).
- **Tells "the site is down" from "my checker is broken".** One failed check
  is shown as an isolated failure, two in a row as an outage, and a service
  that keeps failing and coming back as unstable, instead of a headline that
  swings between red and green. When the monitor itself stops, the page says
  so and the gap is shown as "no data", never as government downtime.
- **Keeps history:** 90 days of daily bars, 30-day uptime and a list of
  outages.
- **Watches itself:** if checks stop, the site stops answering, backups stop
  or the disk fills up, an alarm emails me. A dead server counts too.

## Architecture

![StatusBR on AWS: visitors reach Caddy on one EC2 server through the internet gateway; the checker calls five government services; GitHub Actions deploys through an OIDC role and Systems Manager; nightly backups go to S3; CloudWatch alarms email through SNS](docs/img/architecture.svg)

1. **Visitors** reach the page over HTTPS through the internet gateway. Caddy
   holds the certificate. The web app reads the database with a read-only
   user and caches the page for 30 seconds.
2. **Checks:** every 5 minutes (never more often, to be polite) the checker
   asks each government service and saves one row per check, with an
   insert-only user.
3. **Deploys:** a push to `main` that passes lint, tests and scans gets a
   15-minute AWS role through OIDC. Systems Manager deploys that exact commit,
   and the server rolls back by itself if the new containers are unhealthy.
   Passwords come from Parameter Store at boot. There is no SSH.
4. **Backups:** every night, `pg_dump` goes to an S3 bucket that the server
   can add to but not read or delete.
5. **Alarms:** every 5 minutes the server sends four health numbers to
   CloudWatch, and an alarm emails through SNS. A server that stops reporting
   counts as down.

Everything in AWS is Terraform, with the state in S3. The diagram is drawn by
[docs/architecture/build.py](docs/architecture/build.py) with the official
AWS Architecture Icons.

## How it is built

| Part | Choice | Why |
|---|---|---|
| Checker and page | Python 3.12, httpx, FastAPI, Jinja2 | Small, testable, one language |
| Database | Postgres 17 in a container | RDS's smallest instance is about $25/month, more than the whole budget |
| Server | One EC2 t4g.small (ARM), Docker Compose | Cheapest setup that runs everything; ARM is 20% cheaper than x86 |
| HTTPS | Caddy, Let's Encrypt, sslip.io name | Free certificate that renews itself; no domain needed |
| Infrastructure | Terraform, state in S3 with its native lock | Reproducible; no DynamoDB table needed |
| CI/CD | GitHub Actions, OIDC, Systems Manager | No AWS keys stored anywhere; no SSH |
| Alerts | CloudWatch metrics and alarms, SNS email | Inside the always-free tier |
| Backups | Nightly `pg_dump` to S3, kept 30 days | Restore tested: 235 of 235 rows |

Every choice, what was rejected and what it costs:
[docs/decisions.md](docs/decisions.md).

## CI/CD

Every pull request and every push to `main` runs the first three jobs. The
deploy runs only on `main`, and only after the other three pass.

1. **Lint and test:** Ruff and 88 pytest tests, including SQL tests against a
   real Postgres built from the project's own image, then a smoke test of the
   running container.
2. **Security scans:** pip-audit (Python packages), detect-secrets, ShellCheck,
   `terraform validate`, and checkov over Terraform, Dockerfiles and the
   workflow itself.
3. **Images:** builds the production images and scans them with Trivy.
4. **Deploy:** OIDC login, a Systems Manager command that deploys the commit
   that passed, then a check that the public page answers over HTTPS.

Third-party actions are pinned by commit SHA, and Dependabot keeps the
packages, Terraform providers and actions up to date.

## Security

- **No SSH and no stored keys.** Port 22 is closed and the SSH service is off.
  Shells go through Systems Manager, recorded in CloudTrail. GitHub gets
  15-minute credentials through OIDC.
- **The deploy role can do one thing:** run one fixed deploy command on one
  server, whose only input must be a 40-character commit id. A leaked token
  cannot run arbitrary commands.
- **Least privilege inside too.** The checker can only insert, and the web app
  can only read. The server can only add backups, not read or delete them.
  Every container runs as non-root, with a read-only filesystem and no Linux
  capabilities.
- **Secrets** are random, generated by Terraform and stored encrypted in SSM
  Parameter Store. They never appear in git or in the server's launch script.
- **Hardening:** IMDSv2 only, so containers cannot take the server's AWS
  credentials. Encrypted disks. Strict web headers (CSP, HSTS).
  Account-wide guardrails block public S3 buckets and public snapshots.

## Cost

Budget: $20/month, with AWS budget alerts at 25% and 100%.

| | Per month |
|---|---|
| t4g.small server (free trial until 31 Dec 2026) | $0 |
| Public IPv4 address | $3.65 |
| 12 GB encrypted disk | $1.82 |
| S3, CloudWatch, SNS, Systems Manager | about $0 (free tiers) |
| **Expected now** | **about $5.50** |
| **From January 2027**, on a t4g.micro | **about $15.25** |

Prices from the AWS Pricing API for sa-east-1. São Paulo costs about 60%
more than us-east-1, but checks have to come from Brazil, the way real users
reach these sites. Not used, for cost: EKS ($73/month for the control plane
alone), RDS, load balancers and NAT gateways.

## Honest limits

- **One server, no high availability.** If it dies, the page is down until
  `terraform apply` builds a new one and the latest backup is restored.
- **One location.** When a check fails, a route problem between São Paulo and
  that one site cannot always be ruled out. A second location is planned.
- **The HTTPS self-check runs on the same server**, so it cannot see a network
  problem in front of it.
- **Solo workflow:** pushes go straight to `main`, so checks run after the
  push. The deploy waits for them, so broken code never reaches the server.

## Incidents

- [AWS refused the first automatic deploy](docs/postmortems/2026-12-09-first-deploy-refused.md):
  an OIDC subject mismatch, found in 2 minutes, fixed without widening the
  trust policy.
- [The IBGE API flapped all night](docs/postmortems/2026-12-10-ibge-api-flapping.md):
  a government API failed every other request for 8½ hours behind
  Cloudflare. What the data proves from outside, and why "two failures in a
  row" split it into 27 events.

## Run it locally

Needs Docker.

```bash
cp .env.example .env        # set real passwords, then: chmod 600 .env
docker compose up -d --build
open http://127.0.0.1:8000  # first checks appear within a minute
```

Tests: `python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`,
then `.venv/bin/pytest -q`.

Deploying to AWS, backups, restores, alarms and shutting down:
[docs/runbook.md](docs/runbook.md).

## Repository

```text
checker.py, app.py, db.py   checker, status page and database connection
sites.py                    the one list of monitored services
templates/                  the page (pt-BR)
db/                         Postgres image, schema, migrations and least-privilege roles
deploy/                     Caddy, plus host scripts and systemd timers (backup, health report)
infra/bootstrap/            Terraform state bucket and free account guardrails
infra/main/                 network, server, IAM, secrets, deploys, backups, alarms
.github/                    CI/CD workflow and Dependabot
docs/                       runbook, decisions, postmortems, the architecture diagram
```

## Next

Grafana dashboards, checks from a second location, and email alerts for
people who sign up for a service. A Kubernetes version (k3s, Argo CD,
automatic rollback) is a separate project. This app does not need Kubernetes,
and that project says so.
