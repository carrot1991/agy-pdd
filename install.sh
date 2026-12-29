#!/usr/bin/env sh
# One-command installer / updater / uninstaller for agy-pdd (macOS & Linux)
# Remote install:
#   curl -fsSL https://raw.githubusercontent.com/carrot1991/agy-pdd/main/install.sh | sh
# Local source install (symlink):
#   ./install.sh
# Options:
#   update [args...]     Forward update subcommand to scripts/install.py
#   config [args...]     Forward config subcommand to scripts/install.py
#   --ref <branch|tag>   Install a specific branch or tag (default: main)
#   --copy               Copy runtime files instead of symlinking when run from a local checkout
#   --uninstall          Remove agy-pdd from ~/.gemini/config/plugins/agy-pdd
#   --skip-validate      Skip local E2E validation during install

set -eu

REPO_SLUG="carrot1991/agy-pdd"
PLUGIN_NAME="agy-pdd"
LEGACY_PLUGIN_NAME="plan-dev-review"
GLOBAL_PLUGINS_DIR="${HOME}/.gemini/config/plugins"
TARGET_PATH="${GLOBAL_PLUGINS_DIR}/${PLUGIN_NAME}"
LEGACY_PATH="${GLOBAL_PLUGINS_DIR}/${LEGACY_PLUGIN_NAME}"

# Forward maintenance subcommands (`update`, `config`) directly to scripts/install.py
if [ $# -gt 0 ] && { [ "$1" = "update" ] || [ "$1" = "config" ]; }; then
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 (3.10+) is required to run agy-pdd." >&2
    exit 1
  fi
  INSTALL_PY=""
  if [ -n "${0:-}" ] && [ -f "$0" ]; then
    CANDIDATE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
    if [ -f "${CANDIDATE_DIR}/scripts/install.py" ]; then
      INSTALL_PY="${CANDIDATE_DIR}/scripts/install.py"
    fi
  fi
  if [ -z "$INSTALL_PY" ] && [ -f "${TARGET_PATH}/scripts/install.py" ]; then
    INSTALL_PY="${TARGET_PATH}/scripts/install.py"
  fi
  if [ -z "$INSTALL_PY" ]; then
    echo "Error: scripts/install.py not found (run from checkout or install agy-pdd first)." >&2
    exit 1
  fi
  exec python3 "$INSTALL_PY" "$@"
fi

REF="main"
UNINSTALL=0
COPY_MODE=0
SKIP_VALIDATE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --ref|--version)
      shift
      [ $# -gt 0 ] || { echo "Error: --ref requires a value" >&2; exit 1; }
      REF="$1"
      ;;
    --uninstall)
      UNINSTALL=1
      ;;
    --copy)
      COPY_MODE=1
      ;;
    --skip-validate)
      SKIP_VALIDATE=1
      ;;
    -h|--help)
      sed -n '2,14p' "$0" 2>/dev/null || true
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
  shift
done

if [ "$UNINSTALL" -eq 1 ]; then
  if [ -L "$TARGET_PATH" ]; then
    rm "$TARGET_PATH"
    echo "Removed symlink: ${TARGET_PATH}"
  elif [ -d "$TARGET_PATH" ]; then
    rm -rf "$TARGET_PATH"
    echo "Removed directory: ${TARGET_PATH}"
  else
    echo "${PLUGIN_NAME} is not installed at ${TARGET_PATH}."
  fi
  [ -L "$LEGACY_PATH" ] && rm "$LEGACY_PATH"
  exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 (3.10+) is required to run agy-pdd." >&2
  exit 1
fi

# Detect whether invoked from a local git checkout (vs piped via `curl ... | sh`)
LOCAL_DIR=""
if [ -n "${0:-}" ] && [ -f "$0" ]; then
  CANDIDATE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
  if [ -f "${CANDIDATE_DIR}/plugin.json" ] && [ -f "${CANDIDATE_DIR}/scripts/install.py" ]; then
    LOCAL_DIR="$CANDIDATE_DIR"
  fi
fi

EXTRA_FLAGS=""
[ "$SKIP_VALIDATE" -eq 1 ] && EXTRA_FLAGS="${EXTRA_FLAGS} --skip-validate"

if [ -n "$LOCAL_DIR" ]; then
  if [ "$COPY_MODE" -eq 1 ]; then
    # shellcheck disable=SC2086
    exec python3 "${LOCAL_DIR}/scripts/install.py" install --copy $EXTRA_FLAGS
  else
    # shellcheck disable=SC2086
    exec python3 "${LOCAL_DIR}/scripts/install.py" install --link $EXTRA_FLAGS
  fi
fi

# Remote install via tarball/zip download
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agy-pdd-install.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT INT TERM

if echo "$REF" | grep -q '^v[0-9]'; then
  ARCHIVE_URL="https://github.com/${REPO_SLUG}/archive/refs/tags/${REF}.tar.gz"
else
  ARCHIVE_URL="https://github.com/${REPO_SLUG}/archive/refs/heads/${REF}.tar.gz"
fi

echo "Downloading ${PLUGIN_NAME} (${REF}) from ${ARCHIVE_URL} ..."
if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$ARCHIVE_URL" -o "${TMP_DIR}/source.tar.gz"
elif command -v wget >/dev/null 2>&1; then
  wget -qO "${TMP_DIR}/source.tar.gz" "$ARCHIVE_URL"
else
  echo "Error: curl or wget is required for remote installation." >&2
  exit 1
fi

tar -xzf "${TMP_DIR}/source.tar.gz" -C "$TMP_DIR"
SRC_DIR="$(find "$TMP_DIR" -maxdepth 2 -name plugin.json -exec dirname {} \; | head -n 1)"
if [ -z "$SRC_DIR" ] || [ ! -f "${SRC_DIR}/scripts/install.py" ]; then
  echo "Error: downloaded archive is missing plugin.json or scripts/install.py" >&2
  exit 1
fi

# shellcheck disable=SC2086
python3 "${SRC_DIR}/scripts/install.py" install --copy $EXTRA_FLAGS
