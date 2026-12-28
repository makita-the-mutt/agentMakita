# agentMakita

> **Disclaimer** — This is my personal exploratory work and is not associated with my employer.

Makita orchestrates multiple Codex agents in parallel, combines their results, and manages access by giving every brokered action a short-lived identity tied to its agent role and checking it with Open Policy Agent (OPA).

Makita always uses OPA to authorize public HTTPS lookups across the orchestrator, workers, standalone listener, and one-off command. It uses local inference through [LM Studio](https://lmstudio.ai/), and the orchestrator delegates over [A2A (Agent2Agent)](https://a2a-protocol.org/) by default.

## Table of contents

- [Workflow and architecture](#workflow-and-architecture)
  - [Request flows](#request-flows)
- [Getting started](#getting-started)
- [Full config.toml example](#full-configtoml-example)
  - [Model IDs and defaults](#model-ids-and-defaults)
- [Run the Makita orchestrator](#run-the-makita-orchestrator)
  - [Restart Makita](#restart-makita)
    - [Restart individual listeners](#restart-individual-listeners)
- [A2A client and standalone agent](#a2a-client-and-standalone-agent)
- [Run a one-off task](#run-a-one-off-task)
- [Permissions and sensitive data](#permissions-and-sensitive-data)
  - [OPA authorization](#opa-authorization)
  - [Migrate an existing setup](#migrate-an-existing-setup)
- [Git privacy checks](#git-privacy-checks)
  - [Codex during privacy review](#codex-during-privacy-review)

## Workflow and architecture

The agents and Codex CLI run on your computer, and A2A messages travel over loopback. Makita brokers public lookups for every entry point and checks OPA before each outbound request.

```mermaid
---
config:
  theme: base
  themeVariables:
    fontSize: "18px"
  flowchart:
    nodeSpacing: 18
    rankSpacing: 24
---
flowchart LR
    subgraph computer["Your computer"]
        terminal["Terminal"]
        sender["Text-to-A2A client<br/>send_a2a.py"]
        orchestrator["Orchestrator agent<br/>orchestrator.py · :8766"]
        workers["Worker agents<br/>a2a_server.py · up to 5 by default"]
        standalone["Standalone agent<br/>a2a_server.py · :8765"]
        launcher["One-off launcher<br/>run_agent.py"]
        codex["Local Codex CLI"]
        broker["Makita action broker<br/>One identity per action"]
        opa["Open Policy Agent · 127.0.0.1:8181<br/>Rego allow or deny decision"]

        subgraph lmstudio["LM Studio"]
            inference["localhost:1234/v1<br/>Configured local model"]
        end

        terminal <-->|"1. Prompt<br/>8. Output"| sender
        sender <-->|"2. Agent Card and request<br/>8. Progress and reply"| orchestrator
        orchestrator <-->|"4. A2A subtasks<br/>6. A2A findings"| workers
        orchestrator <-->|"3. Plan<br/>7. Synthesize"| codex
        workers <-->|"5. Run tasks"| codex
        codex <-->|"Local inference"| inference

        sender <--> standalone
        standalone <--> codex
        terminal <--> launcher
        launcher <--> codex
        codex -->|"Structured lookup request"| broker
        broker <-->|"Evaluate each action"| opa
    end

    public_web["Public web"]
    broker -->|"Approved HTTPS GET"| public_web
```

### Request flows

| Step | From → To | What happens |
| --- | --- | --- |
| 1 | Terminal → Text client | You enter or pipe in a prompt. |
| 2 | Text client ↔ Orchestrator | The client checks the Agent Card and sends the A2A request. |
| 3 | Orchestrator ↔ Codex | Codex plans two or more independent worker tasks by default, up to `max_workers`. If the limit is one, it plans one task. If you ask to skip delegation, it answers directly and skips to step 8. |
| 4 | Orchestrator → Workers | The orchestrator starts workers on demand and sends each an A2A subtask. |
| 5 | Workers ↔ Codex | Each worker runs its subtask with its configured model. |
| 6 | Workers → Orchestrator | Workers return findings over A2A. The orchestrator stops each worker as it finishes. |
| 7 | Orchestrator ↔ Codex | Codex combines the worker findings into a final answer. |
| 8 | Orchestrator → Text client → Terminal | The client shows progress as work happens, including the workers called, subtasks sent, and findings returned. It prints the final answer when the run finishes. |

| Other path | From → To | What happens |
| --- | --- | --- |
| Standalone A2A | Text client ↔ Standalone agent ↔ Codex | A standalone listener runs the request directly. |
| One-off | Terminal ↔ One-off launcher ↔ Codex | The launcher runs a single task and exits. |
| Local inference | Codex ↔ [LM Studio](https://lmstudio.ai/) | Codex calls the configured local model. |

## Getting started

1. Install Python 3.11 or newer, the Codex CLI, and [OPA 1.x](https://www.openpolicyagent.org/docs#running-opa) on your `PATH`. In [LM Studio](https://lmstudio.ai/docs/integrations/codex), load a model that supports structured JSON through the Responses API, start the local server on port `1234`, and copy the exact model ID from `curl -fsS http://127.0.0.1:1234/v1/models`.
2. Start OPA in its own terminal from the repository root. The bundled API policy permits health checks and evaluation of Makita's decision rule.

   ```bash
   opa check --strict policies
   opa run --server --addr=127.0.0.1:8181 --authorization=basic policies
   ```

3. Start the orchestrator using one of the commands below. Replace `<LM Studio model ID>` with the ID from step 1. If Makita is already running, [stop the existing listener](#restart-individual-listeners) before switching launch methods.

   **In a terminal** — Keep this terminal open while Makita runs. Press `Ctrl+C` there to stop it.

   ```bash
   MAKITA_LOCAL_MODEL='<LM Studio model ID>' python3 -B orchestrator.py --config config.example.toml
   ```

   **As a Linux systemd user service** — Run these commands to start Makita in the background and check its status.

   ```bash
   systemd-run --user --unit=agentmakita-orchestrator --property=Restart=on-failure --property=RestartSec=3s \
     --setenv="PATH=$PATH" --setenv='MAKITA_LOCAL_MODEL=<LM Studio model ID>' \
     "$(command -v python3)" -B "$PWD/orchestrator.py" --config "$PWD/config.example.toml"
   systemctl --user status agentmakita-orchestrator.service
   ```

   Both commands use the same example settings and model ID for the orchestrator and its local workers. Keep the LM Studio server running.

4. Send a prompt from the repository directory to the example configuration’s port, `8766`. If Makita is running in the foreground, use a second terminal.

   ```bash
   python3 -B send_a2a.py --config config.example.toml \
     'Fetch the public NWS point metadata at https://api.weather.gov/points/47.6062,-122.3321 and cite the source.'
   ```

The systemd service survives closing the terminal. To stop it, run `systemctl --user stop agentmakita-orchestrator.service`. See [Run the Makita orchestrator](#run-the-makita-orchestrator) for using saved settings and [Restart Makita](#restart-makita) for applying changes.

## Full `config.toml` example

Makita reads `~/.config/agentmakita/config.toml` by default. Copy [config.example.toml](config.example.toml) to get started, or pass `--config PATH` to use another file.

| Table | Settings |
| --- | --- |
| `[a2a]` | `opa_port` sets the loopback OPA port for all Makita entry points. The default is `8181`. |
| `[orchestrator]` | `port` defaults to `8766`, `max_workers` defaults to `5`, and `model` selects the planner and synthesizer model. |
| `[workers.defaults]` | `model` selects the default worker model. |
| `[workers.slots."2"]` | `model` overrides the model for the second worker slot. Use any positive slot number within `max_workers`. |
| `[standalone.default]` | `port` defaults to `8765`. Set `model` to choose the standalone model. Use `--agent NAME` to select another `[standalone.NAME]` table. |
| `[one_off]` | `model` selects the model for `run_agent.py`. |

### Model IDs and defaults

Use the exact model ID reported by LM Studio. An explicit `--model` takes precedence over the entry point's configured model. The orchestrator also accepts `--worker-model MODEL` for the default worker model and `--worker SLOT:MODEL` for individual slots. An unset model falls back to `MAKITA_LOCAL_MODEL` and then `openai/gpt-oss-20b`.

## Run the Makita orchestrator

The orchestrator starts up to five worker processes per request by default. Set `max_workers` in TOML or pass `--max-workers 2` to change the limit. If the port is occupied, set `[orchestrator].port` in TOML or pass the same `--port` to the orchestrator and text client.

For a foreground run with your saved settings, use `python3 -B orchestrator.py`. On Linux with a systemd user manager, start it in the background with the following command.

```bash
cd ~/dev/agentMakita
systemd-run --user --unit=agentmakita-orchestrator --property=Restart=on-failure --property=RestartSec=3s \
  /usr/bin/python3 -B "$PWD/orchestrator.py"
```

The service survives terminal closure and restarts on failure while the user manager is running. Start it again after reboot. Keep [LM Studio](https://lmstudio.ai/) running for local agents.

### Restart Makita

On Linux with a systemd user manager, run [the restart script](restart_makita.sh) from the repository root.

```bash
./restart_makita.sh
```

The script starts the LM Studio API on port `1234` using `lms.exe` or `lms`, restarting it if the API is already responding. It starts stopped OPA and Makita services, restarts running ones, and prints which action it takes for each component. It checks the local endpoints as they come up. The next request starts fresh orchestrator workers automatically.

When a Makita user unit is missing, the script creates it as a transient unit and launches the corresponding listener with its saved configuration and the listener and OPA ports selected by the script. If a listener is already answering on that port outside its user unit, stop it in its original terminal before retrying.

Watch the terminal for command stdout and stderr. At the end, the script prints the captured LM Studio server log and the OPA and Makita entries from the user journal. If that journal returns no entries, it checks the shared journal for the same user services and reports when neither query yields entries.

The script checks OPA on port `8181`, the orchestrator on `8766`, and the standalone listener on `8765`. Set `OPA_PORT`, `MAKITA_PORT`, or `MAKITA_STANDALONE_PORT` to match a custom setup. By default, the script manages OPA as `agentmakita-opa.service` and starts it with the repository policies if the unit is absent. Set `OPA_UNIT` if you already run OPA under a different systemd user unit. If OPA is running in a terminal, stop that instance before running the script. Set `LM_STUDIO_CLI` to select a specific CLI executable, or run `./restart_makita.sh --help` for the list of overrides.

#### Restart individual listeners

Restart the listener after changing Makita’s code or settings. If you started Makita in a terminal, press `Ctrl+C` in the terminal running `orchestrator.py` and run its launch command again. For example, from the repository directory with saved settings, run `python3 -B orchestrator.py`. If you are upgrading from an earlier version, apply the [migration steps](#migrate-an-existing-setup) before relaunching.

If you started Makita with the systemd command above, restart the user service and check its status.

```bash
systemctl --user restart agentmakita-orchestrator.service
systemctl --user status agentmakita-orchestrator.service
```

If the service is missing, run the `systemd-run` command above again. To stop the service, run `systemctl --user stop agentmakita-orchestrator.service`.

If you run a standalone listener, press `Ctrl+C` in its terminal and relaunch it with `python3 -B a2a_server.py` and any current settings. The next request starts fresh orchestrator workers automatically.

## A2A client and standalone agent

`send_a2a.py` accepts quoted text or stdin. It connects to the configured orchestrator port, which defaults to `8766`. Progress goes to stderr and the answer goes to stdout. Use `--no-progress` for the answer alone or `--json` for a non-streaming response envelope.

A2A listeners bind to `127.0.0.1` and accept connections from local processes without credentials. For a custom [A2A 1.0 JSON-RPC](https://a2a-protocol.org/v1.0.0/specification/#9-json-rpc-protocol-binding) client, read the Agent Card at `http://127.0.0.1:8766/.well-known/agent-card.json`. Use `SendMessage` for a direct response or `SendStreamingMessage` for orchestrator progress and a final answer. The orchestrator handles one user request at a time.

To run the standalone agent, start `python3 -B a2a_server.py` and send a prompt with `python3 -B send_a2a.py --port 8765 "Summarize this task."` It uses `SendMessage`.

## Run a one-off task

Run directly from the repository with LM Studio and OPA on their local ports. The one-off command exits after answering and uses the `standalone` policy role.

```bash
python3 -B run_agent.py 'Fetch https://api.weather.gov/points/47.6062,-122.3321 and cite the source.'
```

The answer goes to stdout and lookup diagnostics go to stderr.

## Permissions and sensitive data

Keep credentials, private logs, personal data, and confidential material out of lookup URLs. Progress can show task text and findings in your terminal. Makita runs Codex with shell access, built-in web search, MCP, and other direct tools disabled. Local file inspection, system diagnostics, workspace edits, and cloud inference are unavailable in Makita.

### OPA authorization

Edit [policies/makita.rego](policies/makita.rego) to control which public hosts, paths, and agent roles may use the broker. The supplied policy defaults to deny and allows workers and standalone invocations to fetch National Weather Service point metadata and grid forecasts. For a text-only deployment, use a policy that always denies. Run `opa check --strict policies` and restart OPA after editing the rules. Keep the decision at `data.makita.allow` and retain [the API access policy](policies/server.rego).

The planner assigns public lookups to workers. A worker, synthesizer, standalone listener, or one-off invocation can propose up to two distinct URLs. Makita submits each action to `POST /v1/data/makita/allow` on the loopback OPA listener. Only an explicit Boolean `true` permits the GET. A denial, malformed response, timeout, or unavailable OPA blocks the fetch. Text-only answers can still run because they make no brokered requests. Use `--opa-port PORT` or `[a2a].opa_port` if OPA uses a different loopback port.

OPA receives `run_id`, `invocation_id`, `action_id`, `role` (`worker`, `synthesizer`, or `standalone`), `tool` (`fetch_public_url`), `method` (`GET`), `resource` (`scheme`, `host`, `path`), and `expires_at_ns`. Makita shares a run ID across stages of a request, generates a fresh action ID for each attempted lookup, and reports the ID and outcome in diagnostics. The listener and OPA endpoint assume trusted local operators.

The broker supports public HTTPS GET on port 443 with plain paths and returns up to 64 KiB of text or JSON. It verifies TLS and rejects nonpublic addresses, redirects, URL credentials, query strings, and fragments. The decision and fetch share a 12-second deadline.

### Migrate an existing setup

- Move permitted destinations into Rego. Remove `access_mode`, `web_search`, and `shell_network_domains` from `[a2a]`. Older files can still load with those keys, and Makita ignores them.
- Remove retired launch flags from terminal commands and existing service definitions, including `--access-mode`, `--web-search`, `--allow-network-domain`, `--mode`, `--worker-mode`, and `--text-only`. Change per-worker overrides to `--worker SLOT:MODEL`. Start OPA before [restarting Makita](#restart-makita).
- Remove saved `mode` keys and replace any cloud model IDs with LM Studio IDs. A listener refuses to start if a selected profile still requests cloud inference.
- Pass the task directly to `run_agent.py`. Move the saved one-off local model to `[one_off].model` and remove the old cloud table. Existing `[one_off.local].model` settings still work.

## Git privacy checks

Install the privacy hooks once per clone, using a GitHub-provided noreply address and a public handle for the repository's Git identity.

```bash
git config --local user.name '<public GitHub handle>'
git config --local user.email '<GitHub noreply address>'
python3 -B git_privacy.py install
```

The installer copies the guard into Git's local hooks directory. It refuses to overwrite a different hook or install alongside a custom hook path. When updating the guard, review any existing hooks before replacing them with the new version. Keep these hooks enabled in every clone that can push.

The commit hook scans the index, including previously tracked and force-staged files. The commit message hook checks the message, and the push hook scans every commit reachable from each outgoing branch, including older snapshots and author and committer metadata. These checks run offline and report rule names without showing matched values. The allowed paths are listed in [git_privacy.py](git_privacy.py). Review a new path before adding it to the list.

Before staging, review the files locally for personal or confidential material and scan them with `python3 -B git_privacy.py files README.md`, substituting the exact paths you intend to stage. Git writes content into its local object database as soon as you stage it. Stage files by explicit path, then review the exact staged diff, commit message, and destination before pushing. In a trusted terminal using local inference, run `git diff --cached --no-ext-diff --no-textconv`, `python3 -B git_privacy.py index`, and `python3 -B git_privacy.py history`. Automated patterns can miss confidential prose, identifiers, and encoded or unfamiliar secrets. Keep all such material outside the checkout. Git hooks run on this clone and can be bypassed by other clients. Use GitHub's repository push protection if it is available for the repository. [GitHub push protection](https://docs.github.com/en/code-security/concepts/secret-security/push-protection)

### Codex during privacy review

Keep this configuration in the ignored `.codex/config.toml` for a trusted checkout. Launch Codex from this checkout using the local [LM Studio](https://lmstudio.ai/) model. Do GitHub pushes separately from your own terminal.

```toml
sandbox_mode = "workspace-write"
approval_policy = "never"
web_search = "disabled"

[sandbox_workspace_write]
network_access = false

[shell_environment_policy]
inherit = "core"
ignore_default_excludes = false
exclude = ["*PASSWORD*", "*PASSWD*", "*CREDENTIAL*", "SSH_AUTH_SOCK"]
```

These defaults restrict Codex shell commands and inherited shell variables. The model endpoint has its own connection, so use local inference for privacy review. Codex applies the project file in trusted checkouts and CLI overrides take precedence. [Codex configuration](https://developers.openai.com/codex/config-basic)
