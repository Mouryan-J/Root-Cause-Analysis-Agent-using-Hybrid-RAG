#!/bin/bash
# Deploy one image tag on the server. Runs as root through Session Manager
# (the GitHub deploy workflow or scripts/aws/deploy.ps1), from the bundle
# directory that holds docker-compose.aws.yml and these scripts.
#   usage: deploy.sh <image-tag>
set -euo pipefail

TAG="${1:?usage: deploy.sh <image-tag>}"
# shellcheck source=/dev/null
source /opt/rootcause/instance.env # PROJECT, AWS_REGION, OPS_BUCKET, REGISTRY (written at first boot)
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"
COMPOSE=(docker compose -f docker-compose.aws.yml)

echo "== secrets: Parameter Store /${PROJECT} -> ${APP_DIR}/.env (root only)"
umask 077
aws ssm get-parameters-by-path --region "$AWS_REGION" --path "/${PROJECT}" --with-decryption --output json \
  | python3 "$APP_DIR/write_env.py" "$APP_DIR/.env.new" "$PROJECT"
{
  echo "API_IMAGE=${REGISTRY}/${PROJECT}-api:${TAG}"
  echo "FRONTEND_IMAGE=${REGISTRY}/${PROJECT}-frontend:${TAG}"
} >> "$APP_DIR/.env.new"
mv "$APP_DIR/.env.new" "$APP_DIR/.env"

echo "== images: ${TAG}"
aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null
"${COMPOSE[@]}" pull --quiet

echo "== start"
"${COMPOSE[@]}" up -d --remove-orphans

echo "== wait for the API"
for _ in $(seq 1 60); do
  status="$(docker inspect --format '{{.State.Health.Status}}' "$("${COMPOSE[@]}" ps -q api)" 2>/dev/null || true)"
  [ "$status" = "healthy" ] && break
  sleep 5
done
if [ "$status" != "healthy" ]; then
  "${COMPOSE[@]}" logs --tail 50 api
  echo "API did not become healthy" >&2
  exit 1
fi

# Seed the dependency graph once (Neo4j Aura keeps it between deploys).
if grep -q '^NEO4J_URI=.' "$APP_DIR/.env" && [ ! -f /opt/rootcause/graph-seeded ]; then
  echo "== seed the dependency graph"
  "${COMPOSE[@]}" --profile seed run --rm graph-seed && touch /opt/rootcause/graph-seeded
fi

docker image prune -af --filter "until=168h" >/dev/null || true
"${COMPOSE[@]}" ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
echo "== deployed ${TAG}"
