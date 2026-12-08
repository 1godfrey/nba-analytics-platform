# One VPC, one public subnet, no NAT gateway, no load balancer.
# "Public" means the subnet routes to an internet gateway for OUTBOUND traffic;
# the security group below accepts no inbound connections at all.

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = "${var.name_prefix}-vpc"
  }
}

# Removes all rules from the VPC's default security group so nothing can use it
# by accident (the default group otherwise allows all traffic between members).
resource "aws_default_security_group" "this" {
  vpc_id = aws_vpc.this.id

  tags = {
    Name = "${var.name_prefix}-default-sg-unused"
  }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id

  tags = {
    Name = "${var.name_prefix}-igw"
  }
}

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = var.public_subnet_cidr
  availability_zone       = var.availability_zone
  map_public_ip_on_launch = false # the instance requests its public IP explicitly

  tags = {
    Name = "${var.name_prefix}-public-${var.availability_zone}"
    Tier = "public"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id

  tags = {
    Name = "${var.name_prefix}-public-rt"
  }
}

resource "aws_route" "public_internet" {
  route_table_id         = aws_route_table.public.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.this.id
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

# S3 gateway endpoint: free, keeps S3 traffic on the AWS network and adds no
# hourly charge (unlike interface endpoints).
resource "aws_vpc_endpoint" "s3" {
  count = var.enable_s3_gateway_endpoint ? 1 : 0

  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.public.id]

  tags = {
    Name = "${var.name_prefix}-s3-gateway"
  }
}

resource "aws_security_group" "app" {
  name        = "${var.name_prefix}-app"
  description = "NBA platform host: no inbound access; outbound HTTPS only"
  vpc_id      = aws_vpc.this.id

  tags = {
    Name = "${var.name_prefix}-app"
  }

  lifecycle {
    create_before_destroy = true
  }
}

# No ingress rules are defined. Administrative access is through SSM Session
# Manager, which is an outbound HTTPS connection from the SSM agent.
#
# DNS (VPC resolver at the VPC base + 2) and time sync (Amazon Time Sync at
# 169.254.169.123) are not filtered by security groups, so no rules are needed.
resource "aws_vpc_security_group_egress_rule" "tcp" {
  for_each = toset([for p in var.egress_tcp_ports : tostring(p)])

  security_group_id = aws_security_group.app.id
  description       = "Outbound TCP ${each.value}"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.value)
  to_port           = tonumber(each.value)
  cidr_ipv4         = "0.0.0.0/0"

  tags = {
    Name = "${var.name_prefix}-egress-tcp-${each.value}"
  }
}
