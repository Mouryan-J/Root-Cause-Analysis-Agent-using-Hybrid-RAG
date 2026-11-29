terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.60, < 7.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.6, < 4.0"
    }
  }

  # State is kept locally (terraform.tfstate, gitignored). The API keys go
  # straight into Parameter Store with scripts/aws/set-secrets.ps1 and are not
  # managed here. The one secret Terraform does hold is the CloudFront origin
  # header (public.tf), which only proves a request came through CloudFront.
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform"
    }
  }
}
