#!/usr/bin/env bash
# Regenerates the repository index in README.md (between the RECENT markers).
# Run locally or from the update-recent workflow. Requires python3.
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
exec python3 -I "$script_dir/update-recent-repos.py"
