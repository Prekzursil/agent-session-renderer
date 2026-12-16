#!/usr/bin/env bash
# Stage a relocatable CPython + the engine package into cockpit/src-tauri/resources/engine.
#
# POSIX companion to cockpit/scripts/stage-engine.ps1 for Linux (x86_64 / aarch64) and macOS
# (arm64 / x86_64) builds. Uses uv-managed python-build-standalone so the bundled desktop
# engine runs with -I isolation and zero ambient user-Python dependency.

set -euo pipefail

PYTHON_VERSION="3.12"
NO_SLIM=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --python-version)
      PYTHON_VERSION="$2"
      shift 2
      ;;
    --no-slim)
      NO_SLIM=1
      shift
      ;;
    *)
      echo "usage: $0 [--python-version 3.12] [--no-slim]" >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${SCRIPT_DIR}/../.." && pwd)"
DEST="${REPO}/cockpit/src-tauri/resources/engine"

echo "repo   : ${REPO}"
echo "dest   : ${DEST}"

uv python install "${PYTHON_VERSION}" >/dev/null
UV_DIR="$(uv python dir)"

OS_UNAME="$(uname -s)"
ARCH_UNAME="$(uname -m)"
case "${OS_UNAME}" in
  Linux)  OS_TAG="linux" ;;
  Darwin) OS_TAG="macos" ;;
  *)
    echo "FAILED:stage-engine unsupported POSIX host OS: ${OS_UNAME}" >&2
    exit 1
    ;;
esac

case "${ARCH_UNAME}" in
  x86_64|amd64)  ARCH_PAT="x86_64" ;;
  aarch64|arm64) ARCH_PAT="aarch64" ;;
  *)
    echo "FAILED:stage-engine unsupported host arch: ${ARCH_UNAME}" >&2
    exit 1
    ;;
esac

SRC=""
for candidate in "${UV_DIR}"/cpython-"${PYTHON_VERSION}"*-"${OS_TAG}"-"${ARCH_PAT}"*; do
  if [[ -d "${candidate}" && -x "${candidate}/bin/python3" ]]; then
    SRC="${candidate}"
    break
  fi
done

if [[ -z "${SRC}" ]]; then
  echo "FAILED:stage-engine no uv-managed CPython ${PYTHON_VERSION} (${OS_TAG}-${ARCH_PAT}) under ${UV_DIR}" >&2
  exit 1
fi
echo "source : ${SRC}"

rm -rf "${DEST}"
mkdir -p "${DEST}"
cp -a "${SRC}/." "${DEST}/"

if [[ "${NO_SLIM}" -eq 0 ]]; then
  for rel in test idlelib tkinter turtledemo lib2to3 ensurepip; do
    for target in "${DEST}"/lib/python*/"${rel}"; do
      if [[ -d "${target}" ]]; then
        rm -rf "${target}"
        echo "  dropped ${target#"${DEST}"}"
      fi
    done
  done
  find "${DEST}" -type d -name "__pycache__" -prune -exec rm -rf {} +
fi

while IFS= read -r -d '' marker; do
  rm -f "${marker}"
  echo "  removed PEP 668 marker ${marker#"${DEST}"}"
done < <(find "${DEST}" -type f -name "EXTERNALLY-MANAGED" -print0)

PY="${DEST}/bin/python3"
echo "installing engine into staged interpreter..."
"${PY}" -m pip install --quiet --disable-pip-version-check "${REPO}"

VERIFY_DIR="$(mktemp -d)"
trap 'rm -rf "${VERIFY_DIR}"' EXIT
(
  cd "${VERIFY_DIR}"
  PROBE="$("${PY}" -I -c "import llm_anthology, os; print(os.path.dirname(llm_anthology.__file__))")"
  echo "  engine importable (-I) at: ${PROBE}"
  "${PY}" -I -m llm_anthology.sidecar --help >/dev/null
)

BYTES="$(find "${DEST}" -type f -exec wc -c {} + | awk 'END { print $1 }')"
echo "staged OK: ${BYTES} bytes at ${DEST}"
echo "SUCCESS:stage-engine"
