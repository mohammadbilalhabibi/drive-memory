# Long-lived parts that survive rebuilding the server: the public address of the demo (so its
# link never changes) and the registry for the app image.
#
#   terraform init -backend-config=../backend.hcl
#   terraform apply

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  backend "s3" {
    key = "base.tfstate"
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = "drive-memory", ManagedBy = "terraform", Stack = "base" }
  }
}

variable "region" {
  description = "AWS region."
  type        = string
  default     = "eu-central-1"
}

variable "name" {
  description = "Name of the demo; the app stack finds these resources by it."
  type        = string
  default     = "drivemem"
}

# The demo's address. Costs $0.005 per hour also while no server uses it.
resource "aws_eip" "demo" {
  domain = "vpc"
  tags   = { Name = "${var.name}-demo" }
}

# One image for the web API and the trip planner, tagged with the git commit.
resource "aws_ecr_repository" "app" {
  name                 = var.name
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # images can be built again; lets `terraform destroy` finish
  image_scanning_configuration {
    scan_on_push = true
  }
  encryption_configuration {
    encryption_type = "AES256"
  }
}

resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 5 newest images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 5 }
      action       = { type = "expire" }
    }]
  })
}

output "public_ip" {
  description = "Public address of the demo."
  value       = aws_eip.demo.public_ip
}

output "site_address" {
  description = "Free host name for this address (sslip.io), usable for an HTTPS certificate."
  value       = "${replace(aws_eip.demo.public_ip, ".", "-")}.sslip.io"
}

output "repository_url" {
  description = "Where the app image is pushed."
  value       = aws_ecr_repository.app.repository_url
}
