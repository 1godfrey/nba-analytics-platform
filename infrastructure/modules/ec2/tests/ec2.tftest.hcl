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

override_data {
  target = data.aws_ssm_parameter.al2023_ami
  values = {
    insecure_value = "ami-0123456789abcdef0"
  }
}

variables {
  name_prefix              = "nba-test"
  aws_region               = "us-east-2"
  availability_zone        = "us-east-2a"
  subnet_id                = "subnet-0123456789abcdef0"
  security_group_id        = "sg-0123456789abcdef0"
  instance_profile_name    = "nba-test-ec2-runtime"
  bootstrap_log_group_name = "/nba-analytics-platform/dev/bootstrap"
}

run "instance_hardening" {
  command = plan

  assert {
    condition     = aws_instance.this.metadata_options[0].http_tokens == "required"
    error_message = "IMDSv2 must be required (IMDSv1 disabled)."
  }

  assert {
    condition     = aws_instance.this.metadata_options[0].http_put_response_hop_limit == 2
    error_message = "Hop limit must be 2 so containers can use IMDSv2."
  }

  assert {
    condition     = aws_instance.this.credit_specification[0].cpu_credits == "standard"
    error_message = "T3 credits must be standard (no surplus-credit charges)."
  }

  assert {
    condition     = aws_instance.this.monitoring == false
    error_message = "Detailed monitoring must be off."
  }

  assert {
    condition     = aws_instance.this.root_block_device[0].encrypted && aws_instance.this.root_block_device[0].volume_type == "gp3"
    error_message = "Root volume must be encrypted gp3."
  }

  assert {
    condition     = aws_instance.this.instance_type == "t3.medium" && aws_instance.this.ami == "ami-0123456789abcdef0"
    error_message = "Defaults: t3.medium from the AL2023 SSM parameter."
  }
}

run "persistent_data_volume" {
  command = plan

  assert {
    condition     = aws_ebs_volume.data.encrypted && aws_ebs_volume.data.type == "gp3" && aws_ebs_volume.data.size == 15
    error_message = "Data volume must be an encrypted 15 GiB gp3 volume."
  }

  assert {
    condition     = aws_ebs_volume.data.availability_zone == var.availability_zone
    error_message = "Data volume must be in the instance's AZ."
  }

  assert {
    condition     = aws_ebs_volume.data.final_snapshot == true
    error_message = "Data volume must take a final snapshot if deleted."
  }

  assert {
    condition     = aws_volume_attachment.data.stop_instance_before_detaching == true
    error_message = "Detaching must stop the instance first."
  }
}

run "user_data_is_secret_free_and_safe" {
  command = plan

  # The provider leaves user_data unknown at plan time, so the template is
  # rendered here with the same variables the module passes.
  assert {
    condition = alltrue([
      for u in [templatefile("templates/bootstrap.sh.tftpl", {
        aws_region       = "us-east-2", data_volume_id = "vol-0test0000000000001", platform_root = "/opt/nba-platform",
        data_mount_point = "/opt/nba-platform/data", app_uid = 10001, compose_version = var.docker_compose_version,
        compose_sha256   = var.docker_compose_sha256, bootstrap_log_group = var.bootstrap_log_group_name
      })] :
      strcontains(u, "DATA_VOLUME_ID=\"vol-0test0000000000001\"") &&
      strcontains(u, "nvme-Amazon_Elastic_Block_Store_") &&
      strcontains(u, "DATA_DIR=\"/opt/nba-platform/data\"") &&
      strcontains(u, "$${docker_changed:-0}") # bash expansion survived template escaping
    ])
    error_message = "Bootstrap must render with the volume ID, mount point and bash parameter expansions intact."
  }

  assert {
    condition = alltrue([
      for u in [templatefile("templates/bootstrap.sh.tftpl", {
        aws_region       = "us-east-2", data_volume_id = "vol-0test0000000000001", platform_root = "/opt/nba-platform",
        data_mount_point = "/opt/nba-platform/data", app_uid = 10001, compose_version = var.docker_compose_version,
        compose_sha256   = var.docker_compose_sha256, bootstrap_log_group = var.bootstrap_log_group_name
      })] :
      alltrue([for s in ["bbs_api_key", "getsecretvalue", "aws_secret_access_key", "bearer ", "set -x"] : !strcontains(lower(u), s)]) &&
      strcontains(u, "chattr +i") && strcontains(u, "RequiresMountsFor=") &&
      strcontains(u, "sha256sum -c") && strcontains(u, "mkfs.xfs") && strcontains(u, "will NOT be formatted") &&
      length(u) < 16000
    ])
    error_message = "Bootstrap must be secret-free, protect the root disk, verify downloads, never reformat, and fit the 16 KB user-data limit."
  }
}

run "oversized_instance_rejected" {
  command = plan

  variables {
    instance_type = "m5.2xlarge"
  }

  expect_failures = [var.instance_type]
}
