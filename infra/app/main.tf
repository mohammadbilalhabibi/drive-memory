# The demo server: network, firewall, EC2 instance, its role, logs and the deploy command.
# Needs the base stack (address and image registry) first.
#
#   terraform init -backend-config=../backend.hcl
#   terraform plan -out=app.tfplan
#   terraform apply app.tfplan

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  backend "s3" {
    key = "app.tfstate"
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = "drive-memory", ManagedBy = "terraform", Stack = "app" }
  }
}

data "aws_caller_identity" "me" {}

data "aws_availability_zones" "here" {
  state = "available"
}

# From the base stack, found by name so the two states stay independent.
data "aws_eip" "demo" {
  tags = { Name = "${var.name}-demo" }
}

data "aws_ecr_repository" "app" {
  name = var.name
}

locals {
  account     = data.aws_caller_identity.me.account_id
  profile_arn = "arn:aws:bedrock:${var.region}:${local.account}:inference-profile/eu.${var.model_id}"
}
