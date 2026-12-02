provider "aws" {
  region = var.aws_region

  default_tags {
    tags = var.tags
  }
}

locals {
  readable_bucket_arns = concat(
    var.data_bucket_arns,
    var.enable_s3 ? [module.s3[0].bucket_arn] : []
  )
  use_private_subnets = var.enable_network && var.enable_nat_gateway
}

# Fail early on inconsistent toggles instead of half-creating infrastructure.
resource "terraform_data" "guards" {
  lifecycle {
    precondition {
      condition     = !var.enable_s3 || var.s3_bucket_name != ""
      error_message = "enable_s3 requires s3_bucket_name."
    }
    precondition {
      condition     = !var.enable_iam || length(local.readable_bucket_arns) > 0
      error_message = "enable_iam requires at least one bucket in data_bucket_arns (or enable_s3)."
    }
    precondition {
      condition     = !var.enable_ecs || (var.enable_network && var.enable_iam)
      error_message = "enable_ecs requires enable_network and enable_iam."
    }
    precondition {
      condition     = !var.enable_ecs || (var.backend_image != "" && var.frontend_image != "" && length(var.app_secret_arns) > 0)
      error_message = "enable_ecs requires backend_image, frontend_image and app_secret_arns."
    }
  }
}

module "s3" {
  count  = var.enable_s3 ? 1 : 0
  source = "./modules/s3"

  bucket_name   = var.s3_bucket_name
  force_destroy = var.s3_force_destroy
  tags          = var.tags
}

module "iam" {
  count  = var.enable_iam ? 1 : 0
  source = "./modules/iam"

  name               = "${var.name}-readonly"
  bucket_arns        = local.readable_bucket_arns
  glue_resource_arns = var.glue_resource_arns
  kms_key_arns       = var.kms_key_arns
  oidc_provider_arn  = var.eks_oidc_provider_arn
  oidc_provider_url  = var.eks_oidc_provider_url
  tags               = var.tags
}

module "ecr" {
  count  = var.enable_ecr ? 1 : 0
  source = "./modules/ecr"

  repository_names = ["${var.name}/backend", "${var.name}/frontend"]
  tags             = var.tags
}

module "network" {
  count  = var.enable_network ? 1 : 0
  source = "./modules/network"

  name               = var.name
  enable_nat_gateway = var.enable_nat_gateway
  tags               = var.tags
}

module "ecs" {
  count  = var.enable_ecs ? 1 : 0
  source = "./modules/ecs"

  name                    = var.name
  vpc_id                  = module.network[0].vpc_id
  public_subnet_ids       = module.network[0].public_subnet_ids
  service_subnet_ids      = local.use_private_subnets ? module.network[0].private_subnet_ids : module.network[0].public_subnet_ids
  assign_public_ip        = !local.use_private_subnets
  backend_image           = var.backend_image
  frontend_image          = var.frontend_image
  task_role_arn           = module.iam[0].role_arn
  certificate_arn         = var.certificate_arn
  allowed_ingress_cidrs   = var.allowed_ingress_cidrs
  environment             = var.app_environment
  secret_arns             = var.app_secret_arns
  backend_desired_count   = var.backend_desired_count
  worker_desired_count    = var.worker_desired_count
  run_migrations_on_start = var.run_migrations_on_start
  tags                    = var.tags

  depends_on = [terraform_data.guards]
}
