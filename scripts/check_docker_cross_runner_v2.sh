#!/usr/bin/env bash
# Getrennte Runner, gleicher Inline-Cache-Vertrag wie beim GHCR-Release.
set -euo pipefail

mode="$1"
work="$RUNNER_TEMP/cross-runner-cache-proof"
mkdir -p "$work"
image="sr-cross-runner-cache"
container="sr-cross-runner-cache-$GITHUB_RUN_ID"
registry="sr-cross-runner-registry-$GITHUB_RUN_ID"
registry_address=127.0.0.1:5000
cleanup() {
  docker rm --force --volumes "$container" "$registry" >/dev/null 2>&1 || true
}
trap cleanup EXIT

mkdir "$work/source"
git archive HEAD | tar -x -C "$work/source"
version="$(python -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')"
export DOCKER_BUILDKIT=1

build() {
  local phase="$1" start
  shift
  start="$SECONDS"
  if ! docker build --progress=plain --build-arg BUILDKIT_INLINE_CACHE=1 "$@" \
    --label "org.opencontainers.image.source=https://github.com/$GITHUB_REPOSITORY" \
    --label "org.opencontainers.image.revision=$GITHUB_SHA" \
    --label "org.opencontainers.image.version=$version" --tag "$image:$phase" \
    "$work/source" > "$work/$phase.build.log" 2>&1; then
    echo "::error::Docker-Build fehlgeschlagen ($phase)."
    return 1
  fi
  printf '%s\n' "$((SECONDS - start))" > "$work/$phase.seconds"
  sha256sum "$work/source/requirements-runtime.lock" | cut -d ' ' -f 1 > "$work/$phase.lock"
  docker image inspect --format '{{json .RootFS.Layers}}' "$image:$phase" > "$work/$phase.layers.json"
}

smoke() {
  local phase="$1"
  docker run --detach --name "$container" --read-only --network none --cap-drop ALL \
    --security-opt no-new-privileges:true --tmpfs /tmp:size=256m,mode=1777 \
    --mount type=volume,destination=/state "$image:$phase"
  python scripts/container_release_v2.py smoke --container "$container" --version "$version" \
    --output "$work/$phase.smoke.json"
  docker exec "$container" python -m pip check
  docker exec -i "$container" python - <<'PY'
import json
import urllib.request

payload = {"connector_id": "binance", "api_key": "synthetic-key", "api_secret": "synthetic-secret"}
request = urllib.request.Request(
    "http://127.0.0.1:8010/api/v1/admin/cex-credentials",
    data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(request, timeout=30) as response:
    assert json.load(response)["status"] == "ok"
PY
  local volume before after
  volume="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/state"}}{{.Name}}{{end}}{{end}}' "$container")"
  [[ "$volume" =~ ^[a-f0-9]{64}$ ]]
  docker stop "$container" >/dev/null
  before="$(docker run --rm -i --network none --read-only --entrypoint python \
    -e STEUERREPORT_SYNTHETIC_VAULT_PROOF=1 --mount "type=volume,source=$volume,destination=/state,readonly" \
    "$image:$phase" - < scripts/check_vault_fixture_offline_v2.py)"
  docker start "$container" >/dev/null
  local ready=0
  for _ in $(seq 1 30); do
    if docker exec "$container" python -c 'from urllib.request import urlopen; urlopen("http://127.0.0.1:8010/health",timeout=3)' >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 1
  done
  test "$ready" = 1
  docker stop "$container" >/dev/null
  after="$(docker run --rm -i --network none --read-only --entrypoint python \
    -e STEUERREPORT_SYNTHETIC_VAULT_PROOF=1 --mount "type=volume,source=$volume,destination=/state,readonly" \
    "$image:$phase" - < scripts/check_vault_fixture_offline_v2.py)"
  test "$before" = "$after"
  docker rm --volumes "$container" >/dev/null
  printf '{"vault_readable_after_restart":true}\n' > "$work/$phase.restart.json"
}

if [ "$mode" = cold ]; then
  build cold
  python scripts/check_docker_dependency_cache_v2.py "$work/cold.build.log" --expect-dependency-miss
  smoke cold
  docker image save "$image:cold" | gzip -1 > "$work/cold.image.tar.gz"
  du -b "$work/cold.image.tar.gz" | cut -f 1 > "$work/cold.cache-bytes"
  exit 0
fi

test "$mode" = warm
if docker image inspect "$image:cold" >/dev/null 2>&1; then
  echo "::error::Der zweite Runner hat das Kalt-Image schon vor der Artefakt-Uebernahme lokal."
  exit 1
fi
docker load --input "$work/cold.image.tar.gz"
docker run --detach --name "$registry" --publish "$registry_address:5000" \
  docker.io/library/registry:3.0.0@sha256:5b12b22f21522fe69443079df04c0f3f42cb9977857f3c20404386652a6c6d8e
if ! curl --noproxy '*' --fail --silent --show-error --retry 8 --retry-all-errors \
  --retry-delay 1 --max-time 3 "http://$registry_address/v2/"; then
  docker logs --tail 20 "$registry" >&2
  exit 1
fi
cache_tag="$registry_address/sr-cache:cold"
docker tag "$image:cold" "$cache_tag"
docker push "$cache_tag"
docker pull "$cache_tag"
cache_ref="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$cache_tag" | grep '^127\.0\.0\.1:5000/sr-cache@')"
[[ "$cache_ref" =~ ^127\.0\.0\.1:5000/sr-cache@sha256:[a-f0-9]{64}$ ]]
printf '%s\n' "$cache_ref" > "$work/warm.cache-ref"

printf '\n# Synthetic source change for the cross-runner proof\n' >> "$work/source/src/steuerreport_v2/__init__.py"
build warm --cache-from "type=registry,ref=$cache_ref"
cmp "$work/cold.lock" "$work/warm.lock"
python scripts/check_docker_dependency_cache_v2.py "$work/warm.build.log"
python - "$work" <<'PY'
import json
from pathlib import Path
import sys

work = Path(sys.argv[1])
cold = json.loads((work / "cold.layers.json").read_text())
warm = json.loads((work / "warm.layers.json").read_text())
# The Dockerfile adds five filesystem layers after the locked dependency install.
assert len(cold) == len(warm) and len(cold) > 5
assert cold[:-5] == warm[:-5], "runtime dependencies must have the same layer identity"
assert cold[-4] != warm[-4], "the source change must reach the rebuilt image"
PY
smoke warm

printf '\n# Synthetic lock change for invalidation\n' >> "$work/source/requirements-runtime.lock"
build changed-lock --cache-from "type=registry,ref=$cache_ref"
test "$(cat "$work/cold.lock")" != "$(cat "$work/changed-lock.lock")"
python scripts/check_docker_dependency_cache_v2.py "$work/changed-lock.build.log" --expect-dependency-miss
smoke changed-lock

cold_seconds="$(cat "$work/cold.seconds")"
warm_seconds="$(cat "$work/warm.seconds")"
changed_seconds="$(cat "$work/changed-lock.seconds")"
cache_bytes="$(cat "$work/cold.cache-bytes")"
printf 'Kalt: %s s · Cache: %s s · geänderter Lock: %s s · Transfer: %s Bytes\n' \
  "$cold_seconds" "$warm_seconds" "$changed_seconds" "$cache_bytes" >> "$GITHUB_STEP_SUMMARY"
