# Alarms on the numbers deploy/host/monitor.sh publishes every 5 minutes.
# All inside CloudWatch's always-free tier (10 custom metrics, 10 alarms) and
# SNS's free 1,000 emails a month.

resource "aws_sns_topic" "alerts" {
  #checkov:skip=CKV_AWS_26:CloudWatch alarms cannot publish to a topic encrypted with the AWS-managed key, and a customer key costs $1/month; alert texts hold no secrets
  name = "statusbr-alerts"
}

# Only CloudWatch alarms from this account may post to the topic.
resource "aws_sns_topic_policy" "alerts" {
  arn = aws_sns_topic.alerts.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OnlyOurAlarms"
      Effect    = "Allow"
      Principal = { Service = "cloudwatch.amazonaws.com" }
      Action    = "sns:Publish"
      Resource  = aws_sns_topic.alerts.arn
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:cloudwatch:${var.region}:${data.aws_caller_identity.current.account_id}:alarm:statusbr-*" }
      }
    }]
  })
}

# AWS emails a confirmation link first; nothing arrives until it is clicked.
resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

locals {
  # Missing data: when the server dies, no numbers arrive at all. The
  # checker-stalled alarm treats that as bad, so a dead server is reported
  # once; the other alarms ignore missing data to avoid duplicate emails.
  alarms = {
    checker-stalled = {
      description = "No new check for over 15 minutes, or the server stopped reporting: the checker, the database or the whole server is down."
      metric      = "CheckAgeMinutes"
      statistic   = "Maximum"
      comparison  = "GreaterThanThreshold"
      threshold   = 15
      period      = 300
      missing     = "breaching"
    }
    site-down = {
      description = "The public page did not answer over HTTPS (Caddy, certificate or web app)."
      metric      = "SiteHealthy"
      statistic   = "Minimum"
      comparison  = "LessThanThreshold"
      threshold   = 1
      period      = 300
      missing     = "notBreaching"
    }
    backup-missing = {
      description = "No successful database backup in the last 26 hours."
      metric      = "BackupAgeHours"
      statistic   = "Maximum"
      comparison  = "GreaterThanThreshold"
      threshold   = 26
      period      = 3600
      missing     = "notBreaching"
    }
    disk-filling = {
      description = "The server's disk is more than 80% full."
      metric      = "DiskUsedPercent"
      statistic   = "Maximum"
      comparison  = "GreaterThanThreshold"
      threshold   = 80
      period      = 300
      missing     = "notBreaching"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "statusbr" {
  for_each            = local.alarms
  alarm_name          = "statusbr-${each.key}"
  alarm_description   = each.value.description
  namespace           = "StatusBR"
  metric_name         = each.value.metric
  statistic           = each.value.statistic
  comparison_operator = each.value.comparison
  threshold           = each.value.threshold
  period              = each.value.period
  # Bad in 2 of the last 3 periods: one late data point does not wake anyone.
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  treat_missing_data  = each.value.missing
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn] # also say when it recovers
}
