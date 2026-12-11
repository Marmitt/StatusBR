# The second checking location: AWS Lambda, outside our server and its VPC.
#
#   EventBridge Scheduler (:05, :15, ...) -> Lambda "statusbr-checker"
#     -> SQS "statusbr-lambda-results" -> collector container on the server
#        (1-hour credentials of the "statusbr-collector" role) -> Postgres
#
# The server checks at :00, :10, ...; together each site is checked once every
# 5 minutes, never more often. The Lambda never reaches the database: results
# wait in the queue, so a server outage loses nothing for 4 days.
#
# Cost: inside the always-free tiers (Lambda 1M requests + 400k GB-s, SQS 1M
# requests, Scheduler 14M invocations a month). About 4,400 runs and 140k SQS
# requests a month. Logs: a few MB, kept 14 days.
#
# Outside the VPC on purpose: inside, the function would need a NAT gateway
# (about $35/month) to reach the sites. It needs no private resource.

variable "lambda_checker_enabled" {
  type        = bool
  description = "Run the Lambda checker on its schedule. Turned on at the cutover, when the server moves to checking every 10 minutes (docs/runbook.md)."
  default     = false
}

locals {
  # Built by deploy/lambda/build.py; plan fails if it is missing, on purpose.
  lambda_zip  = "${path.module}/../../build/checker-lambda.zip"
  results_age = 4 * 24 * 3600 # seconds; collector.MAX_AGE allows 4 days + 1 h
}

# ---------- the queue ----------

resource "aws_sqs_queue" "lambda_results" {
  #checkov:skip=CKV2_AWS_73:SQS-managed encryption (free) instead of a customer KMS key ($1/month); messages are check results that end up public on the page
  name                       = "statusbr-lambda-results"
  sqs_managed_sse_enabled    = true
  message_retention_seconds  = local.results_age
  visibility_timeout_seconds = 60 # a message being saved is hidden this long
  receive_wait_time_seconds  = 20 # long polling, like collector.WAIT_SECONDS
  # A message the collector refuses or cannot save 3 times moves aside, to wait
  # for a human instead of being retried forever.
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.lambda_results_dead.arn
    maxReceiveCount     = 3
  })
}

resource "aws_sqs_queue" "lambda_results_dead" {
  #checkov:skip=CKV2_AWS_73:Same as the main queue
  name                      = "statusbr-lambda-results-dead"
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 14 * 24 * 3600 # the maximum: time to look at it
}

resource "aws_sqs_queue_redrive_allow_policy" "lambda_results_dead" {
  queue_url = aws_sqs_queue.lambda_results_dead.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.lambda_results.arn]
  })
}

# Who may do what on the queue, on top of each role's own policy: only the
# Lambda's role may send, only the collector's role may read and delete, and
# only over HTTPS. So even another role in this account with broad SQS rights
# cannot slip fake results in or take real ones out.
resource "aws_sqs_queue_policy" "lambda_results" {
  queue_url = aws_sqs_queue.lambda_results.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "OnlyTheLambdaSends"
        Effect    = "Deny"
        Principal = "*"
        Action    = "sqs:SendMessage"
        Resource  = aws_sqs_queue.lambda_results.arn
        Condition = { ArnNotEquals = { "aws:PrincipalArn" = aws_iam_role.lambda_checker.arn } }
      },
      {
        Sid       = "OnlyTheCollectorReads"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource  = aws_sqs_queue.lambda_results.arn
        Condition = { ArnNotEquals = { "aws:PrincipalArn" = aws_iam_role.collector.arn } }
      },
      {
        Sid       = "HttpsOnly"
        Effect    = "Deny"
        Principal = "*"
        Action    = "sqs:*"
        Resource  = aws_sqs_queue.lambda_results.arn
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
    ]
  })
}

# ---------- the function ----------

resource "aws_iam_role" "lambda_checker" {
  name = "statusbr-lambda-checker"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# Send to one queue, write to one log group. Nothing else.
resource "aws_iam_role_policy" "lambda_checker" {
  name = "statusbr-lambda-checker"
  role = aws_iam_role.lambda_checker.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "SendResults"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = aws_sqs_queue.lambda_results.arn
      },
      {
        # The group is created below with a retention, so no CreateLogGroup.
        Sid      = "WriteOwnLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.lambda_checker.arn}:*"
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "lambda_checker" {
  #checkov:skip=CKV_AWS_158:Log lines are public check results; a customer KMS key costs $1/month
  #checkov:skip=CKV_AWS_338:14 days is enough to debug; a year of logs is not needed for this project
  name              = "/aws/lambda/statusbr-checker"
  retention_in_days = 14
}

resource "aws_lambda_function" "checker" {
  #checkov:skip=CKV_AWS_117:Outside the VPC on purpose: inside, reaching the sites would need a NAT gateway (~$35/month); it uses no private resource
  #checkov:skip=CKV_AWS_116:Runs are not retried (would re-check the sites); a failed run raises the statusbr-lambda-errors alarm instead of a dead-letter queue
  #checkov:skip=CKV_AWS_115:Reserved concurrency would cut into the account's 10 (new-account quota) and AWS refuses that; one run every 10 minutes, each under 2 minutes, never overlaps
  #checkov:skip=CKV_AWS_50:X-Ray tracing adds cost and nothing for five HTTP requests a run
  #checkov:skip=CKV_AWS_173:The only variable is the queue URL, not a secret; Lambda encrypts it at rest with its AWS-managed key anyway
  #checkov:skip=CKV_AWS_272:Code signing not set up; the zip is built from reviewed code with hash-pinned packages and is byte-reproducible (deploy/lambda/build.py)
  function_name    = "statusbr-checker"
  description      = "StatusBR second location: checks the sites, sends each round to SQS"
  role             = aws_iam_role.lambda_checker.arn
  runtime          = "python3.12"
  architectures    = ["arm64"] # Graviton: cheaper per second, like the server
  handler          = "lambda_handler.handler"
  filename         = local.lambda_zip
  source_code_hash = filebase64sha256(local.lambda_zip)
  memory_size      = 128
  # 5 sites one after another, each up to 10 s to connect and 10 s to answer.
  timeout = 120
  environment {
    variables = { QUEUE_URL = aws_sqs_queue.lambda_results.url }
  }
  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.lambda_checker.name
  }
  depends_on = [aws_iam_role_policy.lambda_checker]
}

# Never retry a failed run: a retry would check the sites again, closer than
# 5 minutes to the previous check. A failure raises an alarm instead.
resource "aws_lambda_function_event_invoke_config" "checker" {
  function_name                = aws_lambda_function.checker.function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 300
}

# ---------- the schedule ----------

resource "aws_iam_role" "scheduler" {
  name = "statusbr-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
      # Only schedules in this account may use the role (confused deputy).
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  name = "statusbr-invoke-checker"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.checker.arn
    }]
  })
}

