#!/usr/bin/env bash
# Launch the MetaForge desktop app from a checkout.
set -euo pipefail
cd "$(dirname "$0")"
if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python -m metaforge.gui.app "$@"
fi
exec python3 -m metaforge.gui.app "$@"
