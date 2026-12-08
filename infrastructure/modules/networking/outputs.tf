output "vpc_id" {
  description = "VPC ID."
  value       = aws_vpc.this.id
}

output "public_subnet_id" {
  description = "Public subnet ID."
  value       = aws_subnet.public.id
}

output "security_group_id" {
  description = "Application security group ID (no inbound rules)."
  value       = aws_security_group.app.id
}

output "availability_zone" {
  description = "Availability zone of the subnet."
  value       = aws_subnet.public.availability_zone
}

output "s3_gateway_endpoint_id" {
  description = "S3 gateway endpoint ID, or null when disabled."
  value       = try(aws_vpc_endpoint.s3[0].id, null)
}
