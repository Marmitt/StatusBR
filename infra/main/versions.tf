terraform {
  required_version = ">= 1.10"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 6.75" }
    random = { source = "hashicorp/random", version = "~> 3.9" }
  }

  # Bucket name comes from backend.hcl (see backend.hcl.example).
  # use_lockfile: S3 itself locks the state, so two applies cannot run at once.
  backend "s3" {
    key          = "main/terraform.tfstate"
    region       = "sa-east-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    # Every resource is tagged, so Cost Explorer can show this project's cost.
    tags = { project = "statusbr", managed-by = "terraform" }
  }
}
