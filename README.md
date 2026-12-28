# agentMakita

> **Disclaimer** — This is my personal exploratory work and is not associated with my employer.

Makita assigns work to multiple Codex agents in parallel and combines their results into one answer, with an OPA mode that gives each brokered action a short-lived identity tied to the agent’s role and checks its access before it runs.

Makita runs [Codex](https://en.wikipedia.org/wiki/OpenAI_Codex) as an always-on agent or a one-off terminal command. The orchestrator delegates to multiple workers over [A2A (Agent2Agent)](https://en.wikipedia.org/wiki/Agent2Agent) by default. The starter configuration uses [LM Studio](https://lmstudio.ai/) and standard A2A access, which uses Codex's existing shell and web search controls. You can also opt into [Open Policy Agent (OPA)](https://en.wikipedia.org/wiki/Cloud_Native_Computing_Foundation#Projects) for all-local A2A workflows. In OPA mode, Makita gives each brokered HTTPS action a short-lived identity and gets a policy decision before making the request. Standard mode supports both local and [OpenAI](https://en.wikipedia.org/wiki/OpenAI) cloud inference.

## Table of contents

- [Workflow and architecture](#workflow-and-architecture)
  - [Request flows](#request-flows)
- [Getting started](#getting-started)
- [Full config.toml example](#full-configtoml-example)
  - [Model IDs and defaults](#model-ids-and-defaults)
- [Run the Makita orchestrator](#run-the-makita-orchestrator)
  - [Restart Makita](#restart-makita)
- [A2A client and standalone agent](#a2a-client-and-standalone-agent)
- [Run a one-off task](#run-a-one-off-task)
- [Permissions and sensitive data](#permissions-and-sensitive-data)
  - [A2A web search](#a2a-web-search)
  - [Local A2A network access](#local-a2a-network-access)
  - [Lock down A2A network access](#lock-down-a2a-network-access)
  - [OPA authorization for A2A](#opa-authorization-for-a2a)
  - [Confirm cloud use for each request](#confirm-cloud-use-for-each-request)
- [Codex setup for one-off tasks](#codex-setup-for-one-off-tasks)
  - [LM Studio](#lm-studio)
  - [OpenAI cloud](#openai-cloud)
- [Git privacy checks](#git-privacy-checks)
  - [Codex during privacy review](#codex-during-privacy-review)

## Workflow and architecture

The agents and Codex CLI run on your computer, and A2A messages travel over loopback. The A2A listener selects one tool-access mode for the whole workflow, including its workers.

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
        standard["Standard A2A access<br/>Codex shell sandbox and search settings"]
        broker["OPA A2A access · local models only<br/>Makita action broker · one identity per action"]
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
        codex -->|"A2A · standard mode (default)"| standard
        codex -->|"A2A · structured lookup request (OPA opt-in)"| broker
        broker <-->|"Evaluate each action"| opa
    end

    subgraph cloud["OpenAI cloud"]
        openai["OpenAI model"]
    end

    public_web["Public web"]
    standard -->|"Configured shell lookups or built-in search"| public_web
    broker -->|"Approved HTTPS GET"| public_web
    codex <-->|"Cloud inference<br/>standard A2A or one-off"| openai
```

### Request flows

| Step | From → To | What happens |
| --- | --- | --- |
| 1 | Terminal → Text client | You enter or pipe in a prompt. |
| 2 | Text client ↔ Orchestrator | The client reads the Agent Card, asks for permission if any route uses OpenAI, then sends the A2A request. |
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
| Cloud inference | Codex ↔ OpenAI | Codex sends inference input to the configured cloud model. |

## Getting started

Run your first task locally in standard mode using the included `config.example.toml`. For per-action authorization, see [OPA authorization for A2A](#opa-authorization-for-a2a) after getting the standard setup running.

1. Make sure Python 3.11 or newer and the Codex CLI are on your `PATH`. In [LM Studio](https://lmstudio.ai/docs/integrations/codex), load a model that supports the Responses API, start the local server on port `1234`, and copy the exact model ID from `curl -fsS http://localhost:1234/v1/models`. Choose a model with tool-calling support if your tasks use tools.
2. From the repository directory, choose one way to start the orchestrator. If Makita is already running, [stop the existing listener](#restart-makita) before switching launch methods so the new instance can use port `8766`. In either command, replace `<LM Studio model ID>` with the exact ID you copied.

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

3. Send a prompt from the repository directory to the example configuration’s port, `8766`. If Makita is running in the foreground, use a second terminal.

   ```bash
   python3 -B send_a2a.py --config config.example.toml "Explain in one sentence what you can help with."
   ```

The systemd service survives closing the terminal. To stop it, run `systemctl --user stop agentmakita-orchestrator.service`. See [Run the Makita orchestrator](#run-the-makita-orchestrator) for using saved settings and [Restart Makita](#restart-makita) for applying changes.

Makita enables live web search by default when the selected provider supports Codex’s built-in search tool. Local shell requests use a separate hostname allowlist. See [Limit A2A web lookups](#limit-a2a-web-lookups) to restrict either form of access.

## Full `config.toml` example

Makita reads `~/.config/agentmakita/config.toml` by default. To save your settings, create a copy of the [starter template](config.example.toml) if the file is missing.

```bash
test -e ~/.config/agentmakita/config.toml ||
  install -D -m 600 config.example.toml ~/.config/agentmakita/config.toml
```

For a persistent all-local setup, set `model` to your exact model ID in both `[orchestrator]` and `[workers.defaults]` and keep `mode = "local"` in both. Run `python3 -B orchestrator.py` to load the saved file. Use `--config PATH` to select a different file in its place. Restart each affected listener after an edit. One-off runs and the text client read settings on each invocation. Keep live settings outside the checkout and leave credentials in the provider's authentication setup.

This example runs the orchestrator, worker slot 1, and the default standalone agent through [LM Studio](https://lmstudio.ai/). Worker slot 2 and the named standalone agent `research` use OpenAI. Replace each placeholder with a model ID available to that route. To switch an A2A agent between local and cloud, change both its `mode` and its `model`.

```toml
[a2a]
access_mode = "standard"
web_search = "live"  # Search across domains when supported by the provider.
# To restrict all lookups to listed hosts, set web_search = "disabled" above and uncomment this list.
# shell_network_domains = ["api.weather.gov"]

[orchestrator]
port = 8766
max_workers = 2
mode = "local"
model = "<LM Studio model ID for the orchestrator>"

[workers.defaults]
mode = "local"
model = "<LM Studio model ID for workers>"

# Slot 1 inherits workers.defaults. Slot 2 overrides both fields.
[workers.slots."2"]
mode = "cloud"
model = "<OpenAI model ID for worker 2>"

[standalone.default]
port = 8765
mode = "local"
model = "<LM Studio model ID for the default standalone agent>"

[standalone.research]
port = 8767
mode = "cloud"
model = "<OpenAI model ID for the research agent>"

# The table name selects the mode for one-off tasks.
[one_off.local]
model = "<LM Studio model ID for one-off tasks>"

[one_off.cloud]
model = "<OpenAI model ID for one-off tasks>"
```

| TOML table | What to set |
| --- | --- |
| `[a2a]` | `access_mode` defaults to `standard`, which uses `web_search` and `shell_network_domains`. Select `opa` for per-action authorization and optionally set `opa_port` (default `8181`). See [A2A web search](#a2a-web-search), [Local A2A network access](#local-a2a-network-access), and [OPA authorization for A2A](#opa-authorization-for-a2a). |
| `[orchestrator]` | `mode` and `model` for planning and synthesis. `port` defaults to 8766, and `max_workers` defaults to 5. |
| `[workers.defaults]` | Default `mode` and `model` for workers. The default mode is `local`, independent of the orchestrator. |
| `[workers.slots."2"]` | `mode` and `model` for the second delegated task. Replace `"2"` to configure a different slot. Slots above the current `max_workers` are inactive. |
| `[standalone.default]` | `mode`, `model`, and `port` for `a2a_server.py`, whose default port is 8765. Add tables such as `[standalone.research]` and start each with `a2a_server.py --agent research`. Give each listener a different port and use that port with the text client. |
| `[one_off.local]` and `[one_off.cloud]` | `model` for each mode of `run_agent.py`. The positional `local`, `cloud`, or `auto` argument still chooses the workflow. |

### Model IDs and defaults

Makita checks the command-line model flag first, then the applicable `model` in the selected TOML file, then the environment variable for the route’s mode (`MAKITA_LOCAL_MODEL` or `MAKITA_CLOUD_MODEL`). A TOML `model` takes precedence over the environment variable. With `--config config.example.toml` as shipped, the model fields are commented out and all A2A routes use `local` mode, so `MAKITA_LOCAL_MODEL` supplies the model for each route without a command-line model flag. The inline assignment in [Getting started](#getting-started) applies to that launch. Environment variables select model IDs and leave route modes unchanged. A running service sees only the environment inherited at launch.

A worker slot's settings take precedence over group defaults. With no slot model, it inherits the group model if their modes match. Launch flags such as `--mode`, `--model`, `--max-workers`, `--worker-mode`, `--worker-model`, and `--worker '2:cloud:MODEL_ID'` override their corresponding settings. If a flag changes a route's mode, the configured model for the previous mode is skipped.

- **Local** falls back to `openai/gpt-oss-20b` when no model is set in flags, TOML, or the environment. See [Getting started](#getting-started) to find the exact ID for your model.
- **Cloud** A2A listeners require a model ID from flags, TOML, or the environment. A one-off cloud run can also fall back to the model from the Codex `cloud` profile. Cloud A2A agents use the built-in OpenAI provider and Codex sign-in. Check sign-in with `codex login status`. [Codex CLI reference](https://developers.openai.com/codex/cli/reference)

## Run the Makita orchestrator

The orchestrator starts up to five worker processes per request by default. Set `max_workers` in TOML or pass `--max-workers 2` to change the limit. If the port is occupied, set `[orchestrator].port` in TOML or pass the same `--port` to the orchestrator and text client.

For a foreground run with your saved settings, use `python3 -B orchestrator.py`. On Linux with a systemd user manager, start it in the background with the following command.

```bash
cd ~/dev/agentMakita
systemd-run --user --unit=agentmakita-orchestrator --property=Restart=on-failure --property=RestartSec=3s \
  /usr/bin/python3 -B "$PWD/orchestrator.py"
```

The service survives terminal closure and restarts on failure while the user manager is running. Start it again after reboot. Keep [LM Studio](https://lmstudio.ai/) running for local agents.

To try the mixed configuration, save the example TOML with valid model IDs and start or restart the orchestrator. Then run `python3 -B send_a2a.py "Suggest titles for a gardening guide and a baking guide."` and confirm cloud use if prompted.

### Restart Makita

On Linux with a systemd user manager, run [the restart script](restart_makita.sh) from the repository root.

```bash
./restart_makita.sh
```

The script starts the LM Studio API on port `1234` using `lms.exe` or `lms`, restarting it if the API is already responding. It starts stopped OPA and Makita services, restarts running ones, and prints which action it takes for each component. It checks the local endpoints as they come up. The next request starts fresh orchestrator workers automatically.

When a Makita user unit is missing, the script creates it as a transient unit and launches the corresponding listener with its saved configuration and the port selected by the script. If a listener is already answering on that port outside its user unit, stop it in its original terminal before retrying.

Watch the terminal for command stdout and stderr. At the end, the script prints the captured LM Studio server log and the available OPA and Makita systemd journal entries from the restart.

The script checks OPA on port `8181`, the orchestrator on `8766`, and the standalone listener on `8765`. Set `OPA_PORT`, `MAKITA_PORT`, or `MAKITA_STANDALONE_PORT` to match a custom setup. By default, the script manages OPA as `agentmakita-opa.service` and starts it with the repository policies if the unit is absent. Set `OPA_UNIT` if you already run OPA under a different systemd user unit. If OPA is running in a terminal, stop that instance before running the script. Set `LM_STUDIO_CLI` to select a specific CLI executable, or run `./restart_makita.sh --help` for the list of overrides.

#### Restart individual listeners

Restart the listener after changing Makita’s code or settings. If you started Makita in a terminal, press `Ctrl+C` in the terminal running `orchestrator.py` and run the same launch command again. For example, from the repository directory with saved settings, run `python3 -B orchestrator.py`. If you started with the example config or other launch flags, use the same flags and environment variables.

If you started Makita with the systemd command above, restart the user service and check its status.

```bash
systemctl --user restart agentmakita-orchestrator.service
systemctl --user status agentmakita-orchestrator.service
```

If the service is missing, run the `systemd-run` command above again. To stop the service, run `systemctl --user stop agentmakita-orchestrator.service`.

If you run a standalone listener, press `Ctrl+C` in its terminal and rerun its `python3 -B a2a_server.py` command with the same flags. The next request starts fresh orchestrator workers automatically.

## A2A client and standalone agent

`send_a2a.py` accepts quoted text or stdin. It connects to the configured orchestrator port, which defaults to `8766`. Progress goes to stderr and the answer goes to stdout. Use `--no-progress` for the answer alone or `--json` for a non-streaming response envelope.

A2A listeners bind to `127.0.0.1` and accept connections from local processes without credentials. For a custom [A2A 1.0 JSON-RPC](https://a2a-protocol.org/v1.0.0/specification/#9-json-rpc-protocol-binding) client, read the Agent Card at `http://127.0.0.1:8766/.well-known/agent-card.json`. Use `SendMessage` for a direct response or `SendStreamingMessage` for orchestrator progress and a final answer. The orchestrator handles one user request at a time.

To run the standalone agent, start `python3 -B a2a_server.py` and send a prompt with `python3 -B send_a2a.py --port 8765 "Summarize this task."` It uses `SendMessage`. To try the named cloud agent in the TOML example, start the listener with `--agent research` and send the request to port `8767`.

## Run a one-off task

From the project directory, run a task after [setting up Codex for the selected mode](#codex-setup-for-one-off-tasks).

```bash
python3 -B run_agent.py local "Check CPU load, memory, and disk usage."
python3 -B run_agent.py cloud "Draft a checklist for documenting a Python CLI."
python3 -B run_agent.py auto "Draft a generic disk-usage troubleshooting checklist."
```

| Mode | Behavior |
| --- | --- |
| `local` | Uses [LM Studio](https://lmstudio.ai/) through the `lms_win` Codex provider. |
| `cloud` | Uses OpenAI through the Codex `cloud` profile. |
| `auto` | Runs locally first. In an interactive terminal, type `y` to send the original prompt in a separate cloud run or press Enter to finish. Non-interactive runs stop after the local run. |

## Permissions and sensitive data

[AGENTS.md](AGENTS.md) tells Makita to leave system settings alone and keep sensitive information local. A2A runs use the read-only sandbox. One-off runs are read-only by default. Add `--edit` to a one-off run to allow project file changes.

Keep credentials, private logs, personal data, and confidential material out of requests that use cloud inference, web search, or shell network access. For private files and machine diagnostics, use the [all-local configuration with both lookup paths disabled](#lock-down-a2a-network-access). Progress can show task text and findings in your terminal.

### A2A web search

This section and the shell network settings below apply to standard A2A mode. Use `access_mode = "standard"` in the existing `[a2a]` table or launch with `--access-mode standard` to select it explicitly.

Makita’s default `web_search = "live"` lets Codex search across domains when the selected model provider supports the built-in search tool. Omit the setting to use this default, or pass `--web-search live` to override saved settings for one launch. Search queries may leave your machine even when inference is local. An LM Studio connection that supports ordinary function calls may still be unable to run built-in search. [Codex web search modes](https://developers.openai.com/codex/config-basic#web-search-mode) · [LM Studio tool use](https://lmstudio.ai/docs/developer/openai-compat/tools)

To keep web search off, set this in your Makita `config.toml` and [restart the listener](#restart-makita).

```toml
[a2a]
web_search = "disabled"
```

You can also launch either listener with `--web-search disabled` to override its config. The orchestrator passes the same setting to its workers for every request. Choose `cached` to use indexed results, which can be stale and still send queries to a search service. Use `live` for fresh public information when the provider supports it.

### Local A2A network access

Local A2A uses the Codex shell tool with `curl` as its default method for public HTTPS lookups when it knows a suitable endpoint within the configured scope. You can ask for fresh information directly. Built-in web search can help find a source or serve as a fallback if the provider supports it and the search setting permits it.

The shell runs on the machine hosting the A2A listener, inside Codex’s read-only sandbox and network proxy. With Bash on the listener host, Codex can run commands through Bash. The A2A client only sends the task text.

Makita supplies these hosts when `[a2a].shell_network_domains` is omitted, including when you launch with the starter config.

| Default host | Service |
| --- | --- |
| `query1.finance.yahoo.com` | Yahoo Finance market data. The service may rate-limit requests. |
| `query2.finance.yahoo.com` | Alternate Yahoo Finance host. Yahoo may rate-limit either host. |
| `data.sec.gov` | Public SEC EDGAR filings and financial statements. [SEC EDGAR API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) |
| `api.weather.gov` | Public U.S. forecasts, observations, and alerts from the National Weather Service. [NWS API](https://www.weather.gov/documentation/services-web-api) |

Makita's shell lookup mode runs without API credentials and asks the model to make public HTTPS GET requests. Using Twelve Data (`api.twelvedata.com`), Alpha Vantage (`www.alphavantage.co`), or Google Maps, Routes, Geolocation, and Weather APIs requires a separate authenticated integration. [Twelve Data API](https://twelvedata.com/docs/introduction/libraries) · [Alpha Vantage API](https://www.alphavantage.co/documentation/) · [Google Maps authentication](https://developers.google.com/maps/get-started/)

GPS requires a local receiver and client integration. The A2A client does not collect device location. Keep device identifiers and precise personal locations out of outbound requests. For a U.S. weather lookup, give Makita a town or ZIP code.

To test internet access through the running Makita listener without supplying a location, ask it to make a public request and report the HTTP status.

```bash
python3 -B send_a2a.py 'Skip delegation. Use the shell to run curl -fsS --max-time 10 -o /dev/null -w "%{http_code}" https://api.weather.gov/ and report the observed HTTP status.'
```

For weather, include a public place in the prompt, such as `Get the National Weather Service forecast for Central Park, New York, NY`. The weather lookup and device location are separate capabilities.

#### Lookup and subprocess errors

A2A replies include a Diagnostics section when Makita observes a recognized failure. It can show a Codex exit status or timeout, a shell lookup’s HTTP status, a proxy rejection, or a provider connection error. Worker diagnostics appear with the final answer, including in `--no-progress` mode. Makita captures subprocess output locally for this extraction and displays only safe summaries. For service-specific errors inside an HTTP success response, Makita asks the model to report the public error code when available.

#### Allow all public domains

For direct HTTPS lookups across public domains, set this in the existing `[a2a]` section of `~/.config/agentmakita/config.toml` or the file selected by `--config`, then [restart Makita](#restart-makita).

```toml
[a2a]
shell_network_domains = ["*"]
```

For one launch, use `python3 -B orchestrator.py --allow-network-domain '*'`. Quote the star so your shell passes it literally. The wildcard must be the only entry. The orchestrator passes it to local workers in all-local workflows. The read-only sandbox and the proxy's private-network restrictions still apply. Built-in web search is set separately by `web_search`.

To verify the wildcard with the updated listener, ask Makita to run this public request to a host outside its default list and report the observed HTTP status.

```bash
python3 -B send_a2a.py 'Skip delegation. Use the shell to run curl -fsS --max-time 10 -o /dev/null -w "%{http_code}" https://example.com/ and report the observed HTTP status.'
```

#### Add or remove hosts

Set `shell_network_domains` in the existing `[a2a]` section of Makita’s `config.toml`. The list replaces all defaults, so include every default host you want to keep and add any new ones. The following example keeps only Yahoo Finance and the National Weather Service.

```toml
[a2a]
shell_network_domains = ["query1.finance.yahoo.com", "api.weather.gov"]
```

Use exact hostnames and list each required subdomain explicitly. IP addresses, ports, URLs, paths, and patterns such as `*.example.com` are invalid. Remove the setting to restore the defaults. Set `shell_network_domains = []` to disable all shell network access. An explicit list in an existing config still takes precedence after an upgrade. [Restart Makita](#restart-makita) after editing the file.

For a single launch, pass `--allow-network-domain` once for each desired host. These flags override both the config list and the defaults. Both `orchestrator.py` and `a2a_server.py` accept them.

```bash
python3 -B orchestrator.py --allow-network-domain query1.finance.yahoo.com --allow-network-domain api.weather.gov
```

With an exact-host list, every direct shell request must target a listed hostname. Built-in web search follows `web_search` and can search across domains regardless of the shell list.

This mode requires a Codex CLI with permission profile and network proxy support. The setting applies to local standalone listeners and to the orchestrator and its workers in all-local A2A workflows. Cloud-enabled workflows keep shell tools disabled. Makita applies the following Codex settings at launch. The Makita config and launch flags above control when the profile is used. [Codex permissions](https://learn.chatgpt.com/docs/permissions)

| Codex settings | Effective policy |
| --- | --- |
| `default_permissions = "public-fetch"` | Selects Makita’s read-only profile in a temporary workspace. The profile uses read access for `:minimal` and the temporary workspace root. |
| `features.network_proxy = true` and the profile’s `network.enabled = true` | Turns on the managed proxy with the host list or global allow rule in the profile’s `network.domains` setting. |
| Profile `network.allow_local_binding = false` | Keeps the proxy's local and private-network restrictions in effect. |
| Profile `network.allow_upstream_proxy = false` | Disables upstream proxy use. |
| `shell_environment_policy.inherit = "none"` and `allow_login_shell = false` | Runs commands without an inherited shell environment or login shell, with `PATH` set to `/usr/bin:/bin`. |
| `approval_policy = "never"` | Disables approval prompts for sandbox escalation. |

#### Limit A2A web lookups

Edit the existing `[a2a]` section in `~/.config/agentmakita/config.toml` or the file specified by `--config`. Set `web_search = "disabled"` to turn off search across domains, then set `shell_network_domains` to the exact hosts you want. For example, these settings allow direct lookups at the National Weather Service only.

```toml
[a2a]
web_search = "disabled"
shell_network_domains = ["api.weather.gov"]
```

Use `shell_network_domains = []` to turn off direct shell lookups as well. To keep built-in live search and turn off direct shell lookups, use `web_search = "live"` with that empty list.

Remove any `--web-search` and `--allow-network-domain` flags from the launch command to use the saved settings, then [restart Makita](#restart-makita). To also keep inference on your machine, follow the local-mode settings below.

### Lock down A2A network access

To disable both lookup paths and keep inference local, set the following keys in your Makita `config.toml`. Keep your existing local model IDs, ports, and worker limits in the corresponding tables.

```toml
[a2a]
web_search = "disabled"
shell_network_domains = []

[orchestrator]
mode = "local"

[workers.defaults]
mode = "local"

[standalone.default]
mode = "local"
```

Remove any cloud overrides under `[workers.slots]` or set those slots to local with a local model ID. If you run a named standalone listener, set its `[standalone.NAME]` table to local as well. Remove cloud overrides from the launch command, including `--mode cloud`, `--worker-mode cloud`, and per-slot cloud flags.

For either listener, remove every `--allow-network-domain` flag from its launch command so the empty saved list takes effect. Remove any `--web-search live` or `--web-search cached` override. You can use `--web-search disabled` to explicitly disable provider search at launch. If you use `--config PATH`, edit that file.

[Restart each affected listener](#restart-makita) to apply the changes. For a terminal launch, press `Ctrl+C` and rerun the launch command with the updated flags. For the systemd user service, run `systemctl --user restart agentmakita-orchestrator.service` after saving the settings. If you originally passed override flags to the transient unit, stop it and recreate it with the updated launch command.

### OPA authorization for A2A

OPA mode uses the same Codex CLI with an LM Studio model that can return structured JSON through the Responses API. Codex runs with its shell, built-in web search, and MCP servers disabled. The planner assigns public lookups to workers. For worker, synthesis, and standalone invocations, Codex can propose up to two public HTTPS URLs. Makita checks OPA for each request and performs the GET if allowed. One-off tasks continue to use their own Codex settings.

#### Start OPA and Makita

1. Make sure OPA 1.x is available on your `PATH`. From the repository directory, check the included policies, then start OPA in its own terminal. The API policy permits health checks and decision requests and denies policy management over HTTP. Keep the listener bound to loopback. [OPA installation](https://www.openpolicyagent.org/docs#running-opa)

   ```bash
   opa check --strict policies
   opa run --server --addr=127.0.0.1:8181 --authorization=basic policies
   ```

2. Keep LM Studio running. Stop the existing Makita listener if it owns the intended port. Launch the orchestrator from another terminal with your model ID. The starter config uses local inference for the orchestrator and all workers.

   ```bash
   MAKITA_LOCAL_MODEL='<LM Studio model ID>' python3 -B orchestrator.py \
     --config config.example.toml --access-mode opa
   ```

   For a saved setup, set the following in the **existing** `[a2a]` section of `~/.config/agentmakita/config.toml` or your selected config file. Set the orchestrator and every configured worker to local as in [Getting started](#getting-started). If port 8181 is in use, change the OPA bind address and `opa_port` to the same free port. For a one-launch override use `--opa-port PORT`.

   ```toml
   [a2a]
   access_mode = "opa"
   opa_port = 8181
   ```

   [Restart Makita](#restart-makita) to apply saved changes. If your user service specifies `--config`, edit that file. A launch flag such as `--access-mode standard` takes precedence over the file. Remove `--allow-network-domain`, `--web-search live`, and `--web-search cached` flags when switching to OPA. Saved `shell_network_domains` and `web_search` settings apply in standard mode. For a standalone agent, launch `python3 -B a2a_server.py --access-mode opa` with a local agent configuration and send requests with `send_a2a.py --port 8765`.

3. Try an endpoint included in the example policy. Each attempted lookup returns an action ID and the actual outcome in the A2A diagnostics.

   ```bash
   python3 -B send_a2a.py --port 8766 \
     'Look up the public NWS point metadata at https://api.weather.gov/points/47.6062,-122.3321 and cite the source.'
   ```

#### Change or integrate the policy

The [example Rego policy](policies/makita.rego) allows workers and standalone agents to read National Weather Service point metadata and grid forecasts. All other actions are denied by default. Edit the rules to allow the hosts, paths, and roles your workflow needs, then run `opa check --strict policies` and restart OPA to load the changes. Keep the rule at `data.makita.allow` and keep [the API access policy](policies/server.rego) when loading your own rules. OPA's decision endpoint is `POST /v1/data/makita/allow` on the local OPA listener. [OPA Data API](https://www.openpolicyagent.org/docs/rest-api)

The broker supplies `run_id`, `invocation_id`, `action_id`, `role` (`worker`, `synthesizer`, or `standalone`), `tool` (`fetch_public_url`), `method` (`GET`), `resource` (`scheme`, `host`, `path`), and `expires_at_ns`. It generates these identities in Makita and shares the run ID across the stages of a request. A decision applies to just one request and cannot be reused. The broker enforces a 12-second deadline for the decision and request together. Missing, malformed, or unavailable decisions block the request. These are Makita-generated action identities for a trusted local host. The A2A entry point and OPA listener assume trusted local operators, and enterprise caller authentication or external credential issuance would need its own integration.

The broker accepts public hostnames and plain paths over HTTPS on port 443. It validates TLS and rejects nonpublic addresses, redirects, URL credentials, query strings, and fragments. Add only public routes with no personal or sensitive values in their paths. A successful response can contain up to 64 KiB of text or JSON.

To switch back, set `access_mode = "standard"` and restart the listener, or launch with `--access-mode standard`. Standard mode then uses the saved `web_search` and `shell_network_domains` settings. Stop OPA when no listener uses it.

### Confirm cloud use for each request

The text client reads the running listener's Agent Card before sending the task. If any available route uses OpenAI, it lists the routes and asks for confirmation. Type `y` to proceed or press Enter to cancel. This applies even if the orchestrator could answer locally. With non-interactive input, the client requires explicit approval via `--allow-cloud`. Other A2A clients must obtain approval and send `params.metadata` with `{"makita.allowCloud": true}`. The listener checks this before inference.

A cloud orchestrator can receive the original request and worker results. A cloud worker receives the subtask and any context the orchestrator includes. Keep credentials, private logs, confidential text, and personal data out of these requests.

Cloud-enabled A2A routes disable shell tools and configured integrations across the workflow. Built-in web search follows the A2A setting above. Use a current Codex CLI and a Codex home without a global `AGENTS.md` or `AGENTS.override.md` containing instructions. Makita checks for these files because Codex can load them separately from its user config.

## Codex setup for one-off tasks

### LM Studio

Start [LM Studio](https://lmstudio.ai/) and find your model ID as described in [Getting started](#getting-started). For local one-off runs, Makita expects a provider named `lms_win`. Add this entry to `~/.codex/config.toml` if it’s missing.

```toml
[model_providers.lms_win]
name = "LM Studio"
base_url = "http://localhost:1234/v1"
wire_api = "responses"
```

Set `model` in `[one_off.local]` in Makita’s `config.toml`. If [LM Studio](https://lmstudio.ai/) listens at a different address for one-off runs, update `base_url`. Makita configures the provider automatically for A2A listeners.

### OpenAI cloud

Run `codex login status` to check your sign-in. If needed, run `codex login` and sign in with ChatGPT. The launcher expects a profile named `cloud` in `~/.codex/cloud.config.toml`. For a new profile, use the following settings and replace the example model with one available to your account.

```toml
model_provider = "openai"
model = "gpt-6.2-sol"
```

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