resource "aws_scheduler_schedule" "lambda_checker" {
  #checkov:skip=CKV_AWS_297:The schedule carries no data (empty input), so a customer KMS key ($1/month) would protect nothing; AWS encrypts it with its own key anyway
  name  = "statusbr-lambda-checker"
  state = var.lambda_checker_enabled ? "ENABLED" : "DISABLED"
  # Minute 5 of every 10: :05, :15, ..., :55. The server takes :00, :10, ...
  schedule_expression = "cron(5/10 * * * ? *)"
  flexible_time_window {
    mode = "OFF" # on the minute, or the 5-minute spacing would drift
  }
  target {
    arn      = aws_lambda_function.checker.arn
    role_arn = aws_iam_role.scheduler.arn
    retry_policy {
      maximum_retry_attempts       = 0 # same reason as the function's own setting
      maximum_event_age_in_seconds = 60
    }
  }
}

# ---------- the collector's role (used on the server) ----------

# Assumed every 30 minutes by deploy/host/collector-creds.sh, which runs on the
# server with the server's role, and hands the 1-hour credentials to the
# collector container. Read and delete on the one queue, nothing else.
resource "aws_iam_role" "collector" {
  name                 = "statusbr-collector"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = aws_iam_role.server.arn }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "collector" {
  name = "statusbr-read-results"
  role = aws_iam_role.collector.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["sqs:GetQueueUrl", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
      Resource = aws_sqs_queue.lambda_results.arn
    }]
  })
}

# The other half: the server's role may assume that one role.
resource "aws_iam_role_policy" "server_assume_collector" {
  name = "statusbr-assume-collector"
  role = aws_iam_role.server.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "sts:AssumeRole"
      Resource = aws_iam_role.collector.arn
    }]
  })
}

# ---------- alarms (to the same email as the others) ----------
# 3 more alarms, 4 once the schedule is on: 8 in total, inside CloudWatch's
# free 10 (else $0.135 each a month in sa-east-1).

locals {
  second_location_alarms = {
    lambda-errors = {
      description = "The Lambda checker failed in 2 runs in a row (code error, timeout or no permission to send). The page falls back to one place."
      namespace   = "AWS/Lambda"
      metric      = "Errors"
      dimensions  = { FunctionName = aws_lambda_function.checker.function_name }
      statistic   = "Sum"
      comparison  = "GreaterThanThreshold"
      threshold   = 0
      period      = 600
      missing     = "notBreaching"
      enabled     = true
    }
    lambda-not-running = {
      description = "The Lambda checker has not run for 30 minutes: schedule off or broken."
      namespace   = "AWS/Lambda"
      metric      = "Invocations"
      dimensions  = { FunctionName = aws_lambda_function.checker.function_name }
      statistic   = "Sum"
      comparison  = "LessThanThreshold"
      threshold   = 1
      period      = 600
      missing     = "breaching" # no runs means no data points at all
      # Only exists while the schedule is on: off, "not running" is true by
      # design, and a muted alarm would be noise (and a paid alarm-month).
      enabled = var.lambda_checker_enabled
    }
    results-waiting = {
      description = "Lambda results have waited in the queue for over 30 minutes: the collector on the server is not saving them (credentials, database or the container)."
      namespace   = "AWS/SQS"
      metric      = "ApproximateAgeOfOldestMessage"
      dimensions  = { QueueName = aws_sqs_queue.lambda_results.name }
      statistic   = "Maximum"
      comparison  = "GreaterThanThreshold"
      threshold   = 1800
      period      = 300
      missing     = "notBreaching"
      enabled     = true
    }
    results-refused = {
      description = "A Lambda result was refused or could not be saved 3 times and went to the dead-letter queue. Look at it before it expires (14 days)."
      namespace   = "AWS/SQS"
      metric      = "ApproximateNumberOfMessagesVisible"
      dimensions  = { QueueName = aws_sqs_queue.lambda_results_dead.name }
      statistic   = "Maximum"
      comparison  = "GreaterThanThreshold"
      threshold   = 0
      period      = 300
      missing     = "notBreaching"
      enabled     = true
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "second_location" {
  for_each            = { for name, a in local.second_location_alarms : name => a if a.enabled }
  alarm_name          = "statusbr-${each.key}"
  alarm_description   = each.value.description
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.statistic
  comparison_operator = each.value.comparison
  threshold           = each.value.threshold
  period              = each.value.period
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  treat_missing_data  = each.value.missing
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}
