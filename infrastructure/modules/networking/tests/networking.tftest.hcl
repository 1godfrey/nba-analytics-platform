# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan # mocked computed values are available at plan time; nothing is "created"

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

variables {
  name_prefix        = "nba-test"
  aws_region         = "us-east-2"
  vpc_cidr           = "10.20.0.0/16"
  public_subnet_cidr = "10.20.1.0/24"
  availability_zone  = "us-east-2a"
}

run "egress_https_only_and_no_auto_public_ip" {
  command = plan

  assert {
    condition     = join(",", keys(aws_vpc_security_group_egress_rule.tcp)) == "443"
    error_message = "Only outbound TCP 443 should be allowed by default."
  }

  assert {
    condition     = alltrue([for r in aws_vpc_security_group_egress_rule.tcp : r.ip_protocol == "tcp" && r.from_port == r.to_port])
    error_message = "Egress rules must be single TCP ports."
  }

  assert {
    condition     = aws_subnet.public.map_public_ip_on_launch == false
    error_message = "The subnet must not auto-assign public IPs."
  }

  assert {
    condition     = aws_vpc.this.enable_dns_support && aws_vpc.this.enable_dns_hostnames
    error_message = "VPC DNS support and hostnames must be enabled."
  }

  assert {
    condition     = aws_vpc_endpoint.s3[0].vpc_endpoint_type == "Gateway"
    error_message = "Only the free S3 gateway endpoint type is allowed."
  }
}

run "invalid_cidr_rejected" {
  command = plan

  variables {
    vpc_cidr = "not-a-cidr"
  }

  expect_failures = [var.vpc_cidr]
}
