#!/usr/bin/env bash
set -euo pipefail

LABEL="io.github.oink-ddc-sync"
INSTALL_SCRIPT="${HOME}/.local/bin/oink-ddc-sync"
CONFIG_DIR="${HOME}/.config/oink-ddc-sync"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
PURGE_CONFIG=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --purge-config)
      PURGE_CONFIG=1
      shift
      ;;
    --help|-h)
      cat <<'USAGE'
Usage: ./macos/uninstall.sh [options]

Options:
  --purge-config  Also delete ~/.config/oink-ddc-sync/
  --help, -h      Show this help message
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

USER_UID="$(id -u)"
launchctl bootout "gui/${USER_UID}/${LABEL}" 2>/dev/null || launchctl unload "${PLIST_PATH}" 2>/dev/null || true

if [[ -f "${PLIST_PATH}" ]]; then
  rm -f "${PLIST_PATH}"
  echo "[OK] Removed ${PLIST_PATH}"
fi

if [[ -f "${INSTALL_SCRIPT}" ]]; then
  rm -f "${INSTALL_SCRIPT}"
  echo "[OK] Removed ${INSTALL_SCRIPT}"
fi

if [[ "${PURGE_CONFIG}" -eq 1 && -d "${CONFIG_DIR}" ]]; then
  rm -rf "${CONFIG_DIR}"
  echo "[OK] Removed ${CONFIG_DIR}"
else
  echo "[INFO] Kept config directory (${CONFIG_DIR}). Pass --purge-config to remove it."
fi

echo "[OK] oink-ddc-sync uninstalled from macOS."
