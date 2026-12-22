#!/usr/bin/env bash
set -euo pipefail

IMAGE="${1:-quantpilot:local}"
HOST_PORT="${QUANTPILOT_SMOKE_PORT:-10000}"
TIMEOUT_SECONDS="${QUANTPILOT_SMOKE_TIMEOUT:-45}"
CONTAINER_NAME="${QUANTPILOT_SMOKE_CONTAINER:-quantpilot-smoke-$$}"
root_headers=""
root_body=""

cleanup() {
  local exit_code=$?
  rm -f "$root_headers" "$root_body"
  if [ "$exit_code" -ne 0 ]; then
    echo "Docker smoke test failed (exit code ${exit_code})." >&2
    if docker ps -a --format '{{.Names}}' | grep -Fxq "$CONTAINER_NAME"; then
      echo "=== Container logs (${CONTAINER_NAME}) ===" >&2
      docker logs "$CONTAINER_NAME" >&2 || true
      echo "=== End container logs ===" >&2
    fi
  fi
  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "Starting container '${CONTAINER_NAME}' from image '${IMAGE}' on 127.0.0.1:${HOST_PORT}..."
docker run -d \
  --name "$CONTAINER_NAME" \
  -p "127.0.0.1:${HOST_PORT}:10000" \
  "$IMAGE" >/dev/null

health_url="http://127.0.0.1:${HOST_PORT}/api/health"
root_url="http://127.0.0.1:${HOST_PORT}/"

echo "Polling ${health_url} (timeout: ${TIMEOUT_SECONDS}s)..."
health_body=""
for ((i = 1; i <= TIMEOUT_SECONDS; i++)); do
  if [ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || echo false)" != "true" ]; then
    echo "Container '${CONTAINER_NAME}' exited before becoming healthy." >&2
    exit 1
  fi
  if health_body="$(curl -fsS --max-time 2 "$health_url" 2>/dev/null)"; then
    break
  fi
  sleep 1
done

if [ -z "$health_body" ]; then
  echo "Timed out after ${TIMEOUT_SECONDS}s waiting for ${health_url}." >&2
  exit 1
fi

echo "Health endpoint returned: ${health_body}"
if ! printf '%s' "$health_body" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then
  echo "Unexpected /api/health payload: ${health_body}" >&2
  exit 1
fi

echo "Verifying built frontend HTML is served at ${root_url}..."
root_headers="$(mktemp)"
root_body="$(mktemp)"

http_code="$(curl -sS --max-time 5 -D "$root_headers" -o "$root_body" -w '%{http_code}' "$root_url")"
if [ "$http_code" != "200" ]; then
  echo "Expected HTTP 200 from ${root_url}, got ${http_code}." >&2
  exit 1
fi

if ! grep -iq '^content-type:.*text/html' "$root_headers"; then
  echo "Expected text/html Content-Type from ${root_url}, got:" >&2
  cat "$root_headers" >&2
  exit 1
fi

if grep -q '"QuantPilot API"' "$root_body"; then
  echo "Received unbuilt JSON fallback at ${root_url} instead of built frontend HTML." >&2
  exit 1
fi

if ! grep -iq '<!doctype html>' "$root_body" || ! grep -q '<div id="root">' "$root_body"; then
  echo "Root HTML response did not match expected built frontend index.html." >&2
  head -n 20 "$root_body" >&2
  exit 1
fi

echo "Verifying in-container pytest resolves pyproject.toml configuration..."
pytest_output="$(docker run --rm -e PYTHONPATH= "$IMAGE" pytest --collect-only -p no:cacheprovider 2>&1)"
printf '%s\n' "$pytest_output" | head -n 20

if ! printf '%s\n' "$pytest_output" | grep -q 'configfile: pyproject.toml'; then
  echo "Expected pytest inside container to load pyproject.toml." >&2
  exit 1
fi

if ! printf '%s\n' "$pytest_output" | grep -q 'testpaths: backend/tests'; then
  echo "Expected pytest inside container to use testpaths: backend/tests." >&2
  exit 1
fi

if ! printf '%s\n' "$pytest_output" | grep -q 'asyncio: mode=Mode.AUTO'; then
  echo "Expected pytest inside container to use asyncio_mode = auto." >&2
  exit 1
fi

echo "Docker smoke test and packaging parity checks passed."
