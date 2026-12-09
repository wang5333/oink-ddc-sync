#!/usr/bin/env bash
set -euo pipefail

LABEL="io.github.oink-ddc-sync"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

INSTALL_BIN_DIR="${HOME}/.local/bin"
INSTALL_SCRIPT="${INSTALL_BIN_DIR}/oink-ddc-sync"
CONFIG_DIR="${HOME}/.config/oink-ddc-sync"
CONFIG_PATH="${CONFIG_DIR}/config.json"
LOG_DIR="${HOME}/Library/Logs"
PLIST_DIR="${HOME}/Library/LaunchAgents"
PLIST_PATH="${PLIST_DIR}/${LABEL}.plist"

CUSTOM_CONFIG=""
NO_START=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config|-c)
      CUSTOM_CONFIG="$2"
      shift 2
      ;;
    --no-start)
      NO_START=1
      shift
      ;;
    --help|-h)
      cat <<'USAGE'
Usage: ./macos/install.sh [options]

Options:
  --config, -c <path>  Copy an existing config.json to ~/.config/oink-ddc-sync/config.json
  --no-start           Install script, config, and LaunchAgent without loading it now
  --help, -h           Show this help message
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "${PYTHON_BIN}" ]]; then
  echo "ERROR: python3 is required on macOS." >&2
  exit 1
fi

if ! command -v m1ddc >/dev/null 2>&1 && [[ ! -x /opt/homebrew/bin/m1ddc ]] && [[ ! -x /usr/local/bin/m1ddc ]] && [[ ! -x "${HOME}/.local/bin/m1ddc" ]]; then
  echo "WARNING: m1ddc was not found. Install it first for Apple Silicon DDC/CI support:"
  echo "  brew install waydabber/m1ddc/m1ddc"
  echo "  (or download from https://github.com/waydabber/m1ddc)"
  echo ""
fi

mkdir -p "${INSTALL_BIN_DIR}" "${CONFIG_DIR}" "${LOG_DIR}" "${PLIST_DIR}"
install -m 755 "${SCRIPT_DIR}/oink_ddc_sync.py" "${INSTALL_SCRIPT}"
echo "[OK] Installed daemon script -> ${INSTALL_SCRIPT}"

if [[ -n "${CUSTOM_CONFIG}" ]]; then
  cp "${CUSTOM_CONFIG}" "${CONFIG_PATH}"
  echo "[OK] Copied config -> ${CONFIG_PATH}"
elif [[ ! -f "${CONFIG_PATH}" ]]; then
  if [[ -f "${REPO_ROOT}/config.json" ]]; then
    cp "${REPO_ROOT}/config.json" "${CONFIG_PATH}"
    echo "[OK] Copied ${REPO_ROOT}/config.json -> ${CONFIG_PATH}"
  else
    echo "[INFO] No config.json found yet; launching interactive setup wizard..."
    "${PYTHON_BIN}" "${INSTALL_SCRIPT}" --init --config "${CONFIG_PATH}"
  fi
else
  echo "[OK] Keeping existing config -> ${CONFIG_PATH}"
fi

"${PYTHON_BIN}" "${INSTALL_SCRIPT}" --validate --config "${CONFIG_PATH}"

cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${INSTALL_SCRIPT}</string>
    <string>--config</string>
    <string>${CONFIG_PATH}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/oink-ddc-sync.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/oink-ddc-sync.stderr.log</string>
</dict>
</plist>
EOF

echo "[OK] Wrote LaunchAgent -> ${PLIST_PATH}"

if [[ "${NO_START}" -eq 1 ]]; then
  echo "[INFO] --no-start set; skipping launchctl bootstrap."
  exit 0
fi

USER_UID="$(id -u)"
launchctl bootout "gui/${USER_UID}/${LABEL}" 2>/dev/null || launchctl unload "${PLIST_PATH}" 2>/dev/null || true
if launchctl bootstrap "gui/${USER_UID}" "${PLIST_PATH}" 2>/dev/null; then
  launchctl kickstart -k "gui/${USER_UID}/${LABEL}" 2>/dev/null || true
else
  launchctl load -w "${PLIST_PATH}"
fi

echo "[OK] LaunchAgent ${LABEL} is running."
echo "     Logs: ${LOG_DIR}/oink-ddc-sync.log"
