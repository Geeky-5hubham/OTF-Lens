variable "name" {
  description = "Role name."
  type        = string
  default     = "otflens-readonly"
}

variable "bucket_arns" {
  description = "ARNs of the table-data buckets OTF Lens may read (no wildcards by default)."
  type        = list(string)
}

variable "enable_glue_read" {
  description = "Grant glue:Get* (read-only Glue Data Catalog access)."
  type        = bool
  default     = true
}

variable "glue_resource_arns" {
  description = "Glue catalog/database/table ARNs the role may read. Narrow this in production."
  type        = list(string)
  default     = ["*"]
}

variable "kms_key_arns" {
  description = "KMS keys used to encrypt the buckets (grants kms:Decrypt only). Empty for SSE-S3."
  type        = list(string)
  default     = []
}

variable "trusted_service_principals" {
  description = "AWS service principals allowed to assume the role (ECS tasks by default)."
  type        = list(string)
  default     = ["ecs-tasks.amazonaws.com"]
}

variable "oidc_provider_arn" {
  description = "EKS OIDC provider ARN for IRSA. Null disables the IRSA trust statement."
  type        = string
  default     = null
}

variable "oidc_provider_url" {
  description = "EKS OIDC provider URL without https:// (required with oidc_provider_arn)."
  type        = string
  default     = null
}

variable "service_account_subject" {
  description = "IRSA subject."
  type        = string
  default     = "system:serviceaccount:otflens:otflens"
}

variable "tags" {
  type    = map(string)
  default = {}
}

data "aws_iam_policy_document" "assume" {
  dynamic "statement" {
    for_each = length(var.trusted_service_principals) > 0 ? [1] : []
    content {
      effect  = "Allow"
      actions = ["sts:AssumeRole"]
      principals {
        type        = "Service"
        identifiers = var.trusted_service_principals
      }
    }
  }

  dynamic "statement" {
    for_each = var.oidc_provider_arn == null ? [] : [1]
    content {
      effect  = "Allow"
      actions = ["sts:AssumeRoleWithWebIdentity"]
      principals {
        type        = "Federated"
        identifiers = [var.oidc_provider_arn]
      }
      condition {
        test     = "StringEquals"
        variable = "${var.oidc_provider_url}:sub"
        values   = [var.service_account_subject]
      }
      condition {
        test     = "StringEquals"
        variable = "${var.oidc_provider_url}:aud"
        values   = ["sts.amazonaws.com"]
      }
    }
  }
}

data "aws_iam_policy_document" "read" {
  statement {
    sid       = "ListTableBuckets"
    effect    = "Allow"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = var.bucket_arns
  }

  statement {
    sid       = "ReadTableObjects"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [for arn in var.bucket_arns : "${arn}/*"]
  }

  dynamic "statement" {
    for_each = var.enable_glue_read ? [1] : []
    content {
      sid       = "GlueCatalogReadOnly"
      effect    = "Allow"
      actions   = ["glue:Get*"]
      resources = var.glue_resource_arns
    }
  }

  dynamic "statement" {
    for_each = length(var.kms_key_arns) > 0 ? [1] : []
    content {
      sid       = "DecryptTableObjects"
      effect    = "Allow"
      actions   = ["kms:Decrypt"]
      resources = var.kms_key_arns
    }
  }
}

resource "aws_iam_role" "this" {
  name               = var.name
  description        = "Read-only access to OTF Lens table data and catalog metadata"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "read" {
  name   = "${var.name}-read"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.read.json
}

output "role_arn" {
  value = aws_iam_role.this.arn
}

output "role_name" {
  value = aws_iam_role.this.name
}
