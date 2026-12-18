# The app's settings on the server: one SSM parameter per variable under /drivemem/env/, which
# the deploy script turns into the server's .env. Only settings that are not secret are here.
# The login secret is added by hand as a SecureString, so it never enters Terraform state:
#   /drivemem/env/JWT_SECRET   (see infra/README.md)

locals {
  settings = {
    LLM_PROVIDER = "bedrock"
    AWS_REGION   = var.region
    LLM_MODEL    = "eu.${var.model_id}"
    # USD per 1M tokens, Frankfurt list prices (18 Dec 2026), for the measured cost.
    LLM_PRICE_INPUT_PER_M        = "0.078"
    LLM_PRICE_CACHED_INPUT_PER_M = "0.0195"
    LLM_PRICE_OUTPUT_PER_M       = "0.312"
    # Caddy gets the HTTPS certificate for this name.
    SITE_ADDRESS = "${replace(data.aws_eip.demo.public_ip, ".", "-")}.sslip.io"
  }
}

resource "aws_ssm_parameter" "setting" {
  for_each = local.settings
  name     = "/${var.name}/env/${each.key}"
  type     = "String"
  value    = each.value
}
