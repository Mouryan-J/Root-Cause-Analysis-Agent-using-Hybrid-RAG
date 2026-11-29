# Amazon Linux 2023: the SSM agent is preinstalled, so Session Manager works
# without any inbound port.
data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

locals {
  registry = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com"
}

resource "aws_instance" "app" {
  ami                    = data.aws_ssm_parameter.al2023.value
  instance_type          = var.instance_type
  subnet_id              = aws_subnet.public.id
  vpc_security_group_ids = [aws_security_group.app.id]
  iam_instance_profile   = aws_iam_instance_profile.instance.name

  metadata_options {
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # containers cannot reach the instance credentials
    http_endpoint               = "enabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    project  = var.project
    region   = var.region
    bucket   = aws_s3_bucket.ops.bucket
    registry = local.registry
  })
  user_data_replace_on_change = true

  tags = { Name = "${var.project}-app" }

  lifecycle {
    # A newer AMI must not replace the server (and its data) on the next apply.
    ignore_changes = [ami]
  }
}
