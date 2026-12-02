variable "aws_region" {
  description = "AWS region."
  type        = string
  default     = "eu-west-1"
}

variable "name" {
  description = "Name prefix for all resources."
  type        = string
  default     = "otflens"
}

variable "tags" {
  type    = map(string)
  default = { Application = "otflens", ManagedBy = "terraform" }
}

# ---- Feature toggles: nothing costly is enabled by default ----
variable "enable_s3" {
  description = "Create an encrypted, versioned S3 bucket (e.g. for demo/warehouse data)."
  type        = bool
  default     = false
}

variable "enable_iam" {
  description = "Create the read-only IAM role for OTF Lens."
  type        = bool
  default     = false
}

variable "enable_ecr" {
  description = "Create ECR repositories (scan on push, immutable tags)."
  type        = bool
  default     = false
}

variable "enable_network" {
  description = "Create a VPC (public/private subnets). NAT gateway is separately toggled."
  type        = bool
  default     = false
}

variable "enable_nat_gateway" {
  description = "Create a NAT gateway (billed hourly). Without it, ECS tasks run in public subnets with public IPs."
  type        = bool
  default     = false
}

variable "enable_ecs" {
  description = "Create the ECS Fargate stack (ALB, backend, worker, frontend). COSTS MONEY."
  type        = bool
  default     = false
}

# ---- S3 ----
variable "s3_bucket_name" {
  description = "Bucket to create when enable_s3 = true."
  type        = string
  default     = ""
}

variable "s3_force_destroy" {
  type    = bool
  default = false
}

# ---- IAM ----
variable "data_bucket_arns" {
  description = "Existing buckets (ARNs) OTF Lens may read, in addition to the one created here."
  type        = list(string)
  default     = []
}

variable "glue_resource_arns" {
  type    = list(string)
  default = ["*"]
}

variable "kms_key_arns" {
  type    = list(string)
  default = []
}

variable "eks_oidc_provider_arn" {
  description = "Set to also allow IRSA from an EKS cluster."
  type        = string
  default     = null
}

variable "eks_oidc_provider_url" {
  type    = string
  default = null
}

# ---- ECS ----
variable "backend_image" {
  description = "Backend image incl. immutable tag, e.g. 123456789012.dkr.ecr.eu-west-1.amazonaws.com/otflens/backend:1.2.3"
  type        = string
  default     = ""
}

variable "frontend_image" {
  type    = string
  default = ""
}

variable "certificate_arn" {
  description = "ACM certificate ARN for HTTPS on the ALB (strongly recommended)."
  type        = string
  default     = null
}

variable "allowed_ingress_cidrs" {
  type    = list(string)
  default = ["0.0.0.0/0"]
}

variable "app_environment" {
  description = "Non-secret OTFLENS_* settings, e.g. { OTFLENS_CORS_ORIGINS = \"[\\\"https://otflens.example.com\\\"]\", OTFLENS_COOKIE_SECURE = \"true\" }."
  type        = map(string)
  default     = {}
}

variable "app_secret_arns" {
  description = "Env var name => Secrets Manager ARN. Create the secrets yourself; Terraform never sees their values."
  type        = map(string)
  default     = {}
}

variable "backend_desired_count" {
  type    = number
  default = 2
}

variable "worker_desired_count" {
  type    = number
  default = 1
}

variable "run_migrations_on_start" {
  description = "Run alembic when a backend task starts. Set false once you migrate via a one-off ECS task."
  type        = bool
  default     = true
}
