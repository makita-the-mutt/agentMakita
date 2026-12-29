---
name: agentmakita-codex-integration
description: Develop agentMakita's Codex CLI integration, including planner selection, model settings, credential handoff, and isolation of inference subprocesses.
---

# AgentMakita Codex integration

- Trace a change from its entry point. `restart_makita.sh` handles launcher mode, key input, and port selection. `makita_config.py` and `orchestrator.py` resolve TOML settings and the model used at each stage. `send_a2a.py` and `a2a_client.py` carry per-request opt-in. `a2a_server.py` validates it and builds the Codex subprocess invocation. `run_agent.py` is the separate one-off path.
- For changes that depend on Codex CLI flags, provider configuration, or authentication behavior, check the installed CLI’s version and help and verify the supported behavior in official OpenAI docs. Use `openai-docs` when available. Check agentMakita’s actual invocation before adopting a generic Codex CLI authentication example. It uses a temporary `CODEX_HOME` and ignores user config.
- Preserve the two gates for hosted planning. The listener must be configured for cloud planning and the request must explicitly opt in. Check both direct and streaming A2A paths for routing changes. Keep the launcher’s key check ahead of service operations and keep the captured key limited to the hosted planner subprocess.
- Keep workers, brokered lookups, and final synthesis local. The hosted planner gets static planning instructions and the opted-in public request. Keep the isolated working directory, environment, disabled tools, and output schema in mind when editing the invocation or interpreting differences from an interactive Codex session.

For offline verification, run `python3 -B -m unittest discover -s tests`. Existing mocks in `tests/test_opa.py` cover unmarked requests, hosted subprocess environment, credential rejection, and direct and streaming callback wiring. Use synthetic values in subprocess tests. When an operator-facing flag or setup step changes, update the corresponding README instructions.
