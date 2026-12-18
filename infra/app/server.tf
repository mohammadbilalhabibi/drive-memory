# One Graviton server with Docker and Compose. The app comes with the deploy command.

locals {
  # github.com/docker/compose/releases/tag/v5.8.1 (27 Nov 2026); checksum from its
  # checksums.txt, which matches the digest GitHub lists for the file.
  compose_version = "v5.8.1"
  compose_sha256  = "e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce"
}

data "aws_ssm_parameter" "al2023_arm" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/${var.name}/demo"
  retention_in_days = 14
}

resource "aws_instance" "server" {
  ami                         = data.aws_ssm_parameter.al2023_arm.insecure_value
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.web.id]
  iam_instance_profile        = aws_iam_instance_profile.server.name
  associate_public_ip_address = true # for the first boot; replaced by the demo address below
  monitoring                  = false

  # "standard": a busy CPU slows down instead of adding charges ("unlimited" is the default).
  credit_specification {
    cpu_credits = "standard"
  }

  # IMDSv2 only. Hop limit 2 lets the containers (one network hop further) get the role's
  # credentials for Bedrock.
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  # Windows checkouts may turn line ends into CRLF; the script must reach Linux with LF.
  # It runs on the first boot only, so a change to it means a new server (and an empty
  # database: the demo's guests start again).
  user_data = replace(templatefile("${path.module}/user_data.sh.tftpl", {
    name            = var.name
    region          = var.region
    log_group       = aws_cloudwatch_log_group.app.name
    swap_mb         = var.swap_mb
    compose_version = local.compose_version
    compose_sha256  = local.compose_sha256
  }), "\r\n", "\n")
  user_data_replace_on_change = true

  tags = { Name = "${var.name}-demo" }

  lifecycle {
    ignore_changes = [ami] # a newer system image must not replace the running server
  }
}

resource "aws_eip_association" "demo" {
  instance_id   = aws_instance.server.id
  allocation_id = data.aws_eip.demo.id
}
