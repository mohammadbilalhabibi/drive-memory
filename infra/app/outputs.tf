output "instance_id" {
  description = "The server, for SSM Session Manager and the deploy command."
  value       = aws_instance.server.id
}

output "public_ip" {
  description = "Public address of the demo (from the base stack)."
  value       = data.aws_eip.demo.public_ip
}

output "site_address" {
  description = "Free host name for the address (sslip.io), for Caddy's HTTPS certificate."
  value       = "${replace(data.aws_eip.demo.public_ip, ".", "-")}.sslip.io"
}

output "log_group" {
  description = "CloudWatch log group of the containers."
  value       = aws_cloudwatch_log_group.app.name
}

output "deploy_document" {
  description = "SSM command that deploys an image tag."
  value       = aws_ssm_document.deploy.name
}

output "github_role_arn" {
  description = "Role for GitHub Actions (empty until github_repository is set)."
  value       = local.github ? aws_iam_role.github[0].arn : ""
}
