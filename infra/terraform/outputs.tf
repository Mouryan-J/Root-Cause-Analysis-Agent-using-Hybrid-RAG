output "region" {
  value = var.region
}

output "instance_id" {
  value = aws_instance.app.id
}

output "instance_public_ip" {
  description = "The server's fixed address. Only for proving a direct connection fails (scripts/aws/verify.ps1)."
  value       = aws_eip.app.public_ip
}

output "public_access" {
  value = var.public_access
}

output "public_url" {
  description = "The app's public HTTPS link (empty when public_access is false)."
  value       = var.public_access ? "https://${aws_cloudfront_distribution.app[0].domain_name}" : ""
}

output "ops_bucket" {
  value = aws_s3_bucket.ops.bucket
}

output "registry" {
  value = local.registry
}

output "ecr_repositories" {
  value = { for k, r in aws_ecr_repository.app : k => r.repository_url }
}

output "github_deploy_role_arn" {
  description = "Set as the AWS_ROLE_ARN variable of the GitHub repository."
  value       = aws_iam_role.github_deploy.arn
}

output "parameter_path" {
  description = "Parameter Store path the instance reads its secrets from."
  value       = "/${var.project}"
}
