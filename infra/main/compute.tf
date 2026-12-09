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
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    region   = var.region
    repo_url = var.repo_url
  })

  tags = { Name = "statusbr" }

  lifecycle {
    # A newer Ubuntu image or an edited boot script must NOT replace the server:
    # the database lives on its disk. Changes are deployed, not re-created.
    ignore_changes = [ami, user_data]
  }

  depends_on = [aws_ssm_parameter.db]
}
