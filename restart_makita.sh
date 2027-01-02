#!/usr/bin/env bash
# Contains service startup, readiness, and log helpers for restarting LM Studio, OPA, and agentMakita.

if [[ $# == 1 && $1 == --help ]]; then
    cat <<'EOF'
Usage: ./restart_makita.sh [--local | --cloud] [-debug]
       source ./restart_makita.sh [--local | --cloud] [-debug]
Start stopped components and restart running ones: LM Studio API, OPA, and both agentMakita user services.
List running components and ask for confirmation before restarting them.
Check the memory key first. Creating a key or importing plaintext chats requires confirmation.
Prepare worker keys, upgrade the legacy transient OPA service, and verify worker identities with OPA.
-debug prints service commands, streams LM Studio and service logs, and lists OPA capabilities and sources by agent role.
--cloud (default) runs the cloud orchestrator in the foreground on the configured port.
It uses an exported CODEX_API_KEY or OPENAI_API_KEY, in that order, or prompts with input hidden.
--local uses the background orchestrator service and skips the API key prompt.
Source the script in Bash to export a newly entered key as both variables for the current session.
Overrides: LM_STUDIO_CLI, OPA_UNIT, OPA_PORT, MAKITA_PORT, MAKITA_STANDALONE_PORT.
EOF
    return 0 2>/dev/null || exit 0
fi

# Resolve the key for a launch. With a script path, save a newly entered key in the calling Bash session.
restart_makita_cloud_key() {
    local -
    set +ax
    local key=${CODEX_API_KEY:-} brave_key=${BRAVE_API_KEY:-} brave_prompted=false prompted=false
    if (( $# )); then
        unset -f restart_makita_cloud_key
    fi
    if [[ ! $key =~ [^[:space:]] ]]; then
        key=${OPENAI_API_KEY:-}
    fi
    if [[ ! $brave_key =~ [^[:space:]] && -t 0 ]]; then
        brave_prompted=true
        IFS= read -rs -p 'Enter your Brave Search API key ' brave_key || brave_key=
        printf '\n'
    fi
    if [[ -t 0 && ! $key =~ [^[:space:]] ]]; then
        prompted=true
        IFS= read -rs -p 'Enter your OpenAI API key ' key || key=
        printf '\n'
    fi
    if [[ ! $key =~ [^[:space:]] ]]; then
        printf 'Cloud mode requires an OpenAI API key. Export CODEX_API_KEY or OPENAI_API_KEY, enter the key at the hidden prompt, or use --local.\n' >&2
        return 1
    fi
    if (( $# )); then
        if "$prompted"; then
            export "CODEX_API_KEY=$key" "OPENAI_API_KEY=$key" || return 1
        fi
        if "$brave_prompted"; then
            export "BRAVE_API_KEY=$brave_key" || return 1
        fi
        CODEX_API_KEY=$key BRAVE_API_KEY=$brave_key "$BASH" -- "$@"
    else
        CODEX_API_KEY=$key
        BRAVE_API_KEY=$brave_key
    fi
}

# Validate options before prompting for keys, including when sourced in Bash.
restart_makita_options() {
    local arg
    mode=
    debug=false
    for arg in "$@"; do
        case $arg in
            -debug) debug=true; continue ;;
            --local|--local-planning|--cloud|--public-planning)
                if [[ -z $mode ]]; then
                    mode=$arg
                    continue
                fi
                ;;
        esac
        printf 'Usage: ./restart_makita.sh [--local | --cloud] [-debug]\n' >&2
        return 2
    done
}

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
    # Keep option variables and shell settings out of the calling session.
    restart_makita_source() {
        local mode debug
        unset -f restart_makita_source
        if ! restart_makita_options "$@"; then
            unset -f restart_makita_options restart_makita_cloud_key
            return 2
        fi
        unset -f restart_makita_options
        if [[ $mode == --local || $mode == --local-planning ]]; then
            unset -f restart_makita_cloud_key
            "$BASH" -- "${BASH_SOURCE[0]}" "$@"
        else
            # Sourced cloud launches collect provider credentials in this shell before re-exec.
            if ! (export -n CODEX_API_KEY OPENAI_API_KEY BRAVE_API_KEY BRAVE_SEARCH_API_KEY
                  python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/a2a_server.py" --prepare-memory); then
                unset -f restart_makita_cloud_key
                return 1
            fi
            restart_makita_cloud_key "${BASH_SOURCE[0]}" "$@"
        fi
    }
    restart_makita_source "$@"
    return $?
fi

set -euo pipefail
restart_makita_options "$@"

public_planning=true
orchestrator_port=
# Keep API keys out of the environment used to restart local components.
export -n CODEX_API_KEY OPENAI_API_KEY BRAVE_API_KEY BRAVE_SEARCH_API_KEY
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python3 -B "$repo/a2a_server.py" --prepare-memory
if [[ $mode == --local || $mode == --local-planning ]]; then
    public_planning=false
else
    set +ax
    # Preserve the original port for older launch scripts.
    if [[ $mode == --public-planning ]]; then
        orchestrator_port=8767
    fi
    restart_makita_cloud_key
fi

units=(agentmakita-orchestrator.service agentmakita.service)
entrypoints=(orchestrator.py a2a_server.py)
service_settings=$(python3 -B "$repo/makita_config.py" --service-settings)
read -r default_orchestrator default_standalone default_opa lm_port startup_timeout probe_timeout \
    poll_interval lm_timeout shutdown_timeout <<< "$service_settings"
ports=("${MAKITA_PORT:-${orchestrator_port:-$default_orchestrator}}" "${MAKITA_STANDALONE_PORT:-$default_standalone}")
opa_port=${OPA_PORT:-$default_opa}
opa_unit=${OPA_UNIT:-agentmakita-opa.service}

if [[ -v LM_STUDIO_CLI ]]; then
    lms=$LM_STUDIO_CLI
elif command -v lms.exe >/dev/null; then
    lms=lms.exe
else
    lms=lms
fi

export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
commands=("$lms" systemctl systemd-run curl timeout python3 ss)
if "$debug"; then
    commands+=(journalctl)
fi
for command in "${commands[@]}"; do
    command -v "$command" >/dev/null || { printf 'Missing command: %s\n' "$command" >&2; exit 1; }
done
for port in "$opa_port" "${ports[@]}"; do
    if [[ ! $port =~ ^[1-9][0-9]{0,4}$ ]] || (( port > 65535 )); then
        printf 'Invalid TCP port: %s\n' "$port" >&2
        exit 1
    fi
done

# Trace service invocations only. Shell tracing would also print key assignments.
run_service() {
    if "$debug"; then
        local arg line=+
        for arg in "$@"; do
            if [[ $arg == --setenv=* ]]; then
                arg='--setenv=<hidden>'
            fi
            printf -v line '%s %q' "$line" "$arg"
        done
        printf '%s\n' "$line" >&2
    fi
    "$@"
}

# Test whether an HTTP endpoint responds successfully within its probe budget.
probe() {
    curl --noproxy '*' --silent --fail --max-time "${2:-$probe_timeout}" --output /dev/null "$1"
}

if [[ ${ports[0]} == "${ports[1]}" ]]; then
    printf 'The orchestrator and standalone listener require different ports.\n' >&2
    exit 1
fi

# Poll an endpoint until it is ready or the startup deadline expires.
wait_for() {
    local label=$1 url=$2 deadline=$((SECONDS + startup_timeout)) remaining
    while (( SECONDS < deadline )); do
        remaining=$((deadline - SECONDS))
        if probe "$url" "$((remaining < probe_timeout ? remaining : probe_timeout))"; then
            printf '%s is responding.\n' "$label"
            return 0
        fi
        remaining=$((deadline - SECONDS))
        (( remaining > 0 )) || break
        sleep "$((remaining < poll_interval ? remaining : poll_interval))"
    done
    printf '%s did not become ready at %s\n' "$label" "$url" >&2
    return 1
}

# Apply the unit action selected before confirmation.
start_or_restart_unit() {
    local unit=$1
    if [[ ${unit_action[$unit]:-start} == restart ]]; then
        printf '\n--- Restarting %s (running) ---\n' "$unit"
        run_service systemctl --user restart -- "$unit"
    else
        printf '\n--- Starting %s (not running) ---\n' "$unit"
        run_service systemctl --user start -- "$unit"
    fi
}

# Start or restart an agentMakita user unit, creating a transient unit if needed and the port is free of responders.
start_makita_unit() {
    local unit=$1 entrypoint=$2 port=$3 url=$4 state python
    local -a options=()
    state=$(systemctl --user show --property=LoadState --value -- "$unit") || [[ $state == not-found ]] || return 1
    case $state in
        loaded)
            start_or_restart_unit "$unit"
            ;;
        not-found)
            if probe "$url"; then
                printf 'A listener appeared on port %s during restart. Run the restart again.\n' "$port" >&2
                return 1
            fi
            python=$(command -v python3) || { printf 'Missing command: python3\n' >&2; return 1; }
            if [[ $entrypoint == orchestrator.py ]]; then
                options+=(--local)
            fi
            printf '\n--- Starting %s (creating transient user unit) ---\n' "$unit"
            run_service systemd-run --user --unit="$unit" --collect --working-directory="$repo" \
                --property=Restart=on-failure --property=RestartSec=3s --setenv="PATH=$PATH" \
                "$python" -B -u "$repo/$entrypoint" --port "$port" --opa-port "$opa_port" "${options[@]}"
            ;;
        *)
            printf 'agentMakita user service unavailable: %s (load state: %s)\n' "$unit" "$state" >&2
            return 1
            ;;
    esac
}

# Only replace the exact transient command created by the pre-identity script.
legacy_opa_pid() {
    local pid
    [[ $opa_unit == agentmakita-opa.service && -n $opa ]] || return 1
    [[ $(systemctl --user show --property=Transient --value -- "$opa_unit") == yes ]] || return 1
    pid=$(systemctl --user show --property=MainPID --value -- "$opa_unit") || return 1
    [[ $pid =~ ^[1-9][0-9]*$ && /proc/$pid/exe -ef $opa ]] || return 1
    cmp -s <(printf '%s\0' "$opa" "${opa_args[@]}") "/proc/$pid/cmdline" || return 1
    printf '%s\n' "$pid"
}

opa_url="http://127.0.0.1:$opa_port/health"
opa=$(command -v opa || true)
opa_args=(run --server --addr="127.0.0.1:$opa_port" --authorization=basic "$repo/policies")
opa_state=$(systemctl --user show --property=LoadState --value -- "$opa_unit") || [[ $opa_state == not-found ]] || exit 1
legacy_pid=
if [[ $opa_state != loaded ]]; then
    if [[ $opa_state != not-found || $opa_unit != agentmakita-opa.service ]] || probe "$opa_url"; then
        printf 'OPA is not managed by %s. Set OPA_UNIT to its user service, or stop the foreground OPA instance first.\n' "$opa_unit" >&2
        exit 1
    fi
    [[ -n $opa ]] || { printf 'Missing command: opa\n' >&2; exit 1; }
else
    legacy_pid=$(legacy_opa_pid) || legacy_pid=
fi
if [[ $opa_state == not-found || -n $legacy_pid ]]; then
    run_service "$opa" check --strict "$repo/policies"
fi

# Check all restart targets before making any changes.
managed_units=("$opa_unit" "${units[1]}")
if ! "$public_planning"; then
    managed_units+=("${units[0]}")
fi
declare -A unit_action=()
restart_targets=()
# A port may belong to a foreground run or the corresponding systemd unit.
# Stop a managed orchestrator through systemd when switching it to foreground.
declare -a existing_listener=() listener_unit=()
for i in "${!units[@]}"; do
    existing_listener[i]=$(python3 -B "$repo/restart_listener.py" "${ports[i]}" "$repo/${entrypoints[i]}") || exit 1
    [[ -n ${existing_listener[i]} ]] || continue
    unit=${units[i]}
    listener_unit[i]=false
    load_state=$(systemctl --user show --property=LoadState --value -- "$unit") || [[ $load_state == not-found ]] || exit 1
    if [[ $load_state == loaded ]]; then
        main_pid=$(systemctl --user show --property=MainPID --value -- "$unit")
        if [[ $main_pid == "${existing_listener[i]%%:*}" ]]; then
            listener_unit[i]=true
        fi
    fi
    if ! "${listener_unit[i]}"; then
        restart_targets+=("${entrypoints[i]} (PID ${existing_listener[i]%%:*}, port ${ports[i]})")
    elif "$public_planning" && (( i == 0 )); then
        restart_targets+=("$unit (port ${ports[i]}, restarting in the foreground)")
    fi
done
for unit in "${managed_units[@]}"; do
    if [[ $unit == "$opa_unit" && -n $legacy_pid ]]; then
        restart_targets+=("$unit (recreate legacy transient unit with worker verification data)")
        continue
    fi
    if [[ $unit == "$opa_unit" && $opa_state == not-found ]]; then
        continue
    fi
    active_state=$(systemctl --user show --property=ActiveState --value -- "$unit")
    case $active_state in
        active|reloading|refreshing|activating)
            unit_action[$unit]=restart
            restart_targets+=("$unit")
            ;;
    esac
done
lm_url=http://127.0.0.1:$lm_port/v1/models
lm_running=false
if probe "$lm_url"; then
    lm_running=true
    restart_targets+=("LM Studio API (port $lm_port)")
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

verification=$(python3 -B "$repo/worker_identity.py")

# Stop only the followers we started. On startup failure, include journal lines still pending delivery.
stop_log_streams() {
    local result=$? pid
    trap - EXIT
    for pid in "${log_pids[@]}"; do
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    done
    if (( result != 0 && result != 130 && result != 143 )); then
        printf '\n--- Service journal for the failed restart ---\n' >&2
        journalctl "${journal_args[@]}" >&2 || true
    fi
    exit "$result"
}
check_args=(--check-opa "$opa_port")
if "$debug"; then
    check_args+=(--show-catalog)
    log_pids=()
    journal_args=(--since "$(date '+%Y-%m-%d %H:%M:%S')" --no-pager --output=short-iso
                  --user-unit="$opa_unit" --user-unit="${units[0]}" --user-unit="${units[1]}")
    trap stop_log_streams EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    printf '\n--- Following LM Studio, OPA, and agentMakita service logs ---\n'
    journalctl --follow --no-tail "${journal_args[@]}" </dev/null &
    log_pids+=("$!")
    "$lms" log stream --source server </dev/null &
    log_pids+=("$!")
fi

# Verify worker trust before interrupting listeners or the model server.
if [[ -n $legacy_pid ]]; then
    if [[ $(legacy_opa_pid) != "$legacy_pid" ]]; then
        printf 'The OPA service changed since confirmation. Run the restart again.\n' >&2
        exit 1
    fi
    run_service systemctl --user stop -- "$opa_unit"
fi
if [[ $opa_state == loaded && -z $legacy_pid ]]; then
    start_or_restart_unit "$opa_unit"
else
    printf '\n--- Starting %s (creating transient user unit) ---\n' "$opa_unit"
    run_service systemd-run --user --unit="$opa_unit" --collect --working-directory="$repo" \
        "$opa" "${opa_args[@]}" "$verification"
fi
wait_for 'OPA health endpoint' "$opa_url"
if ! run_service python3 -B "$repo/worker_identity.py" "${check_args[@]}"; then
    printf 'Restart aborted. Check that %s loads the current policies from %s and the public file %s.\n' \
        "$opa_unit" "$repo/policies" "$verification" >&2
    exit 1
fi

for i in "${!units[@]}"; do
    [[ -n ${existing_listener[i]} ]] || continue
    port=${ports[i]}
    script=$repo/${entrypoints[i]}
    if "${listener_unit[i]}"; then
        # The ordinary unit restart below handles listeners staying under systemd.
        if ! "$public_planning" || (( i != 0 )); then
            continue
        fi
        unit=${units[i]}
        current=$(python3 -B "$repo/restart_listener.py" "$port" "$script")
        main_pid=$(systemctl --user show --property=MainPID --value -- "$unit")
        if [[ $current != "${existing_listener[i]}" || $main_pid != "${current%%:*}" ]]; then
            printf 'The listener on port %s changed since confirmation. Run the restart again.\n' "$port" >&2
            exit 1
        fi
        run_service systemctl --user stop -- "$unit"
    else
        run_service python3 -B "$repo/restart_listener.py" "$port" "$script" --stop "${existing_listener[i]}" --timeout "$shutdown_timeout"
    fi
done

if "$lm_running"; then
    printf '\n--- Restarting LM Studio API (running) ---\n'
else
    printf '\n--- Starting LM Studio API (not responding) ---\n'
fi
if "$lm_running"; then
    run_service timeout --kill-after=2s "${lm_timeout}s" "$lms" server stop
fi
run_service timeout --kill-after=2s "${lm_timeout}s" "$lms" server start --port "$lm_port"
wait_for 'LM Studio API' "$lm_url"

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
    printf '\n--- Starting the cloud orchestrator on port %s ---\n' "${ports[0]}"
    (
        export CODEX_API_KEY BRAVE_API_KEY BRAVE_SEARCH_API_KEY
        run_service exec python3 -B -u "$repo/orchestrator.py" --port "${ports[0]}" --opa-port "$opa_port"
    )
fi
exit "$failed"
