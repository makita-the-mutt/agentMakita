#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
units=(agentmakita-orchestrator.service agentmakita.service)
ports=("${MAKITA_PORT:-8766}" "${MAKITA_STANDALONE_PORT:-8765}")
opa_port=${OPA_PORT:-8181}
opa_unit=${OPA_UNIT:-agentmakita-opa.service}
started=$(date '+%Y-%m-%d %H:%M:%S')

if [[ ${1:-} == --help ]]; then
    cat <<'EOF'
Usage: ./restart_makita.sh
Restart the local LM Studio API, OPA, and both Makita user services.
Show command output, the LM Studio server log, and the systemd journals.
Overrides: LM_STUDIO_CLI, OPA_UNIT, OPA_PORT, MAKITA_PORT, MAKITA_STANDALONE_PORT.
EOF
    exit 0
fi

if [[ -v LM_STUDIO_CLI ]]; then
    lms=$LM_STUDIO_CLI
elif command -v lms.exe >/dev/null; then
    lms=lms.exe
else
    lms=lms
fi

export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
for command in "$lms" systemctl systemd-run journalctl curl timeout; do
    command -v "$command" >/dev/null || { printf 'Missing command: %s\n' "$command" >&2; exit 1; }
done
for port in "$opa_port" "${ports[@]}"; do
    if [[ ! $port =~ ^[1-9][0-9]{0,4}$ ]] || (( port > 65535 )); then
        printf 'Invalid TCP port: %s\n' "$port" >&2
        exit 1
    fi
done
for unit in "${units[@]}"; do
    if [[ $(systemctl --user show --property=LoadState --value -- "$unit") != loaded ]]; then
        printf 'Makita user service unavailable: %s\n' "$unit" >&2
        exit 1
    fi
done

probe() {
    curl --noproxy '*' --silent --fail --max-time 2 --output /dev/null "$1"
}

wait_for() {
    local label=$1 url=$2 deadline=$((SECONDS + 30))
    until probe "$url"; do
        if (( SECONDS >= deadline )); then
            printf '%s did not become ready at %s\n' "$label" "$url" >&2
            return 1
        fi
        sleep 1
    done
    printf '%s is ready.\n' "$label"
}

opa_url="http://127.0.0.1:$opa_port/health"
opa_state=$(systemctl --user show --property=LoadState --value -- "$opa_unit")
if [[ $opa_state != loaded ]]; then
    if [[ $opa_state != not-found || $opa_unit != agentmakita-opa.service ]] || probe "$opa_url"; then
        printf 'OPA is not managed by %s. Set OPA_UNIT to its user service, or stop the foreground OPA instance first.\n' "$opa_unit" >&2
        exit 1
    fi
    opa=$(command -v opa) || { printf 'Missing command: opa\n' >&2; exit 1; }
    "$opa" check --strict "$repo/policies"
fi

lm_log=$(mktemp)
show_logs() {
    local result=$?
    trap - EXIT
    if [[ -n ${lm_log_pid:-} ]]; then
        kill "$lm_log_pid" 2>/dev/null || true
        wait "$lm_log_pid" 2>/dev/null || true
    fi
    printf '\n--- LM Studio server log ---\n'
    if [[ -s $lm_log ]]; then
        cat -- "$lm_log"
    else
        printf 'No server log lines captured. CLI output is shown above.\n'
    fi
    rm -f -- "$lm_log"
    printf '\n--- OPA and Makita service journals ---\n'
    journalctl --since "$started" --no-pager --output=short-iso \
        --user-unit="$opa_unit" --user-unit="${units[0]}" --user-unit="${units[1]}" || true
    exit "$result"
}
trap show_logs EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

printf '\n--- Restart LM Studio API ---\n'
timeout --kill-after=2s 90s "$lms" log stream --source server >"$lm_log" 2>&1 &
lm_log_pid=$!
lm_url=http://127.0.0.1:1234/v1/models
if probe "$lm_url"; then
    timeout --kill-after=2s 30s "$lms" server stop
fi
timeout --kill-after=2s 30s "$lms" server start --port 1234
wait_for 'LM Studio API' "$lm_url"

printf '\n--- Restart OPA ---\n'
if [[ $opa_state == loaded ]]; then
    systemctl --user restart -- "$opa_unit"
else
    systemd-run --user --unit="$opa_unit" --collect --working-directory="$repo" \
        "$opa" run --server --addr="127.0.0.1:$opa_port" --authorization=basic "$repo/policies"
fi
wait_for OPA "$opa_url"

failed=0
for i in "${!units[@]}"; do
    unit=${units[i]}
    printf '\n--- Restart %s ---\n' "$unit"
    if ! systemctl --user restart -- "$unit" ||
        ! wait_for "$unit" "http://127.0.0.1:${ports[i]}/.well-known/agent-card.json"; then
        failed=1
    fi
done
exit "$failed"
