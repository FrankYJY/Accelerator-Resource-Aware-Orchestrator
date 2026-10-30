#!/usr/bin/env bash
# One-line convenience wrapper around the Python launcher.
# Usage: ./scripts/start_all.sh <config.json|config.yaml>
set -euo pipefail
exec python -m orchestrator.launch --config "${1:?usage: $0 <config>}" "${@:2}"
