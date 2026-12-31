#!/usr/bin/env bash
# Build, scan and (only with --push) publish the six container images.
#
#   deployment/images/build-images.sh --registry <account>.dkr.ecr.ap-south-1.amazonaws.com/soc-prod [--tag <tag>] [--scan] [--push]
#
# STATUS: NOT RUN in the authoring session (no Docker daemon there). Read it before the first use.
#
#   --registry   registry and repository prefix. Images are <registry>/<name>:<tag>. The ECR repositories are created by
#                Terraform (module.ecr) as <name_prefix>/<name>; this value is also SOC_IMAGE_REGISTRY on the host.
#   --tag        default: the short git commit ID. The working tree must be clean, so a tag always names one commit.
#                ECR tags are immutable: a tag can be pushed once.
#   --scan       scan each image with Trivy and stop on HIGH or CRITICAL findings that have a fix. Needs `trivy` on PATH.
#   --push       push to the registry. Without it nothing leaves this machine. Log in first:
#                aws ecr get-login-password --region ap-south-1 | docker login --username AWS --password-stdin <account>.dkr.ecr.ap-south-1.amazonaws.com
#
# Writes deployment/images/build-<tag>.txt: one line per image with its digest. Record that file with the change
# request; deployment and rollback refer to images by this tag.
set -euo pipefail
cd "$(dirname "$0")/../.."

# name | Dockerfile | build context          (names must match docker-compose.yml and var.ecr_repositories)
IMAGES="
collector|collector/Dockerfile|collector
backend|backend/Dockerfile|.
workers|workers/Dockerfile|.
ai-agent|ai/Dockerfile|.
frontend|frontend/Dockerfile|frontend
reverse-proxy|reverse-proxy/Dockerfile|reverse-proxy
"
[ "${1:-}" = "--list" ] && { echo "$IMAGES" | sed '/^$/d'; exit 0; }

registry=""; tag=""; scan=0; push=0
while [ $# -gt 0 ]; do
  case "$1" in
    --registry) registry="$2"; shift 2 ;;
    --tag) tag="$2"; shift 2 ;;
    --scan) scan=1; shift ;;
    --push) push=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$registry" ] || { echo "--registry is required" >&2; exit 2; }
if [ -n "$(git status --porcelain)" ]; then echo "working tree is not clean: commit first, so the tag names exactly one commit" >&2; exit 2; fi
commit="$(git rev-parse HEAD)"
[ -n "$tag" ] || tag="$(git rev-parse --short=12 HEAD)"
case "$tag" in *[!A-Za-z0-9._-]*|"") echo "invalid tag: $tag" >&2; exit 2 ;; esac
if [ "$scan" -eq 1 ] && ! command -v trivy >/dev/null 2>&1; then echo "--scan needs trivy on PATH" >&2; exit 2; fi
[ -f ai/certs/global-bundle.pem ] || { echo "ai/certs/global-bundle.pem is missing (RDS certificate bundle, see ai/Dockerfile)" >&2; exit 2; }

record="deployment/images/build-$tag.txt"
: > "$record.tmp"
echo "$IMAGES" | sed '/^$/d' | while IFS='|' read -r name dockerfile context; do
  ref="$registry/$name:$tag"
  echo "== build $ref"
  docker build --pull --platform linux/amd64 -f "$dockerfile" -t "$ref" \
    --label "org.opencontainers.image.revision=$commit" --label "org.opencontainers.image.version=$tag" "$context"
  if [ "$scan" -eq 1 ]; then
    echo "== scan $ref"
    trivy image --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed --no-progress "$ref"
  fi
  if [ "$push" -eq 1 ]; then
    echo "== push $ref"
    docker push "$ref"
    digest="$(docker inspect --format '{{index .RepoDigests 0}}' "$ref")"
  else
    digest="not pushed (local image $(docker inspect --format '{{.Id}}' "$ref"))"
  fi
  echo "$name $tag $commit $digest" >> "$record.tmp"
done
mv "$record.tmp" "$record"
echo
echo "built tag $tag from commit $commit; record: $record"
[ "$push" -eq 1 ] || echo "NOT PUSHED. Re-run with --push after the scan results are accepted."
