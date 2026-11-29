#!/bin/bash
# Dump the database to S3 (s3://<ops bucket>/backups/, kept 30 days).
# scripts/aws/stop.ps1 runs this before stopping the server.
set -euo pipefail
# shellcheck source=/dev/null
source /opt/rootcause/instance.env
cd "$(dirname "$0")"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
key="backups/${PROJECT}-${stamp}.dump"
docker compose -f docker-compose.aws.yml exec -T postgres pg_dump -U postgres -d rootcause -Fc \
  | aws s3 cp - "s3://${OPS_BUCKET}/${key}" --region "$AWS_REGION" --sse AES256
size="$(aws s3api head-object --bucket "$OPS_BUCKET" --key "$key" --region "$AWS_REGION" --query ContentLength --output text)"
if [ "${size:-0}" -lt 1024 ]; then
  echo "backup ${key} is only ${size} bytes; something went wrong" >&2
  exit 1
fi
echo "backup written: s3://${OPS_BUCKET}/${key} (${size} bytes)"
