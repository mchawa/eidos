#!/usr/bin/env bash
set -e

# Import test library bundled with the devcontainer CLI
source dev-container-features-test-lib

check "eidos binary is on PATH and returns version" eidos --version
check "eidos semantic status reports runtime_available=true" bash -c '
  set -euo pipefail
  tmp_dir="$(mktemp -d)"
  trap "rm -rf \"${tmp_dir}\"" EXIT
  mkdir -p "${tmp_dir}/eidos"
  printf "version: 1\n" > "${tmp_dir}/eidos/eidos.yaml"
  status_json="$(eidos index semantic status -p "${tmp_dir}/eidos" --json)"
  echo "${status_json}" | grep -q "\"runtime_available\": true"
'
check "semantic ONNX runtime modules import cleanly" bash -c '
  set -euo pipefail
  eidos_bin="$(command -v eidos)"
  resolved_bin="$(readlink -f "${eidos_bin}" 2>/dev/null || echo "${eidos_bin}")"
  tool_python=""
  if [ -x /usr/local/share/uv/tools/eidos-ai/bin/python ]; then
    tool_python="/usr/local/share/uv/tools/eidos-ai/bin/python"
  elif [ -x "$(dirname "${resolved_bin}")/python" ]; then
    tool_python="$(dirname "${resolved_bin}")/python"
  else
    shebang_bin="$(head -n 1 "${resolved_bin}" | sed -E "s/^#![[:space:]]*//" | awk "{print \$1}")"
    case "$(basename "${shebang_bin}")" in
      python*)
        tool_python="${shebang_bin}"
        ;;
    esac
  fi
  if [ -z "${tool_python}" ] || [ ! -x "${tool_python}" ]; then
    echo "ERROR: Could not locate Python interpreter for eidos tool environment." >&2
    exit 1
  fi
  "${tool_python}" -c "import onnxruntime, tokenizers, numpy; print(onnxruntime.__version__, tokenizers.__version__, numpy.__version__)"
'

reportResults

