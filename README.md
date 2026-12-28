# agentMakita

Makita runs Codex on your computer. Send it a text prompt and the orchestrator can answer directly or delegate tasks to worker agents using A2A (Agent2Agent). It also handles one-off terminal tasks. Each agent can use a Codex-compatible local model through LM Studio or an OpenAI cloud model.

## Table of contents

- [Getting started](#getting-started)
- [Architecture and data flow](#architecture-and-data-flow)
- [Choose local or cloud inference](#choose-local-or-cloud-inference)
  - [Full config.toml example](#full-configtoml-example)
  - [Model IDs and defaults](#model-ids-and-defaults)
  - [Try the mixed configuration](#try-the-mixed-configuration)
  - [Confirm cloud use for each request](#confirm-cloud-use-for-each-request)
- [Run the Makita orchestrator](#run-the-makita-orchestrator)
  - [Connect an A2A client](#connect-an-a2a-client)
- [Run a one-off task](#run-a-one-off-task)
- [Choose a mode](#choose-a-mode)
- [Permissions and sensitive data](#permissions-and-sensitive-data)
- [Codex setup for one-off tasks](#codex-setup-for-one-off-tasks)
  - [LM Studio](#lm-studio)
  - [OpenAI cloud](#openai-cloud)
- [Git privacy checks](#git-privacy-checks)
  - [Codex during privacy review](#codex-during-privacy-review)

## Getting started

Run your first task locally with the bundled example configuration.

1. Make sure Python 3.11 or newer and the Codex CLI are on your `PATH`. In LM Studio, load a Codex-compatible model, start the local server on port `1234`, and copy the model ID shown by `curl -fsS http://localhost:1234/v1/models`.
2. From the repository directory, start the orchestrator. Replace the placeholder with the model ID you copied.

   ```bash
   MAKITA_LOCAL_MODEL='<LM Studio model ID>' python3 -B orchestrator.py --config config.example.toml
   ```

3. Open a second terminal in the same directory and send a prompt.

   ```bash
   python3 -B send_a2a.py --config config.example.toml "Explain in one sentence what you can help with."
   ```

The text client sends your prompt over A2A and prints Makita's reply. Press `Ctrl+C` in the first terminal to stop the orchestrator. For persistent per-agent settings or background operation, see [the TOML example](#full-configtoml-example) and [the service instructions](#run-the-makita-orchestrator).

## Architecture and data flow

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
        codex["Local Codex CLI<br/>Sandboxed tools"]

        subgraph lmstudio["LM Studio"]
            inference["localhost:1234/v1<br/>Configured local model"]
        end

        terminal <-->|"1. Prompt<br/>8. Output"| sender
        sender <-->|"2. A2A request<br/>8. Progress and reply"| orchestrator
        orchestrator <-->|"4. A2A subtasks<br/>6. A2A findings"| workers
        orchestrator <-->|"3. Plan<br/>7. Synthesize"| codex
        workers <-->|"5. Run tasks"| codex
        codex <-->|"Local inference"| inference

        sender <--> standalone
        standalone <--> codex
        terminal <--> launcher
        launcher <--> codex
    end

    subgraph cloud["OpenAI cloud"]
        openai["OpenAI model"]
    end

    codex <-->|"Cloud inference<br/>for selected agents"| openai
```

The numbers trace a request through the orchestrator. If its plan calls for delegation, it starts workers in step 4, stops them as they finish in step 6, and combines their findings in step 7. A direct answer goes from step 3 to step 8. Progress streams during the run, including worker names, subtasks, and findings.

All A2A messages travel over loopback. Each Codex invocation sends inference input to LM Studio or OpenAI according to the agent's configured mode.

## Choose local or cloud inference

Makita reads persistent settings from `~/.config/agentmakita/config.toml` at startup. From the project directory, create the file from [config.example.toml](config.example.toml) if it does not already exist.

```bash
test -e ~/.config/agentmakita/config.toml ||
  install -D -m 600 config.example.toml ~/.config/agentmakita/config.toml
```

Edit the file in your preferred text editor. The starter file uses local mode for all A2A routes. Restart each affected listener after an edit. One-off runs and the text client read settings on each invocation. Use `--config PATH` to select another file. Keep live settings outside the checkout and leave credentials in the provider's authentication setup.

### Full `config.toml` example

This example runs the orchestrator, worker slot 1, and the default standalone agent through LM Studio. Worker slot 2 and the named standalone agent `research` use OpenAI. Replace each placeholder with a model ID available to that route. To switch an A2A agent between local and cloud, change both its `mode` and its `model`.

```toml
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
| `[orchestrator]` | `mode` and `model` for planning and synthesis. `port` defaults to 8766, and `max_workers` defaults to 5. |
| `[workers.defaults]` | Default `mode` and `model` for workers. The default mode is `local`, independent of the orchestrator. |
| `[workers.slots."2"]` | `mode` and `model` for the second delegated task. Replace `"2"` to configure a different slot. Slots above the current `max_workers` are inactive. |
| `[standalone.default]` | `mode`, `model`, and `port` for `a2a_server.py`, whose default port is 8765. Add tables such as `[standalone.research]` and start each with `a2a_server.py --agent research`. Give each listener a different port and use that port with the text client. |
| `[one_off.local]` and `[one_off.cloud]` | `model` for each mode of `run_agent.py`. The positional `local`, `cloud`, or `auto` argument still chooses the workflow. |

### Model IDs and defaults

Makita uses the model from the command line, then the applicable TOML `model`, then the environment variable for the selected mode. `MAKITA_LOCAL_MODEL` and `MAKITA_CLOUD_MODEL` still work as fallbacks. Omit or comment out a `model` in TOML to use the fallback. Environment variables select model IDs and leave route modes unchanged. A running service sees only the environment inherited at launch.

A worker slot's settings take precedence over group defaults. With no slot model, it inherits the group model if their modes match. Launch flags such as `--mode`, `--model`, `--max-workers`, `--worker-mode`, `--worker-model`, and `--worker '2:cloud:MODEL_ID'` override their corresponding settings. If a flag changes a route's mode, the configured model for the previous mode is skipped.

- **Local** falls back to `openai/gpt-oss-20b` as an example when no model is set in flags, TOML, or the environment. Start LM Studio's server and run `curl -fsS http://localhost:1234/v1/models` to find the exact ID. Choose a model that supports the Responses endpoint with Codex. For all-local tasks that use tools, choose a model with tool-calling support. [LM Studio's Codex guide](https://lmstudio.ai/docs/integrations/codex)
- **Cloud** A2A listeners require a model ID from flags, TOML, or the environment. A one-off cloud run can also fall back to the model from the Codex `cloud` profile. Cloud A2A agents use the built-in OpenAI provider and Codex sign-in. Check sign-in with `codex login status`. [Codex CLI reference](https://developers.openai.com/codex/cli/reference)

### Try the mixed configuration

Start `python3 -B orchestrator.py`. From a second terminal, send a request whose full text is safe to share with OpenAI.

```bash
python3 -B send_a2a.py "Delegate two tasks: suggest a title for a gardening guide and a title for a baking guide."
```

To try the cloud standalone agent from the example, start it with `python3 -B a2a_server.py --agent research` and send it a request with `python3 -B send_a2a.py --port 8767 "Suggest a title for a gardening guide."`

To have OpenAI plan and synthesize, set `mode = "cloud"` and an OpenAI model in `[orchestrator]`. To run every worker in the cloud, set those fields in `[workers.defaults]` and review any slot overrides.

### Confirm cloud use for each request

The text client reads the running listener's Agent Card before sending the task. If any available route uses OpenAI, it lists the routes and asks for confirmation. Type `y` to proceed or press Enter to cancel. This applies even if the orchestrator could answer locally. With non-interactive input, the client requires explicit approval via `--allow-cloud`. Other A2A clients must obtain approval and send `params.metadata` with `{"makita.allowCloud": true}`. The listener checks this before inference.

A cloud orchestrator can receive the original request and worker results. A cloud worker receives the subtask and any context the orchestrator includes. Keep credentials, private logs, confidential text, and personal data out of these requests.

Cloud-enabled A2A routes use text-only Codex runs with shell, web search, and configured integrations disabled across the workflow. Use a current Codex CLI and a Codex home without a global `AGENTS.md` or `AGENTS.override.md` containing instructions. Makita checks for these files because Codex can load them separately from its user config. Use an all-local listener for machine diagnostics or private files.

## Run the Makita orchestrator

Install Python 3.11 or newer and make sure `codex` is on your `PATH`. For local agents, load the selected models in LM Studio and start its server at `http://localhost:1234/v1`.

On Linux with a systemd user manager, start the orchestrator in the background. If it's already running, go straight to the sender command.

```bash
cd ~/dev/agentMakita
systemd-run --user --unit=agentmakita-orchestrator --property=Restart=on-failure --property=RestartSec=3s \
  /usr/bin/python3 -B "$PWD/orchestrator.py"
```

The text client uses the port in `[orchestrator]`, which defaults to `8766`. Send quoted text or pipe in a longer message.

```bash
python3 -B send_a2a.py "Explain in one sentence what you can help with."
python3 -B send_a2a.py "Use separate workers to check disk usage and memory usage, then summarize both."
```

The orchestrator decides whether to answer directly or delegate independent tasks. It starts up to **five** worker processes on your computer by default. Each worker uses its configured inference mode and model. The orchestrator sends each worker a text task over A2A, then stops the workers and combines their findings. The sender shows progress on stderr, including the worker names, modes, models, and exchanged text. The final answer goes to stdout. Use `--no-progress` for just the answer or `--json` for a single non-streaming A2A response envelope. Progress may display sensitive text in your local terminal.

The service stays up when you close the terminal and restarts on failure while the systemd user manager is running. Start it again after reboot. Keep LM Studio running for any local agents. After editing the TOML, restart the running unit to apply changes.

```bash
systemctl --user status agentmakita-orchestrator.service
systemctl --user restart agentmakita-orchestrator.service
systemctl --user stop agentmakita-orchestrator.service
```

To run in the foreground with a different limit, use `python3 -B orchestrator.py --max-workers 2` in one terminal and the sender in a second terminal. You can also append `--max-workers 2` to the service launch command. If port `8766` is taken, specify the same `--port` on the orchestrator and sender.

### Connect an A2A client

The orchestrator's [A2A 1.0 JSON-RPC](https://a2a-protocol.org/v1.0.0/specification/#9-json-rpc-protocol-binding) Agent Card is at `http://127.0.0.1:8766/.well-known/agent-card.json`. Use its advertised endpoint for `SendMessage` to get a direct text response, or `SendStreamingMessage` for live task updates and a final response. Streamed tasks exist for the duration of the request. The orchestrator handles one user request at a time, and each request starts a fresh Codex run.

The orchestrator and workers bind to `127.0.0.1` and run Codex with the read-only sandbox and web search disabled. Local processes can reach the listeners without credentials. If the selected inference backend is unavailable, Makita reports a failure.

For a standalone Makita agent, run `python3 -B a2a_server.py` and send text with `python3 -B send_a2a.py --port 8765 "Your task"`. The standalone listener starts its own Codex run directly and supports `SendMessage`.

## Run a one-off task

Install Python 3.11 or newer and make sure `codex` is on your `PATH`. For a local run, start LM Studio and load the [chosen model](#model-ids-and-defaults). Run your first task from the Makita folder.

```bash
cd ~/dev/agentMakita
python3 run_agent.py local "Check CPU load, memory, and disk usage. Summarize any issues."
```

Each run starts in the folder containing `run_agent.py` and ends when the task finishes. Press `Ctrl+C` to cancel.

## Choose a mode

| Mode | What it does |
| --- | --- |
| `local` | Runs your [chosen local model](#model-ids-and-defaults) through LM Studio using the `lms_win` Codex provider. |
| `cloud` | Sends the prompt directly to OpenAI through the Codex `cloud` profile. |
| `auto` | Runs locally first. In an interactive terminal, type `y` to start a separate cloud run with the original prompt or press Enter to finish. With non-interactive input, it stops after the local run. |

```bash
python3 run_agent.py cloud "Suggest a checklist for documenting a Python CLI."
python3 run_agent.py auto "Draft a generic disk-usage troubleshooting checklist."
python3 run_agent.py --help
```

## Permissions and sensitive data

The launcher defaults to the read-only sandbox. Add `--edit` when the task needs to create or edit project files.

```bash
python3 run_agent.py local "Create notes.md with a checklist for running Makita." --edit
```

[AGENTS.md](AGENTS.md) tells Makita to never modify local system configuration, including when `--edit` is enabled, and to never send sensitive information to internet services. The launcher does not filter prompts. Use `local` for sensitive tasks, and keep credentials, personal data, and confidential material out of prompts you send in `cloud` or approve in `auto`.

## Codex setup for one-off tasks

### LM Studio

On a fresh setup, add the `lms_win` provider to `~/.codex/config.toml`. If the provider already exists, use its existing entry.

```toml
[model_providers.lms_win]
name = "LM Studio"
base_url = "http://localhost:1234/v1"
wire_api = "responses"
```

This provider entry configures the connection for local one-off runs. Set `model` in `[one_off.local]` in Makita's TOML to choose the model. A2A listeners use their own model settings and Makita's managed local connection. If Codex cannot connect, query `/v1/models` from the same terminal and check that the server lists the selected model ID. If LM Studio runs elsewhere, the one-off launcher uses the address in this provider's `base_url`.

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
python3 git_privacy.py install
```

The installer copies the guard into Git's local hooks directory. It refuses to overwrite a different hook or install alongside a custom hook path. When updating the guard, review any existing hooks before replacing them with the new version. Keep these hooks enabled in every clone that can push.

The commit hook scans the index, including previously tracked and force-staged files. The commit message hook checks the message, and the push hook scans every commit reachable from each outgoing branch, including older snapshots and author and committer metadata. These checks run offline and report rule names without showing matched values. The allowed paths are listed in [git_privacy.py](git_privacy.py). Review a new path before adding it to the list.

Before staging, review the files locally for personal or confidential material and scan them with `python3 git_privacy.py files README.md`, substituting the exact paths you intend to stage. Git writes content into its local object database as soon as you stage it. Stage files by explicit path, then review the exact staged diff, commit message, and destination before pushing. In a trusted terminal using local inference, run `git diff --cached --no-ext-diff --no-textconv`, `python3 git_privacy.py index`, and `python3 git_privacy.py history`. Automated patterns can miss confidential prose, identifiers, and encoded or unfamiliar secrets. Keep all such material outside the checkout. Git hooks run on this clone and can be bypassed by other clients. Use GitHub's repository push protection if it is available for the repository. [GitHub push protection](https://docs.github.com/en/code-security/concepts/secret-security/push-protection)

### Codex during privacy review

Keep this configuration in the ignored `.codex/config.toml` for a trusted checkout. Launch Codex from this checkout using the local LM Studio model. Do GitHub pushes separately from your own terminal.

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
