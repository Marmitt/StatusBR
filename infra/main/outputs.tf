output "url" {
  description = "Public address (free sslip.io name that points to the fixed IP)"
  value       = "https://${local.site_host}"
}

output "instance_id" {
  value = aws_instance.server.id
}

output "shell" {
  description = "Open a shell on the server (no SSH needed)"
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.server.id}"
}
