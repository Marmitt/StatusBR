# Account-wide safety nets. All free. They live in the bootstrap stack, not in
# infra/main, so `terraform destroy` on the app does not switch them off.
#
# Each one catches a mistake made anywhere in the account, including by hand
# in the console, not only in this project's code.

# No S3 bucket in this account can be made public, even by a wrong policy.
resource "aws_s3_account_public_access_block" "account" {
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Any new disk in sa-east-1 is encrypted, even if someone forgets to ask for it.
# (infra/main already sets encrypted = true; this covers everything else.)
resource "aws_ebs_encryption_by_default" "on" {
  enabled = true
}

# Disk snapshots (backups) can never be shared publicly. A public snapshot is
# a full copy of the database that anyone can mount.
resource "aws_ebs_snapshot_block_public_access" "on" {
  state = "block-all-sharing"
}

# Reports any bucket, role or key in this account that someone outside it can use.
resource "aws_accessanalyzer_analyzer" "account" {
  analyzer_name = "statusbr-account"
  type          = "ACCOUNT" # the external-access analyzer: free
}

# Long passwords and no reuse. No forced expiry: NIST SP 800-63B advises against
# it, because it pushes people to predictable passwords. MFA is already on.
resource "aws_iam_account_password_policy" "strict" {
  #checkov:skip=CKV_AWS_9:No forced expiry, following NIST SP 800-63B; MFA is enforced
  minimum_password_length        = 14
  require_lowercase_characters   = true
  require_uppercase_characters   = true
  require_numbers                = true
  require_symbols                = true
  password_reuse_prevention      = 24
  allow_users_to_change_password = true # pragma: allowlist secret
}
