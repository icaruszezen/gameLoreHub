#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${GAMELORE_DATA_DIR:-/app/data}"
DEFAULT_UID=1000
DEFAULT_GID=1000

is_uint() {
    [[ "$1" =~ ^[0-9]+$ ]]
}

check_writable_as_user() {
    local uid="$1"
    local gid="$2"
    local target="$3"
    gosu "${uid}:${gid}" sh -c 'test -w "$1"' _ "$target"
}

# If the container was started directly as a non-root user (e.g. `docker run --user`),
# validate data directory writability and exec the server directly.
if [[ "$(id -u)" -ne 0 ]]; then
    mkdir -p "${DATA_DIR}" "${DATA_DIR}/games" 2>/dev/null || true
    if [[ ! -w "${DATA_DIR}" ]]; then
        echo "[entrypoint] ERROR: Data directory '${DATA_DIR}' is not writable by uid=$(id -u) gid=$(id -g)." >&2
        echo "[entrypoint] Hint: Adjust host directory ownership or remove explicit --user to let entrypoint auto-align permissions." >&2
        exit 1
    fi
    if [[ -e "${DATA_DIR}/global.db" && ! -w "${DATA_DIR}/global.db" ]]; then
        echo "[entrypoint] ERROR: '${DATA_DIR}/global.db' is not writable by uid=$(id -u) gid=$(id -g)." >&2
        exit 1
    fi
    exec "$@"
fi

mkdir -p "${DATA_DIR}"

HOST_UID="$(stat -c '%u' "${DATA_DIR}")"
HOST_GID="$(stat -c '%g' "${DATA_DIR}")"

if [[ -n "${PUID:-}" ]]; then
    if ! is_uint "${PUID}"; then
        echo "[entrypoint] ERROR: PUID must be a non-negative integer, got '${PUID}'." >&2
        exit 1
    fi
    TARGET_UID="${PUID}"
else
    TARGET_UID="${HOST_UID}"
fi

if [[ -n "${PGID:-}" ]]; then
    if ! is_uint "${PGID}"; then
        echo "[entrypoint] ERROR: PGID must be a non-negative integer, got '${PGID}'." >&2
        exit 1
    fi
    TARGET_GID="${PGID}"
else
    TARGET_GID="${HOST_GID}"
fi

# When neither PUID nor PGID is explicitly set and the mounted directory is owned by root:root
# (e.g. Docker auto-created an empty bind-mount directory on Linux), fall back to non-root 1000:1000.
if [[ -z "${PUID:-}" && -z "${PGID:-}" && "${TARGET_UID}" -eq 0 && "${TARGET_GID}" -eq 0 ]]; then
    TARGET_UID="${DEFAULT_UID}"
    TARGET_GID="${DEFAULT_GID}"
fi

if [[ "${TARGET_UID}" -eq 0 ]]; then
    mkdir -p "${DATA_DIR}/games"
    echo "[entrypoint] Starting GameLoreHub as root (uid=0 gid=${TARGET_GID}, data_dir=${DATA_DIR})"
    exec "$@"
fi

# Align top-level data directory & core database files only when ownership differs,
# avoiding slow recursive chown over large asset galleries on every restart.
if [[ "${HOST_UID}" != "${TARGET_UID}" || "${HOST_GID}" != "${TARGET_GID}" ]]; then
    chown "${TARGET_UID}:${TARGET_GID}" "${DATA_DIR}"
fi

mkdir -p "${DATA_DIR}/games"
if [[ "$(stat -c '%u:%g' "${DATA_DIR}/games")" != "${TARGET_UID}:${TARGET_GID}" ]]; then
    chown "${TARGET_UID}:${TARGET_GID}" "${DATA_DIR}/games"
fi

for db_file in "${DATA_DIR}/global.db" "${DATA_DIR}/global.db-wal" "${DATA_DIR}/global.db-shm"; do
    if [[ -e "${db_file}" && "$(stat -c '%u:%g' "${db_file}")" != "${TARGET_UID}:${TARGET_GID}" ]]; then
        chown "${TARGET_UID}:${TARGET_GID}" "${db_file}"
    fi
done

if [[ "${GAMELORE_FIX_PERMISSIONS:-false}" == "true" ]]; then
    chown -R "${TARGET_UID}:${TARGET_GID}" "${DATA_DIR}"
fi

# Ensure a writable HOME directory even when TARGET_UID is not listed in /etc/passwd (e.g. macOS/OrbStack uid=501).
RUNTIME_HOME="/tmp/gamelore-home"
mkdir -p "${RUNTIME_HOME}"
chown "${TARGET_UID}:${TARGET_GID}" "${RUNTIME_HOME}"
export HOME="${RUNTIME_HOME}"

if ! check_writable_as_user "${TARGET_UID}" "${TARGET_GID}" "${DATA_DIR}"; then
    echo "[entrypoint] ERROR: Data directory '${DATA_DIR}' is not writable by uid=${TARGET_UID} gid=${TARGET_GID}." >&2
    echo "[entrypoint] Hint: Set PUID/PGID in .env to match your host user or run with GAMELORE_FIX_PERMISSIONS=true once." >&2
    exit 1
fi

if [[ -e "${DATA_DIR}/global.db" ]] && ! check_writable_as_user "${TARGET_UID}" "${TARGET_GID}" "${DATA_DIR}/global.db"; then
    echo "[entrypoint] ERROR: '${DATA_DIR}/global.db' is not writable by uid=${TARGET_UID} gid=${TARGET_GID}." >&2
    echo "[entrypoint] Hint: Check host file permissions or set GAMELORE_FIX_PERMISSIONS=true once." >&2
    exit 1
fi

echo "[entrypoint] Starting GameLoreHub as uid=${TARGET_UID} gid=${TARGET_GID} (data_dir=${DATA_DIR})"
exec gosu "${TARGET_UID}:${TARGET_GID}" "$@"
