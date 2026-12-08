output "instance_id" {
  description = "EC2 instance ID."
  value       = aws_instance.this.id
}

output "private_ip" {
  description = "Private IPv4 address."
  value       = aws_instance.this.private_ip
}

output "public_ip" {
  description = "Public IPv4 address (changes on stop/start; no inbound access)."
  value       = aws_instance.this.public_ip
}

output "ami_id" {
  description = "AMI the instance was launched from."
  value       = aws_instance.this.ami
}

output "data_volume_id" {
  description = "Persistent application data EBS volume ID."
  value       = aws_ebs_volume.data.id
}

output "data_mount_point" {
  description = "Mount point of the data volume on the host."
  value       = "${var.platform_root}/data"
}
