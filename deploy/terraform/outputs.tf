output "s3_bucket_name" {
  value = var.enable_s3 ? module.s3[0].bucket_name : null
}

output "iam_role_arn" {
  description = "Role to use for IRSA (eks.amazonaws.com/role-arn annotation) or as the ECS task role."
  value       = var.enable_iam ? module.iam[0].role_arn : null
}

output "ecr_repository_urls" {
  value = var.enable_ecr ? module.ecr[0].repository_urls : null
}

output "vpc_id" {
  value = var.enable_network ? module.network[0].vpc_id : null
}

output "alb_dns_name" {
  description = "Point your DNS CNAME/ALIAS at this name."
  value       = var.enable_ecs ? module.ecs[0].alb_dns_name : null
}

output "service_security_group_id" {
  description = "Allow this security group on your RDS / ElastiCache instances."
  value       = var.enable_ecs ? module.ecs[0].service_security_group_id : null
}
