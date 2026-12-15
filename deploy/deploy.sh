#!/usr/bin/env bash
set -euo pipefail

# Restricted deployment entrypoint for VM-1 (~/.ssh/authorized_keys: restrict,command="/home/ubuntu/psn/deploy.sh").
# Accepts ONLY an immutable ghcr.io/sai7teja/psn-exporter:<sha40>@sha256:<digest64> reference.

IMAGE_REF="${SSH_ORIGINAL_COMMAND:-${1:-}}"

if [[ ! "${IMAGE_REF}" =~ ^ghcr\.io/sai7teja/psn-exporter:[0-9a-f]{40}@sha256:[0-9a-f]{64}$ ]]; then
  echo "ERROR: Invalid or mutable image reference rejected." >&2
  exit 2
fi

PSN_DIR="/home/ubuntu/psn"
DEPLOY_ENV="${PSN_DIR}/deploy.env"
TMP_ENV="${PSN_DIR}/deploy.env.tmp"

if docker image inspect "${IMAGE_REF}" >/dev/null 2>&1; then
  echo "Image ${IMAGE_REF} already cached locally; skipping pull (0 bytes transferred)."
else
  echo "Pulling new verified image ${IMAGE_REF}..."
  docker pull "${IMAGE_REF}"
fi

echo "Running container self-check..."
docker run --rm --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m --cap-drop=ALL --security-opt=no-new-privileges:true --memory=192m "${IMAGE_REF}" --check

printf 'PSN_EXPORTER_IMAGE=%s\n' "${IMAGE_REF}" > "${TMP_ENV}"
chmod 0644 "${TMP_ENV}"
mv -f "${TMP_ENV}" "${DEPLOY_ENV}"

# Keep current + previous image for instant rollback, prune older psn-exporter images
CURRENT_ID="$(docker image inspect -f '{{.Id}}' "${IMAGE_REF}")"
mapfile -t OLD_IDS < <(
  docker images --no-trunc --format '{{.CreatedAt}}\t{{.ID}}' ghcr.io/sai7teja/psn-exporter \
    | sort -r \
    | awk -v cur="${CURRENT_ID}" '$NF != cur {print $NF}' \
    | awk '!seen[$0]++' \
    | tail -n +2
)
for old_id in "${OLD_IDS[@]}"; do
  docker rmi -f "${old_id}" >/dev/null 2>&1 || true
done

echo "Deployed ${IMAGE_REF} cleanly."
