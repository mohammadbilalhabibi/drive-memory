variable "region" {
  description = "AWS region."
  type        = string
  default     = "eu-central-1"
}

variable "name" {
  description = "Name of the demo, as in the base stack."
  type        = string
  default     = "drivemem"
}

variable "instance_type" {
  description = "Graviton server size: t4g.micro (1 GB) or t4g.small (2 GB)."
  type        = string
  default     = "t4g.micro"
  validation {
    condition     = contains(["t4g.micro", "t4g.small"], var.instance_type)
    error_message = "Use t4g.micro or t4g.small."
  }
}

variable "root_volume_gb" {
  description = "Size of the encrypted disk (system, images and the SQLite database)."
  type        = number
  default     = 10
}

variable "swap_mb" {
  description = "Swap file size; the 1 GB server needs room for memory peaks."
  type        = number
  default     = 1024
}

variable "model_id" {
  description = "Bedrock model the server may call, through its EU inference profile."
  type        = string
  default     = "amazon.nova-lite-v1:0"
}

variable "github_repository" {
  description = "owner/name of the GitHub repository allowed to deploy; empty: no GitHub role."
  type        = string
  default     = ""
}
