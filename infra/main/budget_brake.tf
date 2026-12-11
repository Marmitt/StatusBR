# Emergency brake: when this month's ACTUAL cost reaches 95% of the budget
# ($19 of $20), AWS Budgets stops the server by itself.
#
# AWS has no hard spending cap. Budgets only email, unless an action like this
# one is attached. What it does and does not do:
# - Stops the instance: the page and the server's checker go offline, and the
#   cost that can grow without limit (traffic out of the public page, if
#   someone hammered it) stops. Data is kept: the disk stays.
# - The disk and the public IPv4 still bill while stopped (~$0.18/day), and
#   the Lambda keeps running (~$0.02/day at most). So it caps, not zeroes.
# - Billing data reaches Budgets a few times a day, so the brake reacts hours
#   late. That is why it fires at 95%, not 100%. A normal month here is about
#   $17.50 with tax (notes/aws-plan.md), so it does not fire by itself.
# - Restarting is manual, after reading the bill (docs/runbook.md).
#
# Cost: $0. The first 62 "action-enabled budget-days" a month are free (2
# budgets x 31 days); this is 1 budget. Priced from the AWS Price List API.
#
# The budget itself ("monthly-limit", $20, emails at 25%/100%/forecast) was
# created by hand in the console on day 1, before Terraform; the action is
# attached to it by name.

variable "budget_name" {
  type    = string
  default = "monthly-limit"
}

# Same structure as AWS's own managed policy for this
# (AWSBudgetsActions_RolePolicyForResourceAdministrationWithSSM), narrowed:
# stop only (no start), and only our one instance.
resource "aws_iam_role" "budget_brake" {
  name = "statusbr-budget-brake"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "budgets.amazonaws.com" }
      Action    = "sts:AssumeRole"
      # Only budgets in this account may use it (confused deputy prevention).
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:budgets::${data.aws_caller_identity.current.account_id}:budget/*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "budget_brake" {
  name = "statusbr-stop-server"
  role = aws_iam_role.budget_brake.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Budgets runs the AWS-StopEC2Instance automation in Systems Manager...
        Sid    = "RunTheStopAutomation"
        Effect = "Allow"
        Action = "ssm:StartAutomationExecution"
        Resource = [
          "arn:aws:ssm:${var.region}:*:document/AWS-StopEC2Instance",
          "arn:aws:ssm:${var.region}:*:automation-definition/AWS-StopEC2Instance:*",
          "arn:aws:ssm:${var.region}:*:automation-execution/*",
        ]
      },
      {
        # ...which stops our server, and only through Systems Manager.
        Sid       = "StopOurServerOnly"
        Effect    = "Allow"
        Action    = "ec2:StopInstances"
        Resource  = aws_instance.server.arn
        Condition = { "ForAnyValue:StringEquals" = { "aws:CalledVia" = ["ssm.amazonaws.com"] } }
      },
      {
        # Waits for "stopped". Describe calls cannot be limited to one instance.
        Sid       = "WatchItStop"
        Effect    = "Allow"
        Action    = "ec2:DescribeInstanceStatus"
        Resource  = "*"
        Condition = { "ForAnyValue:StringEquals" = { "aws:CalledVia" = ["ssm.amazonaws.com"] } }
      },
    ]
  })
}

resource "aws_budgets_budget_action" "stop_server" {
  # Budgets must tell someone when it acts; skipped if no email is set.
  count              = var.alert_email == "" ? 0 : 1
  budget_name        = var.budget_name
  action_type        = "RUN_SSM_DOCUMENTS"
  approval_model     = "AUTOMATIC" # no one has to click: it may happen at night
  notification_type  = "ACTUAL"    # real spend, not the forecast
  execution_role_arn = aws_iam_role.budget_brake.arn

  action_threshold {
    action_threshold_type  = "PERCENTAGE"
    action_threshold_value = 95
  }

  definition {
    ssm_action_definition {
      action_sub_type = "STOP_EC2_INSTANCES"
      instance_ids    = [aws_instance.server.id]
      region          = var.region
    }
  }

  subscriber {
    address           = var.alert_email
    subscription_type = "EMAIL"
  }
}
