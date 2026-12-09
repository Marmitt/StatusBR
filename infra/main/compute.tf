data "aws_caller_identity" "current" {}

# Latest Ubuntu 24.04 LTS for ARM (Graviton), published by Canonical.
data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
}

# ---------- what the server itself may do in AWS ----------
resource "aws_iam_role" "server" {
  name = "statusbr-server"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# Lets us open a shell through Systems Manager instead of SSH.
resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.server.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "server" {
  name = "statusbr-secrets"
  role = aws_iam_role.server.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadOwnSecrets"
        Effect   = "Allow"
        Action   = ["ssm:GetParameter", "ssm:GetParameters"]
        Resource = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter/statusbr/*"
      },
      {
        # The managed policy above allows reading ANY parameter. Narrow it.
        Sid         = "DenyOtherParameters"
        Effect      = "Deny"
        Action      = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath"]
        NotResource = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter/statusbr/*"
      },
      {
        # Add new backups only. No List, Get or Delete: a break-in on the
        # server cannot read old backups or wipe them.
        Sid      = "AddBackupsOnly"
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = "${aws_s3_bucket.backups.arn}/backups/*"
      },
      {
        # PutMetricData has no resource-level permission; the condition keeps
        # the server to its own namespace.
        Sid       = "PublishOwnHealthMetrics"
        Effect    = "Allow"
        Action    = "cloudwatch:PutMetricData"
        Resource  = "*"
        Condition = { StringEquals = { "cloudwatch:namespace" = "StatusBR" } }
      },
      {
        Sid       = "DecryptViaSsmOnly"
        Effect    = "Allow"
        Action    = "kms:Decrypt"
        Resource  = "*"
        Condition = { StringEquals = { "kms:ViaService" = "ssm.${var.region}.amazonaws.com" } }
      },
    ]
  })
}

resource "aws_iam_instance_profile" "server" {
  name = "statusbr-server"
  role = aws_iam_role.server.name
}

# ---------- the server ----------
resource "aws_instance" "server" {
  #checkov:skip=CKV_AWS_126:Detailed monitoring costs extra; 5-minute basic metrics are enough
  ami                    = data.aws_ssm_parameter.ubuntu.value
  instance_type          = var.instance_type
  ebs_optimized          = true # t4g is EBS-optimized anyway; this just says so
  subnet_id              = aws_subnet.public.id
  vpc_security_group_ids = [aws_security_group.web.id]
  iam_instance_profile   = aws_iam_instance_profile.server.name
  monitoring             = false # detailed monitoring costs extra

  # t4g defaults to "unlimited", which bills extra if the CPU stays busy.
  # "standard" slows down instead of charging.
  credit_specification {
    cpu_credits = "standard"
  }

  # IMDSv2 only, one hop: containers cannot reach the server's credentials,
  # and SSRF tricks with plain GET requests do not work.
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # pragma: allowlist secret
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    region    = var.region
    repo_url  = var.repo_url
    site_host = local.site_host
  })

  tags = { Name = "statusbr" }

  lifecycle {
    # A newer Ubuntu image or an edited boot script must NOT replace the server:
    # the database lives on its disk. Changes are deployed, not re-created.
    ignore_changes = [ami, user_data]
  }

  depends_on = [aws_ssm_parameter.db]
}

# ---------- fixed public address ----------
# Same price as an automatic public IP ($0.005/hour), but it survives a
# stop/start (e.g. changing the instance type), so the site's address and its
# HTTPS certificate stay the same. The automatic IP the server gets at launch
# is released when this one is attached.
resource "aws_eip" "server" {
  domain     = "vpc"
  tags       = { Name = "statusbr" }
  depends_on = [aws_internet_gateway.main]
}

resource "aws_eip_association" "server" {
  instance_id   = aws_instance.server.id
  allocation_id = aws_eip.server.id
}

locals {
  # sslip.io turns 1-2-3-4.sslip.io into 1.2.3.4: a free name for the certificate.
  site_host = "${replace(aws_eip.server.public_ip, ".", "-")}.sslip.io"
}
