# One EC2 host (Amazon Linux 2023) with a separate, independently persistent
# EBS data volume. No SSH key pair, no inbound rules: access is via SSM.

data "aws_ssm_parameter" "al2023_ami" {
  name = var.ami_ssm_parameter
}

locals {
  ami_id = coalesce(var.ami_id_override, data.aws_ssm_parameter.al2023_ami.insecure_value)

  user_data = templatefile("${path.module}/templates/bootstrap.sh.tftpl", {
    aws_region          = var.aws_region
    data_volume_id      = aws_ebs_volume.data.id
    platform_root       = var.platform_root
    data_mount_point    = "${var.platform_root}/data"
    app_uid             = var.app_uid
    compose_version     = var.docker_compose_version
    compose_sha256      = var.docker_compose_sha256
    bootstrap_log_group = var.bootstrap_log_group_name
  })
}

# Persistent application data: ingestion SQLite metadata, Airflow state, backups.
# Lives independently of the instance; replacing the instance re-attaches it.
resource "aws_ebs_volume" "data" {
  availability_zone = var.availability_zone
  size              = var.data_volume_size_gib
  type              = "gp3"
  encrypted         = true # AWS managed key aws/ebs
  final_snapshot    = true # if it is ever deleted, AWS takes a snapshot first

  tags = {
    Name    = "${var.name_prefix}-app-data"
    Purpose = "persistent-application-data"
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_instance" "this" {
  ami                         = local.ami_id
  instance_type               = var.instance_type
  subnet_id                   = var.subnet_id
  vpc_security_group_ids      = [var.security_group_id]
  iam_instance_profile        = var.instance_profile_name
  associate_public_ip_address = true  # outbound internet without a NAT gateway; no inbound rules
  monitoring                  = false # basic (free) 5-minute metrics only
  disable_api_termination     = var.termination_protection
  user_data                   = local.user_data
  user_data_replace_on_change = false

  credit_specification {
    cpu_credits = "standard" # no surplus-credit charges
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 2          # lets containers (one extra hop) reach IMDSv2 for role credentials
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_size_gib
    encrypted             = true
    delete_on_termination = true

    tags = {
      Name    = "${var.name_prefix}-root"
      Purpose = "operating-system"
    }
  }

  tags = {
    Name = "${var.name_prefix}-host"
  }

  lifecycle {
    # A new AL2023 release changes the SSM parameter; do not replace the host
    # automatically. Roll the AMI deliberately with `terraform apply -replace`.
    # A stopped instance has no public IP, so a refresh reads
    # associate_public_ip_address = false and would force a replacement. The
    # instance is stopped most of the day (daily auto-stop), so ignore that drift.
    ignore_changes = [ami, associate_public_ip_address]
  }
}

resource "aws_volume_attachment" "data" {
  device_name                    = "/dev/sdf"
  volume_id                      = aws_ebs_volume.data.id
  instance_id                    = aws_instance.this.id
  stop_instance_before_detaching = true # clean unmount before any detach
}
