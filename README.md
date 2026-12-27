# agentMakita

Makita is a local Codex agent powered by `openai/gpt-oss-20b` through LM Studio. It can listen for A2A messages in the background or handle a one-off task in your terminal. Its Python scripts use only the standard library.

## Architecture and data flow

```mermaid
flowchart LR
    subgraph machine["Local machine"]
        user["User terminal"]
        sender["Text-to-A2A client<br/>send_a2a.py"]
        orchestrator["A2A orchestrator<br/>orchestrator.py · port 8766"]
        workers["On-demand A2A workers<br/>a2a_server.py · default limit 5"]
        standalone["Standalone A2A agent<br/>a2a_server.py · port 8765"]
        launcher["One-off launcher<br/>run_agent.py"]
        localCodex["Codex CLI · local inference<br/>Separate runs for each task"]
        cloudCodex["Codex CLI · cloud profile"]
        tools["Local commands and file access<br/>Controlled by the Codex sandbox"]
        lmStudio["LM Studio · localhost:1234/v1<br/>Runs openai/gpt-oss-20b"]

        user <-->|"Text in · progress and answer out"| sender
        sender <-->|"A2A request · streamed updates and final reply"| orchestrator
        sender <-->|"Optional A2A request and reply"| standalone
        orchestrator <-->|"A2A subtasks and worker replies"| workers
        orchestrator <-->|"Planning and final synthesis"| localCodex
        workers <-->|"Worker prompts and findings"| localCodex
        standalone <-->|"Prompt and answer"| localCodex

        user <-->|"One-off prompt and output"| launcher
        launcher <-->|"Local mode or first run in auto mode"| localCodex
        launcher <-->|"Cloud mode or confirmed auto rerun"| cloudCodex
        localCodex <-->|"Inference requests and model responses"| lmStudio
        localCodex <-->|"Tool calls and results"| tools
        cloudCodex <-->|"Tool calls and results"| tools
    end

    cloudCodex <-->|"Inference requests and model responses"| openai["OpenAI cloud"]
```

The orchestrator can answer directly or start workers when its plan calls for delegation. It streams the worker names, tasks, and replies back to the text client.

LM Studio hosts `openai/gpt-oss-20b` and serves inference at `http://localhost:1234/v1`. Codex sends local inference requests to LM Studio and uses its model responses to answer or decide which sandboxed tools to call. The orchestrator, workers, standalone agent, and local one-off runs all use this path. Only the one-off launcher offers the cloud route.

## Run the Makita orchestrator

Install Python 3 and make sure `codex` is on your `PATH`. Load `openai/gpt-oss-20b` in LM Studio and start its local server on port `1234`. The orchestrator and workers use `http://localhost:1234/v1` for inference.

On Linux with a systemd user manager, start the orchestrator in the background. If it's already running, go straight to the sender command.

```bash
cd ~/dev/agentMakita
systemd-run --user --unit=agentmakita-orchestrator --property=Restart=on-failure --property=RestartSec=3s \
  /usr/bin/python3 -B "$PWD/orchestrator.py"
```

The text client connects to the orchestrator on port `8766` by default. Send quoted text or pipe in a longer message.

```bash
python3 -B send_a2a.py "Explain in one sentence what you can help with."
python3 -B send_a2a.py "Use separate workers to check disk usage and memory usage, then summarize both."
```

The orchestrator decides whether to answer directly or delegate independent tasks. It starts up to **five** local Makita worker processes on demand, sends each a text task over A2A, then stops the workers and combines their findings. The sender shows progress on stderr, including the worker names and the task text and replies exchanged with each worker. The final answer goes to stdout. Use `--no-progress` for just the answer or `--json` for a single non-streaming A2A response envelope. Progress may display sensitive text in your local terminal.

The service stays up when you close the terminal and restarts on failure while the systemd user manager is running. Start it again after reboot. LM Studio must remain running for Makita to answer.

```bash
systemctl --user status agentmakita-orchestrator.service
systemctl --user stop agentmakita-orchestrator.service
```

To run in the foreground with a different limit, use `python3 -B orchestrator.py --max-workers 2` in one terminal and the sender in a second terminal. You can also append `--max-workers 2` to the service launch command. If port `8766` is taken, specify the same `--port` on the orchestrator and sender.

### Connect an A2A client

The orchestrator's [A2A 1.0 JSON-RPC](https://a2a-protocol.org/v1.0.0/specification/#9-json-rpc-protocol-binding) Agent Card is at `http://127.0.0.1:8766/.well-known/agent-card.json`. Use its advertised endpoint for `SendMessage` to get a direct text response, or `SendStreamingMessage` for live task updates and a final response. Streamed tasks exist for the duration of the request. The orchestrator handles one user request at a time, and each request starts a fresh Codex run.

The orchestrator and workers bind to `127.0.0.1` and use local Codex with the read-only sandbox and web search disabled. Local processes can reach the listeners without credentials. If LM Studio is unavailable, the sender reports an error.

For a standalone Makita agent, run `python3 -B a2a_server.py` and send text with `python3 -B send_a2a.py --port 8765 "Your task"`. The standalone listener starts its own Codex run directly and supports `SendMessage`.

## Run a one-off task

Install Python 3 and make sure `codex` is on your `PATH`. In LM Studio, load `openai/gpt-oss-20b` and start the local server on port `1234`. Run your first task from the Makita folder.

```bash
cd ~/dev/agentMakita
python3 run_agent.py local "Check CPU load, memory, and disk usage. Summarize any issues."
```

Each run starts in the folder containing `run_agent.py` and ends when the task finishes. Press `Ctrl+C` to cancel.

## Choose a mode

| Mode | What it does |
| --- | --- |
| `local` | Uses `openai/gpt-oss-20b` through the `lms_win` Codex provider. |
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

If Codex cannot connect, run `curl -fsS http://localhost:1234/v1/models` from the same terminal. Check that the server responds and lists `openai/gpt-oss-20b`. If LM Studio runs on a different host, set `base_url` to the reachable server address.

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
