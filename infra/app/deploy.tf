# Deploying is one fixed command on the server, run through SSM. It carries the server's files
# from this repository (compose.yaml, the Caddyfile and deploy/server.sh), writes them to
# /opt/drivemem and runs the deploy script. Whoever deploys (the owner, or GitHub Actions)
# chooses only the image tag; what runs as root is set here, by whoever applies Terraform.

locals {
  # Line ends as on Linux, also from a Windows checkout.
  server_files = {
    "compose.yaml"     = file("${path.module}/../../compose.yaml")
    "deploy/Caddyfile" = file("${path.module}/../../deploy/Caddyfile")
    "deploy.sh"        = file("${path.module}/../../deploy/server.sh")
  }
  write_files = [
    for path, text in local.server_files :
    "echo '${base64encode(replace(text, "\r\n", "\n"))}' | base64 -d > /opt/${var.name}/${path}"
  ]
}

resource "aws_ssm_document" "deploy" {
  name            = "${var.name}-deploy"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Run one image of Drive Memory on the demo server."
    parameters = {
      ImageTag = {
        type           = "String"
        description    = "Git commit the image was built from."
        allowedPattern = "^[0-9a-f]{7,40}$"
      }
    }
    mainSteps = [{
      action = "aws:runShellScript"
      name   = "deploy"
      inputs = {
        runCommand = concat(
          ["set -euo pipefail", "install -d -m 0700 /opt/${var.name}/deploy"],
          local.write_files,
          [
            "chmod 0700 /opt/${var.name}/deploy.sh",
            join(" ", [
              "REPOSITORY='${data.aws_ecr_repository.app.repository_url}'",
              "PARAMETERS='/${var.name}/env'",
              "AWS_REGION='${var.region}'",
              "/opt/${var.name}/deploy.sh '{{ ImageTag }}'",
            ]),
          ],
        )
        timeoutSeconds = "600"
      }
    }]
  })
}

# GitHub Actions, with short-lived OIDC credentials and only from the main branch: push the
# image and start the deploy command on this server. Created once github_repository is set.
locals {
  github = var.github_repository != ""
}

resource "aws_iam_openid_connect_provider" "github" {
  count          = local.github ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_trust" {
  count = local.github ? 1 : 0
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github[0].arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repository}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "github" {
  count              = local.github ? 1 : 0
  name               = "${var.name}-github-deploy"
  assume_role_policy = data.aws_iam_policy_document.github_trust[0].json
}

data "aws_iam_policy_document" "github" {
  count = local.github ? 1 : 0
  statement {
    sid       = "RegistryLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # this action has no resource-level permissions
  }
  statement {
    sid = "PushOwnImage"
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:CompleteLayerUpload",
      "ecr:InitiateLayerUpload", "ecr:PutImage", "ecr:UploadLayerPart",
    ]
    resources = [data.aws_ecr_repository.app.arn]
  }
  statement {
    sid       = "StartTheDeployOnThisServer"
    actions   = ["ssm:SendCommand"]
    resources = [aws_instance.server.arn, aws_ssm_document.deploy.arn]
  }
  statement {
    sid       = "ReadTheDeployResult"
    actions   = ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations"]
    resources = ["*"] # these actions have no resource-level permissions
  }
}

resource "aws_iam_role_policy" "github" {
  count  = local.github ? 1 : 0
  name   = "deploy"
  role   = aws_iam_role.github[0].id
  policy = data.aws_iam_policy_document.github[0].json
}
