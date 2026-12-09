# Nightly database backups (deploy/host/backup.sh). The server can only add
# files here; reading and restoring is done by a person with their own login.

resource "aws_s3_bucket" "backups" {
  #checkov:skip=CKV_AWS_18:Access logs cost money; the server can only write and CloudTrail records management calls
  #checkov:skip=CKV_AWS_144:Cross-region copy doubles the cost; a final copy goes to the laptop before shutdown
  #checkov:skip=CKV_AWS_145:SSE-S3 encryption is enough; a KMS key costs $1/month
  #checkov:skip=CKV2_AWS_62:No one needs an event for each nightly upload; the backup-missing alarm covers failures
  bucket_prefix = "statusbr-backups-"
  # Destroying the app must not silently delete the backups. To shut down for
  # good, set allow_destroying_backups = true and apply first (see runbook).
  force_destroy = var.allow_destroying_backups
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id
  # An overwrite keeps the old copy as a previous version.
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_policy" "backups" {
  bucket = aws_s3_bucket.backups.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.backups.arn, "${aws_s3_bucket.backups.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.backups]
}

# Keep 30 nightly backups; old versions and broken uploads go away on their own.
resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    id     = "keep-30-days"
    status = "Enabled"
    filter { prefix = "backups/" }
    expiration { days = 30 }
    noncurrent_version_expiration { noncurrent_days = 7 }
  }
  # An upload that dies halfway leaves invisible parts that are still billed.
  rule {
    id     = "abort-incomplete-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
}

# The script reads the bucket name from here (the server may read /statusbr/*).
resource "aws_ssm_parameter" "backup_bucket" {
  #checkov:skip=CKV_AWS_337:The AWS-managed key is free; a customer KMS key costs $1/month for no gain here
  name  = "/statusbr/backup-bucket"
  type  = "SecureString"
  value = aws_s3_bucket.backups.bucket
}
