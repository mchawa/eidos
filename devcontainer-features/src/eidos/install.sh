#!/bin/sh
set -eu

VERSION="${VERSION:-latest}"
SEMANTIC="${SEMANTIC:-false}"
PYTHON_VERSION="${PYTHONVERSION:-3.14}"

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: Script must be run as root. Use sudo, su, or add 'USER root' to your Dockerfile before running this script." >&2
    exit 1
fi

install_system_packages() {
    if command -v apt-get >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -y
        apt-get install -y --no-install-recommends "$@"
        rm -rf /var/lib/apt/lists/*
    elif command -v apk >/dev/null 2>&1; then
        apk add --no-cache "$@"
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y "$@"
        dnf clean all
    elif command -v microdnf >/dev/null 2>&1; then
        microdnf install -y "$@"
        microdnf clean all
    elif command -v yum >/dev/null 2>&1; then
        yum install -y "$@"
        yum clean all
    else
        echo "ERROR: No supported package manager (apt-get, apk, dnf, microdnf, yum) found to install $*." >&2
        exit 1
    fi
}

# 1. Ensure curl, ca-certificates, tar, and git are present
set --
command -v curl >/dev/null 2>&1 || set -- "$@" curl
command -v git >/dev/null 2>&1 || set -- "$@" git
command -v tar >/dev/null 2>&1 || set -- "$@" tar
if [ ! -f /etc/ssl/certs/ca-certificates.crt ] && [ ! -f /etc/pki/tls/certs/ca-bundle.crt ] && [ ! -f /etc/ssl/cert.pem ]; then
    set -- "$@" ca-certificates
fi

if [ "$#" -gt 0 ]; then
    echo "==> Installing missing system prerequisites ($*)..."
    install_system_packages "$@"
fi

# 2. Isolate uv cache in a temporary directory that is purged on exit to keep OCI layers minimal
UV_CACHE_DIR="$(mktemp -d)"
export UV_CACHE_DIR
trap 'rm -rf "${UV_CACHE_DIR}"' EXIT

# 3. Ensure uv is available on PATH (pinned release archive + hardcoded SHA-256 verification)
UV_VERSION="0.13.13"
UV_INSTALL_DIR="/usr/local/bin"
export PATH="/usr/local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
    ARCH="$(uname -m)"
    case "${ARCH}" in
        x86_64|amd64)
            UV_ARCH="x86_64"
            ;;
        aarch64|arm64)
            UV_ARCH="aarch64"
            ;;
        *)
            echo "ERROR: Unsupported CPU architecture '${ARCH}' for pinned uv ${UV_VERSION}." >&2
            exit 1
            ;;
    esac

    if [ -f /etc/alpine-release ] || { command -v ldd >/dev/null 2>&1 && ldd --version 2>&1 | grep -qi musl; }; then
        UV_LIBC="musl"
    else
        UV_LIBC="gnu"
    fi

    UV_TARGET="${UV_ARCH}-unknown-linux-${UV_LIBC}"
    case "${UV_TARGET}" in
        x86_64-unknown-linux-gnu)
            UV_EXPECTED_SHA256="f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9"
            ;;
        x86_64-unknown-linux-musl)
            UV_EXPECTED_SHA256="926d1122d4033fc7ff0d710d65430d98fdb2fad1fd527ee7fb78ad244910a271"
            ;;
        aarch64-unknown-linux-gnu)
            UV_EXPECTED_SHA256="0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e"
            ;;
        aarch64-unknown-linux-musl)
            UV_EXPECTED_SHA256="f6eab0649a3544e687ef5ecacac27130054fbbb53251f9bc97302bd10cd95fbe"
            ;;
        *)
            echo "ERROR: Unsupported target '${UV_TARGET}' for pinned uv ${UV_VERSION}." >&2
            exit 1
            ;;
    esac

    UV_ARCHIVE="uv-${UV_TARGET}.tar.gz"
    UV_URL="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_ARCHIVE}"
    UV_ARCHIVE_PATH="${UV_CACHE_DIR}/${UV_ARCHIVE}"
    UV_EXTRACT_DIR="${UV_CACHE_DIR}/uv-extract"

    echo "==> Installing pinned uv ${UV_VERSION} (${UV_TARGET}) to ${UV_INSTALL_DIR}..."
    curl -fsSL -o "${UV_ARCHIVE_PATH}" "${UV_URL}"

    if command -v sha256sum >/dev/null 2>&1; then
        UV_ACTUAL_SHA256="$(sha256sum "${UV_ARCHIVE_PATH}" | awk '{print $1}')"
    elif command -v shasum >/dev/null 2>&1; then
        UV_ACTUAL_SHA256="$(shasum -a 256 "${UV_ARCHIVE_PATH}" | awk '{print $1}')"
    else
        echo "ERROR: Neither sha256sum nor shasum is available to verify ${UV_ARCHIVE}." >&2
        exit 1
    fi

    if [ "${UV_ACTUAL_SHA256}" != "${UV_EXPECTED_SHA256}" ]; then
        echo "ERROR: SHA-256 verification failed for ${UV_ARCHIVE}: expected ${UV_EXPECTED_SHA256}, got ${UV_ACTUAL_SHA256}." >&2
        exit 1
    fi

    mkdir -p "${UV_EXTRACT_DIR}" "${UV_INSTALL_DIR}"
    tar -xzf "${UV_ARCHIVE_PATH}" -C "${UV_EXTRACT_DIR}"
    if [ -f "${UV_EXTRACT_DIR}/uv-${UV_TARGET}/uv" ]; then
        UV_BIN_SRC="${UV_EXTRACT_DIR}/uv-${UV_TARGET}"
    else
        UV_BIN_SRC="${UV_EXTRACT_DIR}"
    fi
    cp "${UV_BIN_SRC}/uv" "${UV_INSTALL_DIR}/uv"
    if [ -f "${UV_BIN_SRC}/uvx" ]; then
        cp "${UV_BIN_SRC}/uvx" "${UV_INSTALL_DIR}/uvx"
    fi
    chmod a+rx "${UV_INSTALL_DIR}/uv" "${UV_INSTALL_DIR}/uvx" 2>/dev/null || true
fi

# 4. Validate Python version constraint for optional [semantic] ONNX Runtime extra (requires Python 3.11-3.14)
if [ "${SEMANTIC}" = "true" ]; then
    case "${PYTHON_VERSION}" in
        3.11*|3.12*|3.13*|3.14*)
            ;;
        *)
            echo "==> Note: eidos-ai[semantic] requires Python 3.11-3.14 for prebuilt onnxruntime wheels (requested '${PYTHON_VERSION}'); clamping to 3.14."
            PYTHON_VERSION="3.14"
            ;;
    esac
fi

# 5. Construct PyPI package specifier (strip optional leading 'v' from version tags like 'v0.5.0')
PKG="eidos-ai"
if [ "${SEMANTIC}" = "true" ]; then
    PKG="eidos-ai[semantic]"
fi
CLEAN_VERSION="${VERSION#v}"
if [ -n "${CLEAN_VERSION}" ] && [ "${CLEAN_VERSION}" != "latest" ]; then
    PKG="${PKG}==${CLEAN_VERSION}"
fi

# 6. Provision Python and install Eidos CLI system-wide via uv without caching wheels in the image layer
export UV_TOOL_BIN_DIR="/usr/local/bin"
export UV_TOOL_DIR="/usr/local/share/uv/tools"
export UV_PYTHON_INSTALL_DIR="/usr/local/share/uv/python"

mkdir -p "${UV_TOOL_BIN_DIR}" "${UV_TOOL_DIR}" "${UV_PYTHON_INSTALL_DIR}"

echo "==> Installing Python ${PYTHON_VERSION} into ${UV_PYTHON_INSTALL_DIR}..."
uv python install "${PYTHON_VERSION}"

echo "==> Installing ${PKG} (Python ${PYTHON_VERSION}) into ${UV_TOOL_DIR}..."
uv tool install --no-cache --force --python "${PYTHON_VERSION}" "${PKG}"

chmod -R a+rX /usr/local/share/uv /usr/local/bin/eidos

EIDOS_VER="$(/usr/local/bin/eidos --version)"
echo "✅ Eidos Dev Container Feature installed: ${EIDOS_VER}"

