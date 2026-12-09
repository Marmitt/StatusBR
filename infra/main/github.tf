# Lets GitHub Actions deploy without any AWS key stored in GitHub.
#
# How it works: when the deploy job runs, GitHub signs a short-lived token
# (OIDC) that says "repo X, environment production". AWS checks the signature
# and the claims below, then hands out credentials that expire in 15 minutes.
# Nothing long-lived exists that could leak.

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "github_deploy" {
  name                 = "statusbr-github-deploy"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          # Only jobs in this repo that use the "production" environment, which
          # GitHub only allows from the main branch. Not forks, not pull requests.
          "token.actions.githubusercontent.com:sub" = "${var.github_oidc_subject_prefix}:environment:production"
        }
      }
    }]
  })
}

# The only thing GitHub may do: run the deploy document, on this one server.
# It cannot open a shell, run other commands, read secrets or create anything.
resource "aws_iam_role_policy" "github_deploy" {
  name = "statusbr-deploy-only"
  role = aws_iam_role.github_deploy.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "RunOnlyTheDeployDocumentOnOnlyThisServer"
        Effect   = "Allow"
        Action   = "ssm:SendCommand"
        Resource = [aws_ssm_document.deploy.arn, aws_instance.server.arn]
      },
      {
        # Reading a command's result has no resource-level permission in AWS.
        Sid      = "ReadDeployResult"
        Effect   = "Allow"
        Action   = ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations"]
        Resource = "*"
      },
    ]
  })
}

# A fixed script with one input: the commit to deploy, checked by a pattern.
# Compare with AWS-RunShellScript, which would run any command as root.
resource "aws_ssm_document" "deploy" {
  name            = "statusbr-deploy"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Deploy one commit of StatusBR; roll back if it is not healthy"
    parameters = {
      commit = {
        type           = "String"
        description    = "Full 40-character git commit id that passed CI"
        allowedPattern = "^[0-9a-f]{40}$"
      }
    }
    mainSteps = [{
      action = "aws:runShellScript"
      name   = "deploy"
      inputs = {
        timeoutSeconds = "900"
        runCommand     = split("\n", file("${path.module}/deploy.sh"))
      }
    }]
  })
}
