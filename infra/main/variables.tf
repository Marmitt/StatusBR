variable "region" {
  type    = string
  default = "sa-east-1" # checks come from Brazil, like real users
}

variable "availability_zone" {
  type = string
  # Pinned on purpose: if AWS reordered its zone list, a "first available zone"
  # lookup could move the subnet and replace the server, losing the database.
  # t4g.small and t4g.micro are both offered here (checked 9 Dec 2026).
  default = "sa-east-1a"
}

variable "instance_type" {
  type = string
  # t4g.small was free until 31 Dec 2026. t4g.micro (1 GiB) is enough: measured
  # 31 Dec, the server averaged 2% CPU over 14 days (baseline 10%) and needs
  # about 470 MiB of memory that cannot be freed (docs/runbook.md).
  default = "t4g.micro"
}

variable "root_volume_gb" {
  type    = number
  default = 12 # OS + Docker + months of checks; $0.152 per GB-month
}

variable "repo_url" {
  type    = string
  default = "https://github.com/Marmitt/StatusBR.git"
}

variable "github_oidc_subject_prefix" {
  type        = string
  description = "Start of the OIDC subject GitHub puts in this repo's tokens"
  # GitHub's immutable format: owner and repo names plus their numeric ids. If
  # the repo were deleted and someone recreated Marmitt/StatusBR, the ids would
  # differ and AWS would refuse the token. Read it with:
  #   gh api repos/Marmitt/StatusBR/actions/oidc/customization/sub
  default = "repo:Marmitt@26420432/StatusBR@1488829446"
}

variable "alert_email" {
  type        = string
  description = "Where alarm emails go. Set in terraform.tfvars (git-ignored), never in the repo."
  default     = ""
  sensitive   = true
}

variable "allow_destroying_backups" {
  type        = bool
  description = "Set true only for the final shutdown, after copying the backups to the laptop"
  default     = false
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}
