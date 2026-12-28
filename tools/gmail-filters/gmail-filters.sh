#!/usr/bin/env bash
# Run sync_filters.py from the caller's working directory, also through a symbolic link.
set -euo pipefail

# Resolve in a separate assignment so that a failure stops here: nested in another command it
# would be masked, and a sync_filters.py in the working directory could run instead.
launcher_path="$(readlink -f -- "${BASH_SOURCE[0]}")"
exec uv run --script "${launcher_path%/*}/sync_filters.py" "$@"
