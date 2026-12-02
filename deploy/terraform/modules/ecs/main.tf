variable "name" {
  type    = string
  default = "otflens"
}

variable "vpc_id" {
  type = string
}

variable "public_subnet_ids" {
  description = "Subnets for the internet-facing ALB."
  type        = list(string)
}

variable "service_subnet_ids" {
  description = "Subnets for the Fargate tasks (private subnets with NAT, or public subnets with assign_public_ip)."
  type        = list(string)
}

variable "assign_public_ip" {
  description = "Required when tasks run in public subnets (no NAT) so they can pull images and reach AWS APIs."
  type        = bool
  default     = false
}

variable "backend_image" {
  description = "Full backend image reference incl. immutable tag (also used by the worker)."
  type        = string
}

variable "frontend_image" {
  type = string
}

variable "task_role_arn" {
  description = "Role assumed by the application (see modules/iam): read-only S3/Glue."
  type        = string
}

variable "certificate_arn" {
  description = "ACM certificate for HTTPS. Null serves plain HTTP on :80 (NOT for production)."
  type        = string
  default     = null
}

variable "allowed_ingress_cidrs" {
  description = "CIDRs allowed to reach the load balancer."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "environment" {
  description = "Non-secret OTFLENS_* variables."
  type        = map(string)
  default     = {}
}

variable "secret_arns" {
  description = "Map of environment variable name => Secrets Manager secret ARN holding the whole value (OTFLENS_DATABASE_URL, OTFLENS_REDIS_URL, OTFLENS_CELERY_BROKER_URL, OTFLENS_SECRET_KEY, OTFLENS_BOOTSTRAP_ADMIN_PASSWORD, ...). Use plain secret ARNs (no :json-key: suffix) so the execution role policy matches."
  type        = map(string)
}

variable "run_migrations_on_start" {
  description = "Run alembic on backend start. With desired_count > 1, prefer a one-off `aws ecs run-task` with command override and set this to false."
  type        = bool
  default     = true
}

variable "backend_desired_count" {
  type    = number
  default = 2
}

variable "worker_desired_count" {
  type    = number
  default = 1
}

variable "frontend_desired_count" {
  type    = number
  default = 2
}

variable "backend_cpu" {
  type    = number
  default = 512
}

variable "backend_memory" {
  type    = number
  default = 1024
}

variable "worker_cpu" {
  type    = number
  default = 1024
}

variable "worker_memory" {
  type    = number
  default = 2048
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "tags" {
  type    = map(string)
  default = {}
}

data "aws_region" "current" {}

locals {
  secrets = [for k, v in var.secret_arns : { name = k, valueFrom = v }]
  base_env = merge(
    { OTFLENS_ENV = "production", OTFLENS_JOBS_MODE = "celery", OTFLENS_CACHE_DIR = "/var/cache/otflens" },
    var.environment
  )
  log_config = { for c in ["backend", "worker", "frontend"] : c => {
    logDriver = "awslogs"
    options = {
      "awslogs-group"         = aws_cloudwatch_log_group.this.name
      "awslogs-region"        = data.aws_region.current.name
      "awslogs-stream-prefix" = c
    }
  } }
  https           = var.certificate_arn != null
  main_listener   = local.https ? aws_lb_listener.https[0].arn : aws_lb_listener.http_forward[0].arn
  writable_mounts = [
    { sourceVolume = "tmp", containerPath = "/tmp", readOnly = false },
    { sourceVolume = "cache", containerPath = "/var/cache/otflens", readOnly = false },
  ]
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/ecs/${var.name}"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_ecs_cluster" "this" {
  name = var.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
  tags = var.tags
}

# ---- IAM: execution role (pull images, write logs, read secrets) ----
data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.name}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = values(var.secret_arns)
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "read-app-secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

# ---- Security groups ----
resource "aws_security_group" "alb" {
  name_prefix = "${var.name}-alb-"
  description = "OTF Lens load balancer"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name}-alb" })
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "alb_http" {
  for_each          = toset(var.allowed_ingress_cidrs)
  security_group_id = aws_security_group.alb.id
  cidr_ipv4         = each.value
  from_port         = local.https ? 443 : 80
  to_port           = local.https ? 443 : 80
  ip_protocol       = "tcp"
}

resource "aws_vpc_security_group_ingress_rule" "alb_http_redirect" {
  for_each          = local.https ? toset(var.allowed_ingress_cidrs) : toset([])
  security_group_id = aws_security_group.alb.id
  cidr_ipv4         = each.value
  from_port         = 80
  to_port           = 80
  ip_protocol       = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "alb_to_tasks" {
  security_group_id            = aws_security_group.alb.id
  referenced_security_group_id = aws_security_group.service.id
  from_port                    = 8000
  to_port                      = 8080
  ip_protocol                  = "tcp"
}

resource "aws_security_group" "service" {
  name_prefix = "${var.name}-svc-"
  description = "OTF Lens Fargate tasks"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name}-svc" })
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "service_from_alb" {
  security_group_id            = aws_security_group.service.id
  referenced_security_group_id = aws_security_group.alb.id
  from_port                    = 8000
  to_port                      = 8080
  ip_protocol                  = "tcp"
}

# Tasks need outbound HTTPS (ECR, Secrets Manager, S3, Glue) and to reach managed DB/Redis.
resource "aws_vpc_security_group_egress_rule" "service_all" {
  security_group_id = aws_security_group.service.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
  description       = "Outbound to AWS APIs, RDS and ElastiCache; tighten to specific SGs/CIDRs if desired"
}

# ---- Load balancer ----
resource "aws_lb" "this" {
  name                       = var.name
  load_balancer_type         = "application"
  subnets                    = var.public_subnet_ids
  security_groups            = [aws_security_group.alb.id]
  drop_invalid_header_fields = true
  # SSE streams (job progress) are long-lived.
  idle_timeout = 3600
  tags         = var.tags
}

resource "aws_lb_target_group" "frontend" {
  name        = "${var.name}-frontend"
  port        = 8080
  protocol    = "HTTP"
  vpc_id      = var.vpc_id
  target_type = "ip"
  health_check {
    path    = "/healthz"
    matcher = "200"
  }
  deregistration_delay = 30
  tags                 = var.tags
}

resource "aws_lb_target_group" "backend" {
  name        = "${var.name}-backend"
  port        = 8000
  protocol    = "HTTP"
  vpc_id      = var.vpc_id
  target_type = "ip"
  health_check {
    path    = "/readyz"
    matcher = "200"
  }
  deregistration_delay = 30
  tags                 = var.tags
}

resource "aws_lb_listener" "https" {
  count             = local.https ? 1 : 0
  load_balancer_arn = aws_lb.this.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.certificate_arn
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.frontend.arn
  }
}

resource "aws_lb_listener" "http_redirect" {
  count             = local.https ? 1 : 0
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type = "redirect"
    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}

resource "aws_lb_listener" "http_forward" {
  count             = local.https ? 0 : 1
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.frontend.arn
  }
}

resource "aws_lb_listener_rule" "block_metrics" {
  listener_arn = local.main_listener
  priority     = 1
  action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "not found"
      status_code  = "404"
    }
  }
  condition {
    path_pattern {
      values = ["/metrics"]
    }
  }
}

