# New random database passwords for the server, stored encrypted in
# SSM Parameter Store (standard parameters are free). They also end up in the
# Terraform state, which is why the state bucket is private and encrypted.

resource "random_password" "db" {
  for_each = toset(["postgres", "checker", "web"])
  length   = 40
  special  = false
}

resource "aws_ssm_parameter" "db" {
  #checkov:skip=CKV_AWS_337:The AWS-managed key is free; a customer KMS key costs $1/month for no gain here
  for_each = random_password.db
  name     = "/statusbr/db/${each.key}-password"
  type     = "SecureString"
  value    = each.value.result
}
