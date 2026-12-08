#!/usr/bin/env bash
set -euo pipefail

echo "========================================================"
echo "🚀 Initializing Eidos Dev Container Environment..."
echo "========================================================"

export PATH="$HOME/.local/bin:$PATH"

# 1. Install Python 3.14 via uv (3.14 is the latest release with prebuilt onnxruntime wheels for [semantic])
echo "==> Ensuring Python 3.14 via uv..."
uv python install --default 3.14

# 2. Set up Python virtual environment and install Eidos CLI tool (with [semantic] extra)
echo "==> Setting up Eidos environment with Python 3.14..."
uv sync --all-extras --all-groups
uv tool install --force --editable ".[semantic]"

# 3. Install Living Portal frontend dependencies
if [ -d "src/eidos/portal/frontend" ] && command -v pnpm &>/dev/null; then
  echo "==> Installing Living Portal frontend dependencies via pnpm..."
  (cd src/eidos/portal/frontend && pnpm install)
fi

# 4. Install git hooks via prek
if [ -f "prek.toml" ] && command -v prek &>/dev/null && git rev-parse --git-dir &>/dev/null; then
  echo "==> Installing git hooks via prek..."
  prek install || true
fi

# 5. Validate Eidos specifications
if [ -f ".venv/bin/eidos" ]; then
  echo "==> Validating Eidos living specifications..."
  .venv/bin/eidos validate eidos || true
fi

echo "========================================================"
echo "✅ Eidos Dev Container Ready!"
echo "   - uv:         $(uv --version)"
echo "   - python:     $(python --version 2>/dev/null || echo 'not on PATH')"
echo "   - node:       $(node --version 2>/dev/null || echo 'not on PATH')"
echo "   - pnpm:       $(pnpm --version 2>/dev/null || echo 'not on PATH')"
echo "   - prek:       $(prek --version 2>/dev/null || echo 'not on PATH')"
echo "========================================================"
