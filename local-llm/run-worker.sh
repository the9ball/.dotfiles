#!/usr/bin/env bash
# Run one Qwen worker task at a time.
# llama.cpp stays warm between tasks; the harness container is disposable.
set -euo pipefail

cd "$(dirname "$0")" || exit 1

: "${WORKSPACE:?Set WORKSPACE to the dedicated clone path}"
export WORKSPACE
# UID is a readonly variable in bash, so use HOST_UID/HOST_GID for compose.
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    HOST_UID="${HOST_UID-1000}"
    HOST_GID="${HOST_GID-1000}"
    ;;
  *)
    HOST_UID="${HOST_UID-$(id -u)}"
    HOST_GID="${HOST_GID-$(id -g)}"
    ;;
esac
# Require numeric Linux IDs so Docker cannot resolve an account name to root.
if [[ ! "$HOST_UID" =~ ^0*[1-9][0-9]{0,9}$ || ! "$HOST_GID" =~ ^0*[1-9][0-9]{0,9}$ ]] ||
  (( 10#$HOST_UID > 4294967294 || 10#$HOST_GID > 4294967294 )); then
  printf 'Refusing to start the harness: HOST_UID and HOST_GID must be positive numeric Linux IDs (UID/GID 0 is forbidden).\n' >&2
  exit 2
fi
export HOST_UID HOST_GID

# Exclusive lock: a second invocation fails instead of competing
# for CPU, RAM bandwidth and the single inference slot.
if command -v flock >/dev/null 2>&1; then
  exec 9>/tmp/qwen-worker.lock
  if ! flock -n 9; then
    echo "Another Qwen worker task is already running." >&2
    exit 1
  fi
else
  lock_directory="${TMPDIR:-/tmp}/qwen-worker.lock.d"
  lock_pid_file="$lock_directory/pid"

  # Release the directory lock only while it still belongs to this process.
  release_directory_lock() {
    local owner_pid
    if { IFS= read -r owner_pid < "$lock_pid_file"; } 2>/dev/null &&
      [[ "$owner_pid" == "$$" ]]; then
      rm -- "$lock_pid_file" && rmdir -- "$lock_directory"
    fi
  }

  # Defer signal exits until the lock owner has been recorded.
  lock_signal_status=0
  trap 'lock_signal_status=130' INT
  trap 'lock_signal_status=143' TERM
  # Let mkdir report whether it acquired the lock even on a group signal.
  if ! (trap '' INT TERM; exec mkdir -- "$lock_directory"); then
    owner_pid=unknown
    if { IFS= read -r recorded_pid < "$lock_pid_file"; } 2>/dev/null &&
      [[ "$recorded_pid" =~ ^[0-9]+$ ]]; then
      owner_pid="$recorded_pid"
    fi
    printf 'Could not acquire Qwen worker lock at %s (owner PID: %s).\n' "$lock_directory" "$owner_pid" >&2
    printf 'If the lock is stale, remove it with: rm -f -- %q && rmdir -- %q\n' "$lock_pid_file" "$lock_directory" >&2
    exit 1
  fi

  if ! printf '%s\n' "$$" > "$lock_pid_file"; then
    # mkdir succeeded here, so this invocation can roll back partial setup.
    rm -f -- "$lock_pid_file" && rmdir -- "$lock_directory"
    exit 1
  fi
  trap release_directory_lock EXIT
  # Exit on signals so the EXIT trap cleans up without resuming the task.
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if (( lock_signal_status != 0 )); then
    exit "$lock_signal_status"
  fi
fi

# Start inference once and keep it resident.
docker compose up -d llama

# Wait until llama.cpp answers HTTP readiness checks. /health returns
# 503 while the model is loading and 200 once it can serve requests,
# so this cannot be fooled by stale log lines from a previous run.
# The probe runs in a throwaway harness container because only the
# internal agent network can reach the llama service.
# Fail loudly on timeout or if the llama container died, instead of
# starting the harness against a dead endpoint.
ready=0
for _ in $(seq 1 120); do
  if [ -z "$(docker compose ps --status running -q llama)" ]; then
    echo "llama container is not running. Recent logs:" >&2
    docker compose logs --tail 50 llama >&2
    exit 1
  fi
  # Read the probe from stdin because some Docker wrappers reject -c.
  if docker compose run --rm -T --no-deps --entrypoint python3 harness - >/dev/null 2>&1 <<'PY'
import sys
import urllib.request

try:
    status = urllib.request.urlopen(
        "http://llama:8080/health", timeout=3
    ).status
except Exception:
    status = 0
sys.exit(0 if status == 200 else 1)
PY
  then
    ready=1
    break
  fi
  sleep 5
done
if [ "$ready" -ne 1 ]; then
  echo "Timed out waiting for llama.cpp to become ready." >&2
  docker compose logs --tail 50 llama >&2
  exit 1
fi

# Disposable harness for this task.
if [[ $# -gt 0 && ! -t 0 ]]; then
  docker compose run --rm -T harness "$@"
else
  docker compose run --rm harness "$@"
fi

# llama.cpp is left running for the next task.
# Stop everything with: docker compose down
