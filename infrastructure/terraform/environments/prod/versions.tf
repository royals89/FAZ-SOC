terraform {
  required_version = ">= 1.10.0, < 2.0.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # Remote state: encrypted, versioned S3 bucket with S3-native state locking.
  # Bucket/key/region/kms_key_id are supplied at init time:
  #   terraform init -backend-config=backend.hcl
  # (see backend.hcl.example; the bucket is created by ../../bootstrap after approval)
  backend "s3" {}
}

provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.expected_account_id]

  default_tags {
    tags = {
      Project            = "faz-soc"
      Environment        = var.environment
      Owner              = var.owner
      CostCenter         = var.cost_center
      DataClassification = var.data_classification
      ManagedBy          = "terraform"
    }
  }
}
