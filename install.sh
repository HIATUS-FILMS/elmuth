#!/usr/bin/env bash

# downloads the latest elmuth release and installs it into /opt/elmuth

set -euo pipefail

REPO="HIATUS-FILMS/elmuth"
INSTALL_DIR="/opt/elmuth"
SERVICE_NAME="elmuth"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

if [ "${EUID}" -ne 0 ]; then
    echo "Run this script with sudo: sudo bash install.sh"
    exit 1
fi

# checking required tools before downloading anything
for cmd in python3 tar curl; do
    if ! command -v "${cmd}" >/dev/null 2>&1; then
        echo "Error: '${cmd}' is required but not installed."
        exit 1
    fi
done

if ! python3 -m venv --help >/dev/null 2>&1; then
    echo "Error: python3-venv is missing (e.g. apt install python3-venv)."
    exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

# fetch latest release archive url from github api
RELEASE_API="https://api.github.com/repos/${REPO}/releases/latest"
TARBALL_URL="$(curl -fsSL "${RELEASE_API}" | python3 -c '
import json, sys
data = json.load(sys.stdin)
for asset in data.get("assets", []):
    name = asset.get("name", "")
    if name.endswith(".tar.gz"):
        print(asset["browser_download_url"])
        sys.exit(0)
print(data.get("tarball_url", ""))
')"

if [ -z "${TARBALL_URL}" ]; then
    echo "Error: could not find a release archive URL."
    exit 1
fi

curl -fsSL "${TARBALL_URL}" -o "${TMP_DIR}/release.tar.gz"
mkdir -p "${TMP_DIR}/src"
tar -xzf "${TMP_DIR}/release.tar.gz" -C "${TMP_DIR}/src" --strip-components=1

mkdir -p "${INSTALL_DIR}"

# copy source files while keeping local settings and databases
if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
        --exclude ".git/" \
        --exclude ".venv/" \
        --exclude "venv/" \
        --exclude "__pycache__/" \
        --exclude "*.pyc" \
        --exclude "settings/" \
        --exclude "databases/" \
        "${TMP_DIR}/src/" "${INSTALL_DIR}/"
else
    find "${INSTALL_DIR}" -mindepth 1 -maxdepth 1 \
        ! -name "venv" \
        ! -name "settings" \
        ! -name "databases" \
        -exec rm -rf {} +
    cp -r "${TMP_DIR}/src/." "${INSTALL_DIR}/"
    rm -rf "${INSTALL_DIR}/.git" "${INSTALL_DIR}/venv" "${INSTALL_DIR}/.venv"
fi

mkdir -p "${INSTALL_DIR}/settings" "${INSTALL_DIR}/databases"

# create the virtual environment once and keep dependencies up to date
if [ ! -f "${INSTALL_DIR}/venv/bin/python" ]; then
    python3 -m venv "${INSTALL_DIR}/venv"
fi

"${INSTALL_DIR}/venv/bin/pip" install --upgrade pip
"${INSTALL_DIR}/venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

# write the systemd unit so elmuth runs from /opt/elmuth
cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=Elmuth playout orchestration service
After=network.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}
ExecStart=${INSTALL_DIR}/venv/bin/python ${INSTALL_DIR}/main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now "${SERVICE_NAME}"

echo "Done. Check status with: systemctl status ${SERVICE_NAME}"