resource "aws_lb_listener_rule" "backend" {
  listener_arn = local.main_listener
  priority     = 10
  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.backend.arn
  }
  condition {
    path_pattern {
      values = ["/api/*", "/healthz", "/readyz"]
    }
  }
}

# ---- Task definitions ----
resource "aws_ecs_task_definition" "backend" {
  family                   = "${var.name}-backend"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.backend_cpu
  memory                   = var.backend_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = var.task_role_arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  volume {
    name = "tmp"
  }
  volume {
    name = "cache"
  }
  container_definitions = jsonencode([{
    name                   = "backend"
    image                  = var.backend_image
    essential              = true
    readonlyRootFilesystem = true
    user                   = "10001:10001"
    command                = ["uvicorn", "otflens.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
    portMappings           = [{ containerPort = 8000, protocol = "tcp" }]
    environment = [for k, v in merge(local.base_env, { OTFLENS_RUN_MIGRATIONS = tostring(var.run_migrations_on_start) }) : { name = k, value = v }]
    secrets      = local.secrets
    mountPoints  = local.writable_mounts
    logConfiguration = local.log_config["backend"]
    healthCheck = {
      command     = ["CMD-SHELL", "curl -fsS http://127.0.0.1:8000/healthz || exit 1"]
      interval    = 15
      timeout     = 5
      retries     = 5
      startPeriod = 40
    }
    linuxParameters = {
      capabilities = { drop = ["ALL"] }
    }
  }])
  tags = var.tags
}

resource "aws_ecs_task_definition" "worker" {
  family                   = "${var.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.worker_cpu
  memory                   = var.worker_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = var.task_role_arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  volume {
    name = "tmp"
  }
  volume {
    name = "cache"
  }
  container_definitions = jsonencode([{
    name                   = "worker"
    image                  = var.backend_image
    essential              = true
    readonlyRootFilesystem = true
    user                   = "10001:10001"
    command                = ["/bin/sh", "-c", "exec celery -A otflens.worker.celery_app worker --loglevel=INFO --concurrency=$${OTFLENS_WORKER_CONCURRENCY:-4}"]
    environment            = [for k, v in local.base_env : { name = k, value = v }]
    secrets                = local.secrets
    mountPoints            = local.writable_mounts
    logConfiguration       = local.log_config["worker"]
    stopTimeout            = 120
    linuxParameters = {
      capabilities = { drop = ["ALL"] }
    }
  }])
  tags = var.tags
}

resource "aws_ecs_task_definition" "frontend" {
  family                   = "${var.name}-frontend"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  volume {
    name = "tmp"
  }
  container_definitions = jsonencode([{
    name                   = "frontend"
    image                  = var.frontend_image
    essential              = true
    readonlyRootFilesystem = true
    user                   = "101:101"
    portMappings           = [{ containerPort = 8080, protocol = "tcp" }]
    mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
    logConfiguration       = local.log_config["frontend"]
    linuxParameters = {
      capabilities = { drop = ["ALL"] }
    }
  }])
  tags = var.tags
}

# ---- Services ----
resource "aws_ecs_service" "backend" {
  name                              = "${var.name}-backend"
  cluster                           = aws_ecs_cluster.this.id
  task_definition                   = aws_ecs_task_definition.backend.arn
  desired_count                     = var.backend_desired_count
  launch_type                       = "FARGATE"
  health_check_grace_period_seconds = 90
  enable_execute_command            = false
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  network_configuration {
    subnets          = var.service_subnet_ids
    security_groups  = [aws_security_group.service.id]
    assign_public_ip = var.assign_public_ip
  }
  load_balancer {
    target_group_arn = aws_lb_target_group.backend.arn
    container_name   = "backend"
    container_port   = 8000
  }
  depends_on = [aws_lb_listener_rule.backend]
  tags       = var.tags
}

resource "aws_ecs_service" "worker" {
  name            = "${var.name}-worker"
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.worker.arn
  desired_count   = var.worker_desired_count
  launch_type     = "FARGATE"
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  network_configuration {
    subnets          = var.service_subnet_ids
    security_groups  = [aws_security_group.service.id]
    assign_public_ip = var.assign_public_ip
  }
  tags = var.tags
}

resource "aws_ecs_service" "frontend" {
  name            = "${var.name}-frontend"
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.frontend.arn
  desired_count   = var.frontend_desired_count
  launch_type     = "FARGATE"
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  network_configuration {
    subnets          = var.service_subnet_ids
    security_groups  = [aws_security_group.service.id]
    assign_public_ip = var.assign_public_ip
  }
  load_balancer {
    target_group_arn = aws_lb_target_group.frontend.arn
    container_name   = "frontend"
    container_port   = 8080
  }
  depends_on = [aws_lb_listener.https, aws_lb_listener.http_forward]
  tags       = var.tags
}

output "alb_dns_name" {
  value = aws_lb.this.dns_name
}

output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "service_security_group_id" {
  description = "Allow this group in your RDS / ElastiCache security groups."
  value       = aws_security_group.service.id
}
