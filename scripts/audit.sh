#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# Auto-activate local .venv if present and not already active
if [ -z "${VIRTUAL_ENV:-}" ] && [ -f ".venv/bin/activate" ]; then
    set +u
    source .venv/bin/activate
    set -u
fi

ruff check src tests
mypy src
QT_QPA_PLATFORM=offscreen pytest --cov=thunar_action_hub --cov-branch --cov-report=term-missing --cov-fail-under=85
