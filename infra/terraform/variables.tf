variable "region" {
  description = "AWS region for everything."
  type        = string
  default     = "us-east-1"
}

variable "project" {
  description = "Name prefix for resources, and the Parameter Store path (/<project>/...)."
  type        = string
  default     = "rootcause"
}

variable "instance_type" {
  description = "EC2 size. t3.small (2 GB, plus 2 GB swap) fits the stack, which uses about 440 MB at rest."
  type        = string
  default     = "t3.small"
}

variable "root_volume_gb" {
  description = "Encrypted gp3 root volume: Docker images and the Postgres data."
  type        = number
  default     = 20
}

variable "public_access" {
  description = "true: a public HTTPS link through CloudFront (the server accepts only CloudFront, on port 80). false: private, reached only through Session Manager port forwarding."
  type        = bool
  default     = true
}

variable "public_daily_limit_per_ip" {
  description = "Public mode: analyses each visitor IP may start per 24 hours."
  type        = number
  default     = 5
}

variable "public_daily_limit_total" {
  description = "Public mode: analyses all visitors together may start per 24 hours (caps AI spend)."
  type        = number
  default     = 50
}

variable "github_repository" {
  description = "owner/name of the GitHub repository allowed to deploy."
  type        = string
  default     = "Mouryan-J/Root-Cause-Analysis-Agent-using-Hybrid-RAG"
}

variable "github_branch" {
  description = "Only workflows running on this branch can assume the deploy role."
  type        = string
  default     = "main"
}

variable "create_github_oidc_provider" {
  description = "Set false if the account already has the token.actions.githubusercontent.com OIDC provider."
  type        = bool
  default     = true
}

variable "budget_limit_usd" {
  description = "Monthly cost budget, measured before credits; alerts at 80% actual and 100% forecast. A t3.small running 24/7 is about $21 a month."
  type        = number
  default     = 25
}

variable "budget_alert_email" {
  description = "Where budget alerts go. Set it in terraform.tfvars (gitignored)."
  type        = string
}

variable "backup_retention_days" {
  description = "Database backups in S3 are deleted after this many days."
  type        = number
  default     = 30
}
