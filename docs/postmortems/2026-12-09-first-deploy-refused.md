# Postmortem: AWS refused the first automatic deploy

| | |
|---|---|
| Date | 9 Dec 2026 |
| Duration | 4 min 41 s, from the first refused login to the successful deploy |
| Impact | None for visitors. One release waited 5 minutes. |
| Severity | Low: the pipeline was blocked, the site was not |
| Status | Resolved, actions done |

Blameless format: it describes what the system and the process allowed, not
who to blame. Times are UTC (Brasília is UTC−3).

## Summary

The first push after automatic deploys were switched on failed at the first
step of the deploy job. GitHub Actions could not get AWS credentials: the
IAM role's trust policy expected the OIDC token to say it came from
`repo:Marmitt/StatusBR`, but GitHub identifies this repository by its
**immutable** subject, `repo:Marmitt@26420432/StatusBR@1488829446`. The
strings did not match, so AWS refused, as designed. The fix was a one-line
change to the trust policy, applied with Terraform two minutes after the
failure.

## Impact

- **Visitors:** none. The deploy failed before it had any credentials, so
  nothing reached the server. The page kept serving the version installed at
  boot, and the checker kept running.
- **Releases:** commit `f8850f3` waited 5 minutes and was deployed together
  with the fix.
- **Security:** none. A refused login is the trust policy working.

## Timeline

| Time (UTC) | Event |
|---|---|
| 16:25 | Server live on AWS. |
| 16:25–16:33 | GitHub environment, secret and variables set; `DEPLOY_ENABLED=true` switches deploys on. |
| 16:33:00 | Push of `f8850f3`. Lint, tests and scans start. |
| 16:34:38 | All checks pass; the deploy job starts. |
| 16:34:40 | First `AssumeRoleWithWebIdentity` call refused: "Not authorized". |
| 16:35:17 | The action gives up after 12 attempts. **Detected:** the workflow turns red. |
| ~16:35 | CloudTrail checked for the refused calls: nothing there yet. |
| ~16:36 | `gh api repos/Marmitt/StatusBR/actions/oidc/customization/sub` shows `use_immutable_subject: true`. **Cause found.** |
| 16:36:40 | Trust policy updated with `terraform apply` (1 resource changed in place, nothing else). |
| 16:36:49 | Fix pushed as `1118673`. Checks run again. |
| 16:38:22 | `AssumeRoleWithWebIdentity` succeeds. |
| 16:39:21 | Deploy finished; public health check passes. **Resolved.** |

## Root cause

GitHub's OIDC token carries a `sub` (subject) claim saying where the job runs.
The deploy role only trusts one exact subject, so that only this repository's
`production` environment, which only accepts `main`, can deploy.

I wrote the expected subject in the classic format from documentation
examples:

```text
repo:Marmitt/StatusBR:environment:production
```

This repository issues the immutable format, which adds the numeric ids of
the owner and of the repository:

```text
repo:Marmitt@26420432/StatusBR@1488829446:environment:production
```

I never checked which format the repository actually uses before switching
deploys on.

### Why the checks did not catch it

- `terraform validate` and checkov check that the policy is well formed and
  not too broad. They cannot know what a real GitHub token will contain.
- Deploys were off on purpose until the server was live, so the first real
  token was the first test. That ordering was right; it only meant the test
  happened in the pipeline.

### Why it took two minutes, not one

- The error does not say which condition of the trust policy failed: STS
  gives the same "Not authorized" for any of them. That tells an attacker
  nothing, and the operator nothing either.
- CloudTrail was checked about one minute after the failure and showed no
  event. CloudTrail delivers events after an average of about 5 minutes. When
  they arrived, each of the 12 refused calls showed the exact subject the
  token carried, in `userIdentity.userName`. That would have answered the
  question without guessing.

## What went well

- **It failed closed.** No credentials meant no access: nothing half-deployed,
  nothing to roll back.
- **The trust policy stayed exact.** The quick "fix" for this error is a
  wildcard such as `repo:Marmitt/*`. It would not have matched here, and in
  general it lets any branch, any workflow or any repo of the owner deploy.
  The fix changed the expected string and nothing else.
- **The fix took the normal path:** Terraform plan (1 in-place change, read
  before applying), commit, the same checks, the same deploy.
- **The immutable format is better.** If this repository were deleted and
  someone recreated `Marmitt/StatusBR`, the new repository would have a
  different id, and its tokens could not assume the role.

## What went badly

- The subject format was assumed, not read from the source.
- CloudTrail was checked too early, and the empty result was briefly read as
  "the call never reached AWS".

## Action items

| Action | Status |
|---|---|
| Make the subject prefix a Terraform variable, defaulting to the immutable format (`github_oidc_subject_prefix`) | Done, `1118673` |
| Runbook: how to diagnose this error, using GitHub's API and CloudTrail | Done |
| A separate "test the login" workflow before enabling deploys | Not planned: the deploy's first step is that test, and it fails safely |

## Lessons

1. When STS refuses an OIDC login, compare the token's real claims with the
   trust policy's conditions. Read the claims from the source (the GitHub API,
   or CloudTrail after a few minutes), not from examples.
2. Never widen a trust policy to make an error go away. Make it match exactly.
3. An empty audit log right after an event is not evidence. Check how long
   the log takes to arrive.
