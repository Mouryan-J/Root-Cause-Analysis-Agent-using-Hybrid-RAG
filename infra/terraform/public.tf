# Public HTTPS link (var.public_access): CloudFront in front of the server.
#
#   visitor --HTTPS--> CloudFront (https://<id>.cloudfront.net) --HTTP:80--> server (frontend, /api -> API)
#
# The server accepts port 80 only from CloudFront's published origin-facing
# address range, and the API refuses requests without the secret header that
# this distribution adds, so nobody can bypass CloudFront (or its HTTPS).
# The app's own limits (per visitor IP and in total, per day) cap AI spend.

# A fixed address, so the origin name CloudFront uses survives stop/start.
resource "aws_eip" "app" {
  domain = "vpc"
  tags   = { Name = "${var.project}-app" }
}

resource "aws_eip_association" "app" {
  instance_id   = aws_instance.app.id
  allocation_id = aws_eip.app.id
}

data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

resource "aws_vpc_security_group_ingress_rule" "from_cloudfront" {
  count             = var.public_access ? 1 : 0
  security_group_id = aws_security_group.app.id
  description       = "HTTP from CloudFront only"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront.id
}

resource "random_password" "origin_verify" {
  length  = 48
  special = false
}

# The app's public-mode settings, read into the server's .env at each deploy.
resource "aws_ssm_parameter" "origin_verify" {
  count = var.public_access ? 1 : 0
  name  = "/${var.project}/ORIGIN_VERIFY_SECRET"
  type  = "SecureString"
  value = random_password.origin_verify.result
}

resource "aws_ssm_parameter" "public_settings" {
  for_each = var.public_access ? {
    PUBLIC_MODE                     = "true"
    TRUST_CLOUDFRONT_VIEWER_ADDRESS = "true"
    PUBLIC_DAILY_LIMIT_PER_IP       = tostring(var.public_daily_limit_per_ip)
    PUBLIC_DAILY_LIMIT_TOTAL        = tostring(var.public_daily_limit_total)
  } : {}
  name  = "/${var.project}/${each.key}"
  type  = "String"
  value = each.value
}

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

# Forwards everything the app needs, including CloudFront-Viewer-Address
# (the visitor's IP, used for the per-visitor limit).
data "aws_cloudfront_origin_request_policy" "all_viewer_and_cloudfront" {
  name = "Managed-AllViewerAndCloudFrontHeaders-2022-06"
}

data "aws_cloudfront_response_headers_policy" "security" {
  name = "Managed-SecurityHeadersPolicy"
}

resource "aws_cloudfront_distribution" "app" {
  count           = var.public_access ? 1 : 0
  enabled         = true
  comment         = "${var.project} public demo"
  price_class     = "PriceClass_100"
  http_version    = "http2and3"
  is_ipv6_enabled = true

  origin {
    origin_id   = "app"
    domain_name = aws_eip.app.public_dns

    custom_origin_config {
      http_port                = 80
      https_port               = 443
      origin_protocol_policy   = "http-only"
      origin_ssl_protocols     = ["TLSv1.2"]
      origin_read_timeout      = 60
      origin_keepalive_timeout = 5
    }

    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin_verify.result
    }
  }

  # The app and its API: never cached.
  default_cache_behavior {
    target_origin_id           = "app"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods             = ["GET", "HEAD"]
    cache_policy_id            = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_viewer_and_cloudfront.id
    response_headers_policy_id = data.aws_cloudfront_response_headers_policy.security.id
    compress                   = true
  }

  # Next.js build assets are content-hashed, so they can be cached.
  ordered_cache_behavior {
    path_pattern               = "/_next/static/*"
    target_origin_id           = "app"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_viewer_and_cloudfront.id
    response_headers_policy_id = data.aws_cloudfront_response_headers_policy.security.id
    compress                   = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}
