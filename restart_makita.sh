#!/usr/bin/env bash
# Contains service startup, readiness, and log helpers for restarting LM Studio, OPA, and agentMakita.

# Resolve the key for a launch. With a script path, save a newly entered key in the calling Bash session.
restart_makita_public_planning_key() {
    local -
    set +ax
    local key=${CODEX_API_KEY:-} prompted=false
    if (( $# )); then
        unset -f restart_makita_public_planning_key
    fi
    if [[ ! $key =~ [^[:space:]] ]]; then
        key=${OPENAI_API_KEY:-}
    fi
    if [[ -t 0 && ! $key =~ [^[:space:]] ]]; then
        prompted=true
        IFS= read -rs -p 'Enter your OpenAI API key ' key || key=
        printf '\n'
    fi
    if [[ ! $key =~ [^[:space:]] ]]; then
        printf 'An OpenAI API key is required for --public-planning. Export CODEX_API_KEY or OPENAI_API_KEY, or enter the key at the hidden prompt in a terminal.\n' >&2
        return 1
    fi
    if (( $# )); then
        if "$prompted"; then
            export "CODEX_API_KEY=$key" "OPENAI_API_KEY=$key" || return 1
        fi
        CODEX_API_KEY=$key "$BASH" -- "$1" --public-planning
    else
        CODEX_API_KEY=$key
    fi
}

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
    if [[ $# != 1 || $1 != --public-planning ]]; then
        unset -f restart_makita_public_planning_key
        printf 'Usage: source ./restart_makita.sh --public-planning\n' >&2
        return 2
    fi
    restart_makita_public_planning_key "${BASH_SOURCE[0]}"
    return $?
fi

set -euo pipefail

if [[ $# == 1 && $1 == --help ]]; then
    cat <<'EOF'
Usage: ./restart_makita.sh [--public-planning]
       source ./restart_makita.sh --public-planning
Start stopped components and restart running ones: LM Studio API, OPA, and both agentMakita user services.
List running components and ask for confirmation before restarting them.
Show command output, the LM Studio server log, and the systemd journals.
--public-planning launches the cloud-configured orchestrator in the foreground on port 8767 by default.
It uses an exported CODEX_API_KEY or OPENAI_API_KEY, in that order, or prompts with input hidden.
Source the script in Bash to export a newly entered key as both variables for the current session.
Overrides: LM_STUDIO_CLI, OPA_UNIT, OPA_PORT, MAKITA_PORT, MAKITA_STANDALONE_PORT.
EOF
    exit 0
fi

public_planning=false
orchestrator_port=8766
# Keep API keys out of the environment used to restart local components.
export -n CODEX_API_KEY OPENAI_API_KEY
if [[ $# == 1 && $1 == --public-planning ]]; then
    set +ax
    public_planning=true
    orchestrator_port=8767
    restart_makita_public_planning_key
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

# Apply the unit action selected before confirmation.
start_or_restart_unit() {
    local unit=$1
    if [[ ${unit_action[$unit]:-start} == restart ]]; then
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

# Check all restart targets before making any changes.
managed_units=("$opa_unit" "${units[1]}")
if ! "$public_planning"; then
    managed_units+=("${units[0]}")
fi
declare -A unit_action=()
restart_targets=()
for unit in "${managed_units[@]}"; do
    active_state=$(systemctl --user show --property=ActiveState --value -- "$unit")
    case $active_state in
        active|reloading|refreshing|activating)
            unit_action[$unit]=restart
            restart_targets+=("$unit")
            ;;
    esac
done
lm_url=http://127.0.0.1:1234/v1/models
lm_running=false
if probe "$lm_url"; then
    lm_running=true
    restart_targets+=('LM Studio API (port 1234)')
fi
if (( ${#restart_targets[@]} )); then
    printf 'Restarting would interrupt these running components:\n' >&2
    printf '  %s\n' "${restart_targets[@]}" >&2
    if [[ ! -t 0 ]]; then
        printf 'Restart requires confirmation in an interactive terminal.\n' >&2
        exit 1
    fi
    printf 'Restart these components? [y/N] ' >&2
    if ! read -r reply || [[ ${reply,,} != y && ${reply,,} != yes ]]; then
        printf 'Restart cancelled.\n' >&2
        exit 1
    fi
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

if "$lm_running"; then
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
