# StatusBR

A public reliability monitor for Brazilian government services. It checks
five services every 5 minutes from two places in São Paulo, taking turns, and
publishes whether they are up, slow or down, with their history.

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
  swings between red and green. Two places check in turns: a failure seen
  from only one of them is labelled so, and a round where every site failed
  at once is counted as the monitor's failure, not the government's. When
  the monitor stops, the page says so and the gap is shown as "no data".
- **Keeps history:** 90 days of daily bars, 30-day uptime and a list of
  outages.
- **Watches itself:** if checks stop, the site stops answering, backups stop
  or the disk fills up, an alarm emails me. A dead server counts too.

## Architecture

![StatusBR on AWS: visitors reach Caddy on one EC2 server through the internet gateway; the server's checker and a Lambda take turns checking five government services, the Lambda's results reach the server through an SQS queue; GitHub Actions deploys through an OIDC role and Systems Manager; nightly backups go to S3; CloudWatch alarms email through SNS](docs/img/architecture.svg)

1. **Visitors** reach the page over HTTPS through the internet gateway. Caddy
   holds the certificate. The web app reads the database with a read-only
   user and caches the page for 30 seconds.
2. **Checks:** each service is asked every 5 minutes in total, never more
   often, to be polite. The server's checker takes :00, :10, ... and saves one
   row per check with an insert-only user.
3. **Deploys:** a push to `main` that passes lint, tests and scans gets a
   15-minute AWS role through OIDC. Systems Manager deploys that exact commit,
   and the server rolls back by itself if the new containers are unhealthy.
   Passwords come from Parameter Store at boot. There is no SSH.
4. **Backups:** every night, `pg_dump` goes to an S3 bucket that the server
   can add to but not read or delete.
5. **Alarms:** every 5 minutes the server sends four health numbers to
   CloudWatch, and an alarm emails through SNS. A server that stops reporting
   counts as down.
6. **Second location:** EventBridge Scheduler starts a Lambda at :05, :15, ...
   It runs outside the VPC, so it needs no NAT gateway, and puts each round on
   an SQS queue. The collector on the server long-polls the queue with a
   queue-only role that lasts one hour, saves each round, then deletes it. A
   unique key makes a message delivered twice harmless. A message refused
   three times goes to a dead-letter queue, and an alarm.

Everything in AWS is Terraform, with the state in S3. The diagram is drawn by
[docs/architecture/build.py](docs/architecture/build.py) with the official
AWS Architecture Icons.

## How it is built

| Part | Choice | Why |
|---|---|---|
| Checker and page | Python 3.12, httpx, FastAPI, Jinja2 | Small, testable, one language |
| Database | Postgres 17 in a container | RDS's smallest instance is about $25/month, more than the whole budget |
| Server | One EC2 t4g.micro (ARM, 1 GiB), Docker Compose | Cheapest setup that runs everything (measured: 2% CPU, about 470 MiB of memory in use); ARM is 20% cheaper than x86 |
| Second location | Lambda (ARM), EventBridge Scheduler, SQS | About 7 seconds of work every 10 minutes: 1% of Lambda's free tier. A second server would cost $10+/month |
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

1. **Lint and test:** Ruff and 166 pytest tests, including SQL tests against a
   real Postgres built from the project's own image, then a smoke test of the
   running container.
2. **Security scans:** pip-audit (Python packages, the Lambda's too),
   detect-secrets, ShellCheck, a reproducible build of the Lambda package,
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
  The Lambda can only send to its queue, and only the collector can read
  from it (a queue policy, HTTPS only). The collector never sees the server's
  own role: a host timer hands it credentials for that one queue, valid for
  an hour.
  Every container runs as non-root, with a read-only filesystem and no Linux
  capabilities.
- **Secrets** are random, generated by Terraform and stored encrypted in SSM
  Parameter Store. They never appear in git or in the server's launch script.
- **Hardening:** IMDSv2 only, so containers cannot take the server's AWS
  credentials. Encrypted disks. Strict web headers (CSP, HSTS).
  Account-wide guardrails block public S3 buckets and public snapshots.

## Cost

Budget: $20/month, with AWS budget emails at 25%, 100% and when the forecast
passes 100%. AWS has no hard spending cap, so there is an emergency brake: at
$19 of real spend, an AWS Budgets action stops the server by itself. It reacts
a few hours late, and the disk and IP keep billing (about $0.20/day).

| | Per month |
|---|---|
| t4g.micro server ($0.0134/hour; the t4g.small free trial ended on 31 Dec 2026) | $9.78 |
| Public IPv4 address | $3.65 |
| 12 GB encrypted disk | $1.82 |
| S3, CloudWatch, SNS, Systems Manager | about $0 (free tiers) |
| Lambda, SQS, EventBridge Scheduler (second location) | $0 (free tiers; about $0.70 at full price) |
| **Expected per month** | **about $15.25**, before tax |

Prices from the AWS Pricing API for sa-east-1. São Paulo costs about 60%
more than us-east-1, but checks have to come from Brazil, the way real users
reach these sites. Not used, for cost: EKS ($73/month for the control plane
alone), RDS, load balancers and NAT gateways.

## Honest limits

- **One server, no high availability.** If it dies, the page is down until
  `terraform apply` builds a new one and the latest backup is restored.
- **Two places, one city.** Both checkers run in AWS São Paulo. That catches
  a broken checker, but not a problem in AWS's own São Paulo network; a
  checker outside AWS would. The collector reaches the queue over the
  internet, so if the server is down, the Lambda's results wait in the queue
  (4 days) instead of reaching the page.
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
probe.py                    the check itself, shared by the server and the Lambda
lambda_handler.py           the second location: checks, then one queue message
collector.py                saves the Lambda's results from the queue, once
sites.py                    the one list of monitored services
templates/                  the page (pt-BR)
db/                         Postgres image, schema, migrations and least-privilege roles
deploy/                     Caddy, the Lambda package build, host scripts and timers
infra/bootstrap/            Terraform state bucket and free account guardrails
infra/main/                 network, server, IAM, secrets, deploys, backups, alarms,
                            second location, budget brake
.github/                    CI/CD workflow and Dependabot
docs/                       runbook, decisions, postmortems, the architecture diagram
```

## Next

Grafana dashboards, and email alerts for people who sign up for a service. A Kubernetes version (k3s, Argo CD,
automatic rollback) is a separate project. This app does not need Kubernetes,
and that project says so.
