#!/bin/bash
# Restore a backup made by backup.sh, replacing the current data.
#   usage: restore.sh <backups/rootcause-YYYYmmddTHHMMSSZ.dump>
set -euo pipefail
KEY="${1:?usage: restore.sh backups/<file>.dump}"
# shellcheck source=/dev/null
source /opt/rootcause/instance.env
cd "$(dirname "$0")"
COMPOSE=(docker compose -f docker-compose.aws.yml)

"${COMPOSE[@]}" stop worker api
aws s3 cp "s3://${OPS_BUCKET}/${KEY}" - --region "$AWS_REGION" \
  | "${COMPOSE[@]}" exec -T postgres pg_restore -U postgres -d rootcause --clean --if-exists --no-owner
"${COMPOSE[@]}" start api worker
echo "restored ${KEY}"
