#!/usr/bin/env bash
# Check agentMakita's dependencies and offer to install each missing component.
set -uo pipefail

usage() {
    printf 'Usage: bash install_dependencies.sh [--check]\n'
    printf 'Run from a regular user shell. --check reports status without installing anything.\n'
}

case "${1:-}" in
    "") check_only=false ;;
    --check) check_only=true ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac
if (( $# > 1 )); then
    usage >&2
    exit 2
fi

user_bin="$HOME/.local/bin"
export PATH="${CODEX_INSTALL_DIR:-$user_bin}:$user_bin:$HOME/.lmstudio/bin:$PATH"
db_path=${MAKITA_GEOIP_DB:-"$HOME/.local/share/agentmakita/GeoLite2-Country.mmdb"}
kernel=$(uname -s)
architecture=$(uname -m)
missing=0

has() { command -v "$1" >/dev/null 2>&1; }
check_coreutils() { has timeout && has sha256sum; }

confirm() {
    local answer
    printf '%s [y/N] ' "$1" >&2
    IFS= read -r answer && [[ $answer =~ ^([yY]|[yY][eE][sS])$ ]]
}

ensure() {
    local label=$1 check=$2 install=$3
    shift 3
    if "$check" "$@"; then
        printf 'Found %s\n' "$label"
        return
    fi
    printf 'Missing %s\n' "$label"
    if ! "$check_only" && confirm "Install $label?"; then
        if "$install" "$@" && "$check" "$@"; then
            printf 'Ready %s\n' "$label"
            return
        fi
        printf 'Could not verify %s after installation. See Getting started in README.md.\n' "$label" >&2
    fi
    missing=1
}

apt_install() {
    if [[ $kernel != Linux ]] || ! has apt-get; then
        printf 'Install the package with your platform package manager. APT package name: %s\n' "$1" >&2
        return 1
    fi
    if (( EUID == 0 )); then
        apt-get install -- "$@"
    elif has sudo; then
        sudo apt-get install -- "$@"
    else
        printf 'Installing %s with APT requires sudo or an administrator.\n' "$1" >&2
        return 1
    fi
}

check_python() { python3 -B -c 'import sys, ssl, tomllib; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; }

check_certs() {
    if [[ $kernel == Linux ]]; then
        [[ -s /etc/ssl/certs/ca-certificates.crt ]]
    else
        check_python && python3 -B -c 'import ssl; ssl.create_default_context()'
    fi
}

check_reader() { python3 -B -c 'import maxminddb' 2>/dev/null; }

check_identity() { python3 -B -c 'import jwt; from jwt.algorithms import ECAlgorithm; from cryptography.hazmat.primitives.asymmetric import ec; raise SystemExit(int(jwt.__version__.split(".")[0]) < 2)' 2>/dev/null; }

install_python_modules() {
    local module=$1
    shift
    if ! check_python; then
        printf 'Set up Python 3.11+ before installing %s.\n' "$module" >&2
        return 1
    fi
    local interpreter
    interpreter=$(python3 -B -c 'import sys; print(sys.executable)') || return 1
    if [[ $kernel == Linux && $interpreter == /usr/bin/python3 ]] && has apt-get; then
        apt_install "$@"
    elif python3 -B -c 'import sys; sys.exit(sys.prefix == sys.base_prefix)' && python3 -B -m pip --version >/dev/null 2>&1; then
        python3 -B -m pip install "$module"
    else
        printf 'Activate a Python virtual environment with pip, then rerun this installer.\n' >&2
        return 1
    fi
}

install_reader() { install_python_modules maxminddb python3-maxminddb; }
install_identity() { install_python_modules 'PyJWT[crypto]>=2' python3-jwt python3-cryptography; }

download() {
    curl --disable --proto '=https' --proto-redir '=https' -fsSL "$@"
}

vendor_install() (
    local runner=$1 url=$2 installer
    if ! has curl; then
        printf 'Install curl before running this vendor installer.\n' >&2
        return 1
    fi
    installer=$(mktemp) || return 1
    trap 'rm -f -- "$installer"' EXIT
    download --output "$installer" "$url" && "$runner" "$installer"
)

install_codex() { vendor_install sh https://chatgpt.com/codex/install.sh; }
install_lm_studio() { vendor_install bash https://lmstudio.ai/install.sh; }

check_opa() {
    local version
    version=$(opa version 2>/dev/null) && [[ $version =~ (^|$'\n')Version:[[:blank:]]+1\. ]]
}

install_opa() (
    local binary scratch checksum actual url
    case "$kernel/$architecture" in
        Linux/x86_64) binary=opa_linux_amd64_static ;;
        Linux/aarch64|Linux/arm64) binary=opa_linux_arm64_static ;;
        *) printf 'Use the OPA installation instructions linked in README.md for this platform.\n' >&2; return 1 ;;
    esac
    if ! has curl || ! has sha256sum; then
        printf 'Install curl and GNU coreutils before downloading OPA.\n' >&2
        return 1
    fi
    url="https://www.openpolicyagent.org/downloads/latest/$binary"
    scratch=$(mktemp -d) || return 1
    trap 'rm -rf -- "$scratch"' EXIT
    download --output "$scratch/opa" "$url" &&
        download --output "$scratch/checksum" "$url.sha256" &&
        read -r checksum _ < "$scratch/checksum" &&
        actual=$(sha256sum "$scratch/opa") &&
        [[ $checksum =~ ^[[:xdigit:]]{64}$ && ${actual%% *} == "$checksum" ]] &&
        chmod 755 "$scratch/opa" && "$scratch/opa" version >/dev/null &&
        mkdir -p -- "$user_bin" && install -m 755 -- "$scratch/opa" "$user_bin/opa"
)

check_db() {
    python3 -B - "$1" 2>/dev/null <<'PY'
import sys
import maxminddb

with maxminddb.open_database(sys.argv[1]) as reader:
    record = reader.get("8.8.8.8") or {}
    sys.exit(not record.get("country", {}).get("iso_code"))
PY
}

install_db() (
    local month previous_month temp archive
    if ! check_reader || ! has curl || ! has gzip; then
        printf 'Install maxminddb, curl, and gzip before downloading the database.\n' >&2
        return 1
    fi
    if [[ -e $db_path || -L $db_path ]]; then
        printf 'The configured file already exists. Move it aside or choose a new MAKITA_GEOIP_DB path and rerun.\n' >&2
        return 1
    fi
    month=$(date -u +%Y-%m) || return 1
    previous_month=$(python3 -B -c 'from datetime import datetime, timedelta, timezone; print((datetime.now(timezone.utc).replace(day=1) - timedelta(days=1)).strftime("%Y-%m"))') || return 1
    mkdir -p -- "$(dirname -- "$db_path")" || return 1
    temp=$(mktemp "${db_path}.XXXXXX") || return 1
    archive="$temp.gz"
    trap 'rm -f -- "$temp" "$archive"' EXIT
    local base=https://download.db-ip.com/free/dbip-country-lite
    if ! download --output "$archive" "$base-$month.mmdb.gz"; then
        download --output "$archive" "$base-$previous_month.mmdb.gz" || return 1
    fi
    gzip -dc -- "$archive" > "$temp" && check_db "$temp" && ln -T -- "$temp" "$db_path"
)

lm_server_models() {
    local settings lm_port probe_timeout
    settings=$(python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/makita_config.py" --service-settings) || return 1
    read -r _ _ _ lm_port _ probe_timeout _ <<< "$settings"
    curl --disable --noproxy '*' -fsS --max-time "$probe_timeout" "http://127.0.0.1:$lm_port/v1/models" 2>/dev/null
}

find_lms() {
    local candidate
    for candidate in "${LM_STUDIO_CLI:-lms.exe}" lms; do
        if has "$candidate"; then
            lms=$candidate
            return
        fi
    done
    return 1
}

check_lm_studio() {
    find_lms || lm_server_models | python3 -B -c 'import json, sys; sys.exit(not isinstance(json.load(sys.stdin)["data"], list))' 2>/dev/null
}

model_list_contains() {
    python3 -B -c '
import json
import re
import sys

try:
    data = json.load(sys.stdin)
    keys = [item["id"] for item in data["data"]] if isinstance(data, dict) else [item["modelKey"] for item in data]
except (KeyError, TypeError, ValueError):
    sys.exit(2)

name = sys.argv[1].lower().rsplit("/", 1)[-1]
pattern = re.compile(re.escape(name) + r"(?:$|[@:]|-gguf$|-mlx$)")
sys.exit(not any(pattern.match(key.lower().rsplit("/", 1)[-1]) for key in keys))
' "$model" 2>/dev/null
}

check_model_library() {
    local models
    models=$(timeout 10 "$lms" ls --llm --json 2>/dev/null) || return 2
    model_list_contains <<< "$models"
}

check_systemd() {
    has systemctl && has systemd-run && has journalctl &&
        systemctl --user show-environment >/dev/null 2>&1
}

ensure 'Python 3.11+ with SSL and tomllib' check_python apt_install python3
ensure 'CA certificates for HTTPS' check_certs apt_install ca-certificates
ensure curl has apt_install curl
ensure gzip has apt_install gzip
ensure tar has apt_install tar
ensure Git has apt_install git
ensure 'GNU coreutils (timeout and sha256sum)' check_coreutils apt_install coreutils
ensure 'Codex CLI' has install_codex codex
ensure 'OPA 1.x' check_opa install_opa
ensure 'LM Studio local inference (llmster or desktop)' check_lm_studio install_lm_studio
ensure 'PyJWT with cryptography' check_identity install_identity
ensure 'Python maxminddb' check_reader install_reader
ensure 'Country MMDB (DB-IP Country Lite, CC BY 4.0)' check_db install_db "$db_path"

if ! model=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &&
        python3 -B -c 'from makita_config import local_model; print(local_model())'); then
    model_status=3
elif lm_server_models | model_list_contains; then
    model_status=0
elif ! "$check_only" && find_lms && has timeout &&
        confirm 'Check the downloaded model library with the LM Studio CLI (may start LM Studio)?'; then
    check_model_library
    model_status=$?
else
    model_status=2
fi
case $model_status in
    0) printf 'Found local model %s\n' "$model" ;;
    3)
        printf 'Could not determine the local model. Check Python and model_defaults.toml.\n' >&2
        missing=1
        ;;
    1)
        printf 'Missing local model %s\n' "$model"
        printf '%s\n' 'Download it in LM Studio or set MAKITA_LOCAL_MODEL to an installed model ID and rerun.' \
            'This check uses [local] synthesizer in model_defaults.toml when MAKITA_LOCAL_MODEL is unset.'
        if ! "$check_only" && confirm "Download $model with LM Studio (may be several GB)?"; then
            if ! "$lms" get "$model" || ! check_model_library; then
                printf 'Model download could not be verified. Check LM Studio and its model directory.\n' >&2
                missing=1
            fi
        else
            missing=1
        fi
        ;;
    *)
        printf 'Could not check model %s. Start LM Studio or llmster and rerun, or check its model library.\n' "$model"
        missing=1
        ;;
esac

if check_systemd; then
    printf 'Found systemd user services\n'
else
    printf 'Optional systemd user services unavailable. Use the foreground commands in README.md.\n'
fi

if has powershell.exe; then
    printf 'Found Windows PowerShell interop. For device location, enable Windows Location services if desired.\n'
else
    printf 'Windows PowerShell interop unavailable. See the device location options in README.md.\n'
fi

printf 'For this terminal, run: export PATH="${CODEX_INSTALL_DIR:-$HOME/.local/bin}:$HOME/.local/bin:$HOME/.lmstudio/bin:$PATH"\n'
exit "$missing"
