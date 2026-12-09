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
  # t4g.small is on a free trial until 31 Dec 2026. Switch to t4g.micro before then.
  default = "t4g.small"
}

variable "root_volume_gb" {
  type    = number
  default = 12 # OS + Docker + months of checks; $0.152 per GB-month
}

variable "repo_url" {
  type    = string
  default = "https://github.com/Marmitt/StatusBR.git"
}

variable "github_repo" {
  type        = string
  description = "owner/name of the repo allowed to deploy through OIDC"
  default     = "Marmitt/StatusBR"
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}
