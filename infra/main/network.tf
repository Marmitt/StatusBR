# Our own small network instead of the default VPC: one public subnet,
# an internet gateway (free) and no NAT gateway (about $35/month).

resource "aws_vpc" "main" {
  #checkov:skip=CKV2_AWS_11:Flow logs cost CloudWatch money; revisit when there is an incident to investigate
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "statusbr" }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "statusbr" }
}

resource "aws_subnet" "public" {
  #checkov:skip=CKV_AWS_130:A public website needs a public IP; no NAT gateway on this budget
  vpc_id                  = aws_vpc.main.id
  cidr_block              = cidrsubnet(var.vpc_cidr, 8, 1)
  availability_zone       = var.availability_zone
  map_public_ip_on_launch = true
  tags                    = { Name = "statusbr-public" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }
  tags = { Name = "statusbr-public" }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

# The default security group of the VPC: take away all its rules so nothing
# can use it by accident.
resource "aws_default_security_group" "locked" {
  vpc_id = aws_vpc.main.id
}

resource "aws_security_group" "web" {
  name        = "statusbr-web"
  description = "Public HTTP/HTTPS in; only what the server needs out"
  vpc_id      = aws_vpc.main.id
}

# In: only the website. No SSH port: we connect through Systems Manager.
resource "aws_vpc_security_group_ingress_rule" "http" {
  #checkov:skip=CKV_AWS_260:Port 80 is needed for the Let's Encrypt check and the redirect to HTTPS
  security_group_id = aws_security_group.web.id
  description       = "HTTP, only to redirect to HTTPS and for the certificate check"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}

resource "aws_vpc_security_group_ingress_rule" "https" {
  security_group_id = aws_security_group.web.id
  description       = "HTTPS"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# Out: web traffic (checks, package updates, GitHub, Let's Encrypt, Systems
# Manager) and DNS inside the VPC. Nothing else, so a compromised server cannot
# e.g. send spam on port 25.
resource "aws_vpc_security_group_egress_rule" "https_out" {
  security_group_id = aws_security_group.web.id
  description       = "HTTPS to the monitored sites, GitHub, Docker Hub and AWS APIs"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "http_out" {
  security_group_id = aws_security_group.web.id
  description       = "Ubuntu package mirrors use plain HTTP (packages are signed)"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}

resource "aws_vpc_security_group_egress_rule" "dns_udp" {
  security_group_id = aws_security_group.web.id
  description       = "DNS to the VPC resolver only"
  cidr_ipv4         = var.vpc_cidr
  ip_protocol       = "udp"
  from_port         = 53
  to_port           = 53
}

resource "aws_vpc_security_group_egress_rule" "dns_tcp" {
  security_group_id = aws_security_group.web.id
  description       = "DNS over TCP to the VPC resolver only"
  cidr_ipv4         = var.vpc_cidr
  ip_protocol       = "tcp"
  from_port         = 53
  to_port           = 53
}
