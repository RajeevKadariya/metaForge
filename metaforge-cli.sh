#!/usr/bin/env bash
# Run the MetaForge CLI from a checkout.
set -euo pipefail
cd "$(dirname "$0")"
if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python -m metaforge.cli.main "$@"
fi
exec python3 -m metaforge.cli.main "$@"
