#!/usr/bin/env bash
# Contains service startup, readiness, and log helpers for restarting LM Studio, OPA, and agentMakita.
set -euo pipefail

if [[ $# == 1 && $1 == --help ]]; then
    cat <<'EOF'
Usage: ./restart_makita.sh [--public-planning]
Start stopped components and restart running ones: LM Studio API, OPA, and both agentMakita user services.
Show command output, the LM Studio server log, and the systemd journals.
--public-planning launches the cloud-configured orchestrator in the foreground on port 8767 by default.
It uses an exported CODEX_API_KEY or prompts for the key with input hidden.
Overrides: LM_STUDIO_CLI, OPA_UNIT, OPA_PORT, MAKITA_PORT, MAKITA_STANDALONE_PORT.
EOF
    exit 0
fi

public_planning=false
orchestrator_port=8766
if [[ $# == 1 && $1 == --public-planning ]]; then
    set +ax
    public_planning=true
    orchestrator_port=8767
    # Keep the key in this shell until the foreground orchestrator starts.
    export -n CODEX_API_KEY
    if [[ -t 0 && ! ${CODEX_API_KEY:-} =~ [^[:space:]] ]]; then
        read -rs -p 'Enter your OpenAI API key ' CODEX_API_KEY || CODEX_API_KEY=
        printf '\n'
    fi
    if [[ ! ${CODEX_API_KEY:-} =~ [^[:space:]] ]]; then
        printf 'CODEX_API_KEY is required for --public-planning. Export it or enter it at the hidden prompt in a terminal.\n' >&2
        exit 1
    fi
elif (( $# != 0 )); then
    printf 'Usage: ./restart_makita.sh [--public-planning]\n' >&2
    exit 2
fi

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
units=(agentmakita-orchestrator.service agentmakita.service)
entrypoints=(orchestrator.py a2a_server.py)
ports=("${MAKITA_PORT:-$orchestrator_port}" "${MAKITA_STANDALONE_PORT:-8765}")
opa_port=${OPA_PORT:-8181}
opa_unit=${OPA_UNIT:-agentmakita-opa.service}
started=$(date '+%Y-%m-%d %H:%M:%S')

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

# Test whether an HTTP endpoint responds successfully within two seconds.
probe() {
    curl --noproxy '*' --silent --fail --max-time 2 --output /dev/null "$1"
}

if "$public_planning"; then
    command -v python3 >/dev/null || { printf 'Missing command: python3\n' >&2; exit 1; }
    if [[ ${ports[0]} == "${ports[1]}" ]] || probe "http://127.0.0.1:${ports[0]}/.well-known/agent-card.json"; then
        printf 'Port %s is in use by an agentMakita listener or reserved for the standalone listener. Set MAKITA_PORT to a free port.\n' "${ports[0]}" >&2
        exit 1
    fi
fi

# Poll an endpoint until it is ready or the startup deadline expires.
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

# Restart an active systemd user unit or start it if it is stopped.
start_or_restart_unit() {
    local unit=$1
    if systemctl --user is-active --quiet -- "$unit"; then
        printf '\n--- Restarting %s (running) ---\n' "$unit"
        systemctl --user restart -- "$unit"
    else
        printf '\n--- Starting %s (not running) ---\n' "$unit"
        systemctl --user start -- "$unit"
    fi
}

# Start or restart an agentMakita user unit, creating a transient unit if needed and the port is free of responders.
start_makita_unit() {
    local unit=$1 entrypoint=$2 port=$3 url=$4 state python
    state=$(systemctl --user show --property=LoadState --value -- "$unit") || return 1
    case $state in
        loaded)
            start_or_restart_unit "$unit"
            ;;
        not-found)
            if probe "$url"; then
                printf '%s is already answering outside its user unit on port %s. Stop that listener first.\n' "$unit" "$port" >&2
                return 1
            fi
            python=$(command -v python3) || { printf 'Missing command: python3\n' >&2; return 1; }
            printf '\n--- Starting %s (creating transient user unit) ---\n' "$unit"
            systemd-run --user --unit="$unit" --collect --working-directory="$repo" \
                --property=Restart=on-failure --property=RestartSec=3s --setenv="PATH=$PATH" \
                "$python" -B -u "$repo/$entrypoint" --port "$port" --opa-port "$opa_port"
            ;;
        *)
            printf 'agentMakita user service unavailable: %s (load state: %s)\n' "$unit" "$state" >&2
            return 1
            ;;
    esac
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

# Print recent OPA and agentMakita unit logs, using the shared journal if needed.
show_service_journals() {
    local entries
    local -a query=(--since "$started" --quiet --no-pager --output=short-iso
                    --user-unit="$opa_unit" --user-unit="${units[0]}" --user-unit="${units[1]}")
    if entries=$(journalctl --user "${query[@]}" 2>/dev/null) && [[ -n $entries ]]; then
        printf '%s\n' "$entries"
        return
    fi
    # Without a separate persistent user journal, user services can log to the shared journal.
    entries=$(journalctl "${query[@]}") || true
    if [[ -n $entries ]]; then
        printf '%s\n' "$entries"
    else
        printf 'No journal entries available for the OPA and agentMakita user services since %s.\n' "$started"
    fi
}

# Stop log capture, show the LM Studio and service logs, and preserve the script's exit status.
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
    printf '\n--- OPA and agentMakita service journals ---\n'
    show_service_journals
    exit "$result"
}
trap show_logs EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

lm_url=http://127.0.0.1:1234/v1/models
lm_running=false
if probe "$lm_url"; then
    lm_running=true
    printf '\n--- Restarting LM Studio API (running) ---\n'
else
    printf '\n--- Starting LM Studio API (not responding) ---\n'
fi
timeout --kill-after=2s 90s "$lms" log stream --source server >"$lm_log" 2>&1 &
lm_log_pid=$!
if "$lm_running"; then
    timeout --kill-after=2s 30s "$lms" server stop
fi
timeout --kill-after=2s 30s "$lms" server start --port 1234
wait_for 'LM Studio API' "$lm_url"

if [[ $opa_state == loaded ]]; then
    start_or_restart_unit "$opa_unit"
else
    printf '\n--- Starting %s (creating transient user unit) ---\n' "$opa_unit"
    systemd-run --user --unit="$opa_unit" --collect --working-directory="$repo" \
        "$opa" run --server --addr="127.0.0.1:$opa_port" --authorization=basic "$repo/policies"
fi
wait_for OPA "$opa_url"

failed=0
for i in "${!units[@]}"; do
    if "$public_planning" && (( i == 0 )); then
        continue
    fi
    unit=${units[i]}
    port=${ports[i]}
    url="http://127.0.0.1:$port/.well-known/agent-card.json"
    if ! start_makita_unit "$unit" "${entrypoints[i]}" "$port" "$url" ||
        ! wait_for "$unit" "$url"; then
        failed=1
    fi
done
if "$public_planning" && (( failed == 0 )); then
    printf '\n--- Starting the public-planning orchestrator on port %s ---\n' "${ports[0]}"
    (
        export CODEX_API_KEY
        exec python3 -B "$repo/orchestrator.py" --port "${ports[0]}" --opa-port "$opa_port"
    )
fi
exit "$failed"
