# A small VPC with one public subnet. The instance has a public IP so it can
# reach out (LLM APIs, ECR, S3, Session Manager) without a NAT gateway, which
# alone would cost more than the whole monthly budget. The only way in is
# public.tf's single rule: port 80 from CloudFront's address range, when
# public_access is on. Admin access is Session Manager, never SSH.

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_vpc" "main" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "${var.project}-vpc" }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.project}-igw" }
}

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.main.id
  cidr_block              = "10.42.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true
  tags                    = { Name = "${var.project}-public" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }
  tags = { Name = "${var.project}-public" }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_security_group" "app" {
  name        = "${var.project}-app"
  description = "Inbound only from CloudFront on 80 (public_access); outbound HTTPS, HTTP and Neo4j Bolt"
  vpc_id      = aws_vpc.main.id
  tags        = { Name = "${var.project}-app" }
}

# The only inbound rule is aws_vpc_security_group_ingress_rule.from_cloudfront in public.tf.

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.app.id
  description       = "LLM and Cohere APIs, ECR, S3, SSM, package repositories"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "http" {
  security_group_id = aws_security_group.app.id
  description       = "Package repository mirrors"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "neo4j_bolt" {
  security_group_id = aws_security_group.app.id
  description       = "Neo4j Aura (bolt+s)"
  ip_protocol       = "tcp"
  from_port         = 7687
  to_port           = 7687
  cidr_ipv4         = "0.0.0.0/0"
}
