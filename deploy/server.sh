#!/bin/bash
# Deploy one image of Drive Memory on the demo server, as root.
#
# The SSM command "drivemem-deploy" (infra/app/deploy.tf) writes this script, compose.yaml and
# deploy/Caddyfile to /opt/drivemem and then runs it with:
#   REPOSITORY=<registry>/drivemem PARAMETERS=/drivemem/env AWS_REGION=eu-central-1 \
#     /opt/drivemem/deploy.sh <git commit>
set -euo pipefail

tag="${1:-}"
if [[ ! "$tag" =~ ^[0-9a-f]{7,40}$ ]]; then
  echo "usage: deploy.sh <git commit, 7-40 hex digits>" >&2
  exit 2
fi
repository="${REPOSITORY:?set REPOSITORY}"
parameters="${PARAMETERS:?set PARAMETERS}"
region="${AWS_REGION:?set AWS_REGION}"
image="$repository:$tag"
cd "$(dirname "$0")"

echo "== image $image"
aws ecr get-login-password --region "$region" |
  docker login --username AWS --password-stdin "${repository%%/*}"
docker pull --quiet "$image"

# Settings: every parameter under $parameters, secrets decrypted, in a file only root can read.
# Values are single-quoted, so Compose takes them as they are.
echo "== settings from $parameters"
umask 077
aws ssm get-parameters-by-path --region "$region" --path "$parameters" --with-decryption \
  --output json |
  python3 -c '
import json, sys
for p in json.load(sys.stdin)["Parameters"]:
    name, value = p["Name"].rsplit("/", 1)[1], p["Value"]
    if "\x27" in value or "\n" in value:
        sys.exit(f"{name}: quotes and line breaks are not allowed in values")
    print(f"{name}=\x27{value}\x27")
' > .env.new
if ! grep -q "^JWT_SECRET=" .env.new; then
  rm -f .env.new
  echo "missing $parameters/JWT_SECRET: put the login secret into SSM first" >&2
  exit 1
fi
echo "IMAGE='$image'" >> .env.new
mv .env.new .env
cut -d= -f1 .env | tr '\n' ' '
echo

# Compose replaces only the containers whose image or settings changed, then waits until the
# health checks pass.
echo "== start"
docker compose up --detach --no-build --remove-orphans --wait --wait-timeout 180
docker compose ps --format "table {{.Service}}\t{{.Image}}\t{{.Status}}"

# Old images are not needed: going back means deploying an older commit from the registry.
docker image prune --all --force > /dev/null
echo "== deployed $tag"
