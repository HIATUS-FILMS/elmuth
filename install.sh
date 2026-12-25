#!/usr/bin/env bash

# downloads the latest elmuth release and installs it into /opt/elmuth
# an update replaces the code and keeps what belongs to the person : settings, databases, programs, logs and the data of the addons

set -euo pipefail

REPO="HIATUS-FILMS/elmuth"
INSTALL_DIR="${ELMUTH_DIR:-/opt/elmuth}"
BACKUP_DIR="${INSTALL_DIR}-backups"
SERVICE_NAME="elmuth"
SERVICE_USER="elmuth"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
KEEP_DIRS=(settings databases programs logs)  # never replaced by an update
BACKUPS_KEPT=5

# a backup of what cannot be downloaded again, before anything is replaced
backup_data() {
    local items=() name stamp
    for name in settings databases programs addons; do
        if [ -e "${INSTALL_DIR}/${name}" ]; then
            items+=("${name}")
        fi
    done
    if [ "${#items[@]}" -eq 0 ]; then
        return 0
    fi
    stamp="$(date +%Y%m%d-%H%M%S)"
    mkdir -p "${BACKUP_DIR}"
    chmod 700 "${BACKUP_DIR}"
    tar -czf "${BACKUP_DIR}/elmuth-${stamp}.tar.gz" --exclude="__pycache__" -C "${INSTALL_DIR}" "${items[@]}"
    chmod 600 "${BACKUP_DIR}/elmuth-${stamp}.tar.gz"
    # only the last backups stay
    ls -1t "${BACKUP_DIR}"/elmuth-*.tar.gz | tail -n +$((BACKUPS_KEPT + 1)) | xargs -r rm -f
    echo "Backup of the data : ${BACKUP_DIR}/elmuth-${stamp}.tar.gz"
}

# copies the release into the install folder, $1 is the unpacked release
sync_files() {
    local source_dir="$1" addon relative target
    local keep_args=() tar_excludes=(--exclude=./.git --exclude=./venv --exclude=./.venv --exclude=./addons --exclude=__pycache__ "--exclude=*.pyc")
    local name
    for name in "${KEEP_DIRS[@]}"; do
        keep_args+=(! -name "${name}")
        tar_excludes+=("--exclude=./${name}")
    done
    mkdir -p "${INSTALL_DIR}/addons"

    # the code of elmuth : old files go, the folders of the person, the venv and the addons stay
    find "${INSTALL_DIR}" -mindepth 1 -maxdepth 1 ! -name venv ! -name addons "${keep_args[@]}" -exec rm -rf {} +
    (cd "${source_dir}" && tar "${tar_excludes[@]}" -cf - .) | tar -xf - -C "${INSTALL_DIR}"

    # the addons of the release are replaced one by one, their data/ folder and the addons installed by the person stay
    for addon in "${source_dir}"/addons/*/*/; do
        if [ ! -d "${addon}" ]; then
            continue
        fi
        relative="${addon#"${source_dir}/"}"
        target="${INSTALL_DIR}/${relative}"
        mkdir -p "${target}"
        find "${target}" -mindepth 1 -maxdepth 1 ! -name data -exec rm -rf {} +
        (cd "${addon}" && tar --exclude=./data --exclude=__pycache__ "--exclude=*.pyc" -cf - .) | tar -xf - -C "${target}"
    done
    find "${source_dir}/addons" -maxdepth 1 -type f -exec cp {} "${INSTALL_DIR}/addons/" \; 2>/dev/null || true
}

main() {
    if [ "${EUID}" -ne 0 ]; then
        echo "Run this script with sudo: sudo bash install.sh"
        exit 1
    fi

    # checking required tools before downloading anything
    local cmd
    for cmd in python3 tar curl useradd; do
        if ! command -v "${cmd}" >/dev/null 2>&1; then
            echo "Error: '${cmd}' is required but not installed."
            exit 1
        fi
    done

    if ! python3 -m venv --help >/dev/null 2>&1; then
        echo "Error: python3-venv is missing (e.g. apt install python3-venv)."
        exit 1
    fi

    local first_install="no"
    if [ ! -d "${INSTALL_DIR}/databases" ]; then
        first_install="yes"
    fi

    TMP_DIR="$(mktemp -d)"
    trap 'rm -rf "${TMP_DIR}"' EXIT

    # fetch latest release archive url from github api
    local release_api tarball_url
    release_api="https://api.github.com/repos/${REPO}/releases/latest"
    tarball_url="$(curl -fsSL "${release_api}" | python3 -c '
import json, sys
data = json.load(sys.stdin)
for asset in data.get("assets", []):
    name = asset.get("name", "")
    if name.endswith(".tar.gz"):
        print(asset["browser_download_url"])
        sys.exit(0)
print(data.get("tarball_url", ""))
')"

    if [ -z "${tarball_url}" ]; then
        echo "Error: could not find a release archive URL."
        exit 1
    fi

    curl -fsSL "${tarball_url}" -o "${TMP_DIR}/release.tar.gz"
    mkdir -p "${TMP_DIR}/src"
    tar -xzf "${TMP_DIR}/release.tar.gz" -C "${TMP_DIR}/src" --strip-components=1

    mkdir -p "${INSTALL_DIR}"
    backup_data
    sync_files "${TMP_DIR}/src"
    mkdir -p "${INSTALL_DIR}/settings" "${INSTALL_DIR}/databases" "${INSTALL_DIR}/programs" "${INSTALL_DIR}/logs"

    # create the virtual environment once and keep dependencies up to date
    if [ ! -f "${INSTALL_DIR}/venv/bin/python" ]; then
        python3 -m venv "${INSTALL_DIR}/venv"
    fi

    "${INSTALL_DIR}/venv/bin/pip" install --upgrade pip
    "${INSTALL_DIR}/venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

    # elmuth runs addons, so it does not run as root : its own user owns the folder
    if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
        useradd --system --home-dir "${INSTALL_DIR}" --shell /usr/sbin/nologin "${SERVICE_USER}"
    fi
    chown -R "${SERVICE_USER}:${SERVICE_USER}" "${INSTALL_DIR}"
    chmod 700 "${INSTALL_DIR}/settings" "${INSTALL_DIR}/databases"  # the keys and the passwords are in there

    # write the systemd unit so elmuth runs from the install folder
    cat > "${SERVICE_FILE}" <<UNIT
[Unit]
Description=Elmuth playout orchestration service
After=network.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
ExecStart=${INSTALL_DIR}/venv/bin/python ${INSTALL_DIR}/main.py
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
ReadWritePaths=${INSTALL_DIR}

[Install]
WantedBy=multi-user.target
UNIT

    # restart, so an update runs the new code : "enable --now" does nothing for a service that already runs
    systemctl daemon-reload
    systemctl enable "${SERVICE_NAME}"
    systemctl restart "${SERVICE_NAME}"

    echo "Done. Check status with: systemctl status ${SERVICE_NAME}"
    if [ "${first_install}" = "yes" ]; then
        sleep 4
        local token
        token="$(journalctl -u "${SERVICE_NAME}" -n 100 --no-pager 2>/dev/null | grep -o 'setup token : [0-9a-f]*' | tail -n 1 || true)"
        echo "First start : open http://<this server>:8080/setup (the port is in ${INSTALL_DIR}/settings/config.json)"
        echo "${token:-Read the setup token with: journalctl -u ${SERVICE_NAME} | grep 'setup token'}"
    fi
}

if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
    main "$@"
fi