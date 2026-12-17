#!/usr/bin/env bash
# Run one Qwen worker task at a time.
# llama.cpp stays warm between tasks; the harness container is disposable.
set -euo pipefail

cd "$(dirname "$0")" || exit 1

: "${WORKSPACE:?Set WORKSPACE to the dedicated clone path}"
export WORKSPACE
# UID is a readonly variable in bash, so use HOST_UID/HOST_GID for compose.
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
export HOST_UID HOST_GID

# Exclusive lock: a second invocation fails instead of competing
# for CPU, RAM bandwidth and the single inference slot.
exec 9>/tmp/qwen-worker.lock
if ! flock -n 9; then
  echo "Another Qwen worker task is already running." >&2
  exit 1
fi

# Start inference once and keep it resident.
docker compose up -d llama

# Wait until the model server reports it is listening.
# Fail loudly on timeout or if the llama container died, instead of
# starting the harness against a dead endpoint.
ready=0
for _ in $(seq 1 180); do
  if [ -z "$(docker compose ps --status running -q llama)" ]; then
    echo "llama container is not running. Recent logs:" >&2
    docker compose logs --tail 50 llama >&2
    exit 1
  fi
  if docker compose logs llama 2>/dev/null | grep -qi "listening"; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then
  echo "Timed out waiting for llama.cpp to start listening." >&2
  docker compose logs --tail 50 llama >&2
  exit 1
fi

# Disposable harness for this task.
docker compose run --rm harness

# llama.cpp is left running for the next task.
# Stop everything with: docker compose down
