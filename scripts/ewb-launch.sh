#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_BIN="${PROJECT_DIR}/.venv/bin/ewb-launch"

if [[ ! -x "${VENV_BIN}" ]]; then
  echo "ewb-mcp venv not initialized. Run: cd ${PROJECT_DIR} && python3 -m venv .venv && .venv/bin/pip install -e ." >&2
  exit 1
fi

if [[ $# -eq 0 ]]; then
  exec "${VENV_BIN}" open
elif [[ "$1" == "setup" || "$1" == "doctor" || "$1" == "open" || "$1" == -* ]]; then
  exec "${VENV_BIN}" "$@"
else
  exec "${VENV_BIN}" open "$@"
fi
