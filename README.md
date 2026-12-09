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
  is shown as an isolated failure, two in a row as an outage. When the monitor
  itself stops, the page says so and the gap is shown as "no data", never as
  government downtime.
- **Keeps history:** 90 days of daily bars, 30-day uptime and a list of
  outages.
- **Watches itself:** if checks stop, the site stops answering, backups stop
  or the disk fills up, an alarm emails me. A dead server counts too.

## Architecture

```mermaid
flowchart TB
    visitor(["Visitor"])
    gov["5 government services"]
    me(["Me"])

    subgraph github["GitHub"]
        actions["Actions<br/>lint · test · scan"]
    end

    subgraph aws["AWS sa-east-1 (São Paulo)"]
        subgraph ec2["EC2 t4g.small · Docker Compose · only ports 80 and 443 open, no SSH"]
            caddy["Caddy<br/>HTTPS, Let's Encrypt"]
            web["web<br/>FastAPI, read-only DB user"]
            checker["checker<br/>every 5 min, insert-only DB user"]
            db[("Postgres 17")]
            timers["systemd timers<br/>nightly backup · health report"]
        end
        ssm["Systems Manager<br/>deploy command · secrets"]
        s3[("S3<br/>append-only backups")]
        cw["CloudWatch<br/>4 metrics · 4 alarms"]
        sns["SNS"]
    end

    visitor -->|HTTPS| caddy --> web --> db
    checker -->|"HTTPS GET"| gov
    checker --> db
    timers -->|pg_dump| s3
    timers -->|every 5 min| cw -->|alarm| sns -->|email| me
    me -->|git push| actions
    actions -->|"OIDC, 15-minute role"| ssm
    ssm -->|"deploy one commit, roll back if unhealthy"| ec2
```

- **Checks:** the checker asks each site once every 5 minutes (never more
  often, to be polite) and writes one row per check. It can only insert.
- **Page:** FastAPI reads the rows (read-only user), works out uptime,
  outages and gaps in SQL, and caches the result for 30 seconds. Caddy adds
  HTTPS.
- **Deploys:** a push to `main` is linted, tested and scanned. If it passes,
  GitHub gets 15-minute AWS credentials through OIDC and asks Systems Manager
  to deploy that exact commit. The server rolls back by itself if the new
  containers are unhealthy.
- **Everything in AWS is Terraform**, with the state in S3.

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

1. **Lint and test:** Ruff and 61 pytest tests, including SQL tests against a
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
  Every container runs as non-root. The three that face the network (Caddy,
  web, checker) also have read-only filesystems and no Linux capabilities.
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
db/                         Postgres image, schema and least-privilege roles
deploy/                     Caddy, plus host scripts and systemd timers (backup, health report)
infra/bootstrap/            Terraform state bucket and free account guardrails
infra/main/                 network, server, IAM, secrets, deploys, backups, alarms
.github/                    CI/CD workflow and Dependabot
docs/                       runbook, decisions, postmortems
```

## Next

Grafana dashboards, checks from a second location, and email alerts for
people who sign up for a service. A Kubernetes version (k3s, Argo CD,
automatic rollback) is a separate project. This app does not need Kubernetes,
and that project says so.
