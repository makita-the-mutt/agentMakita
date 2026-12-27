# agentMakita

Makita is a local Codex agent powered by `openai/gpt-oss-20b` through LM Studio. It can listen for A2A messages in the background or handle a one-off task in your terminal. Its Python scripts use only the standard library.

## Send Makita an A2A message

Install Python 3 and make sure `codex` is on your `PATH`. Load `openai/gpt-oss-20b` in LM Studio and start its local server on port `1234`. The A2A listener uses `http://localhost:1234/v1` for inference.

On Linux with a systemd user manager, start Makita in the background. If it is already running, go straight to the sender command.

```bash
cd ~/dev/agentMakita
systemd-run --user --unit=agentmakita --property=Restart=on-failure --property=RestartSec=3s \
  /usr/bin/python3 -B "$PWD/a2a_server.py"
```

Send quoted text or pipe in a longer message. Use `--json` to see the A2A response envelope.

```bash
python3 -B send_a2a.py "Explain in one sentence what you can help with."
printf '%s\n' 'Summarize what disk usage tells me.' | python3 -B send_a2a.py --json
```

The service stays up when you close the terminal and restarts on failure while the systemd user manager is running. It is a transient service, so start it again after reboot. LM Studio must remain running for Makita to answer. Use these commands to inspect or stop the service.

```bash
systemctl --user status agentmakita.service
journalctl --user -u agentmakita.service -n 30
systemctl --user stop agentmakita.service
```

To run the listener in a terminal instead, use `python3 -B a2a_server.py` and run the sender in a second terminal. If port `8765` is taken, specify the same `--port` on the listener and sender.

### Connect an A2A client

The [A2A 1.0 JSON-RPC](https://a2a-protocol.org/v1.0.0/specification/#9-json-rpc-protocol-binding) Agent Card is at `http://127.0.0.1:8765/.well-known/agent-card.json`. Use its advertised endpoint for `SendMessage` with text parts. Each request starts a fresh Codex run and returns a direct text message. The service processes one request at a time and supports single-turn request and reply.

The listener binds to `127.0.0.1` and uses the read-only Codex sandbox with web search disabled. Local processes can reach it without credentials, so keep the listener on loopback. If LM Studio is unavailable, the sender reports an error.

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
