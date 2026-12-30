---
name: agentmakita-a2a-diagnostics
description: Diagnose agentMakita A2A listener and planner problems, including port conflicts, unexpected local planning, and missing CODEX_API_KEY errors.
---

# AgentMakita A2A diagnostics

Start with the launch command, the client command, and the exact error or last progress line. Use the repository's README section “Set the Codex API key” for the operator workflow and check the current scripts if they disagree.

- **Address already in use.** The listener failed to bind its port. On Linux or WSL, inspect the actual port with `ss -ltnp 'sport = :8767'` (substitute the effective port). To identify the listener and its advertised capabilities, request its loopback Agent Card with `curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:8767/.well-known/agent-card.json`. Report whether the intended process is already serving and which port the client should use. Leave process and service changes to the operator.
- **Planning your request with Local Codex.** This is a progress line. For an unexpected local route, check whether the client passed `--local-planning`, the destination port, and the listener’s `urn:agentmakita:public-planning` extension. A cloud-configured listener still plans unmarked requests locally. If the request stalls, establish the last completed stage before attributing it to planning, workers, or synthesis.
- **Cloud planning requires CODEX_API_KEY in the orchestrator environment.** The selected listener advertises cloud planning, but its startup did not capture a nonblank key. The default foreground launcher and client both use port `8766`. The legacy explicit `--public-planning` launcher uses `8767`. Match `send_a2a.py --port` to the launcher’s `MAKITA_PORT` override or default. The key belongs to the launcher’s environment at process start, and the orchestrator removes it from its environment after capturing it. An Agent Card can confirm capability only.

If the operator needs to check the Bash launch shell, this reports only whether a nonblank value is exported. Run it in the terminal that will start the orchestrator.

```bash
bash -c 'if [[ ${CODEX_API_KEY:-} =~ [^[:space:]] ]]; then printf "Key is exported and nonblank\n"; else printf "Key is missing or blank\n"; fi'
```

Keep credentials out of diagnostics. Avoid broad environment dumps and shell tracing. A running local orchestrator with at least two workers can be exercised with `python3 -B smoke_a2a.py --port 8766`. Use the public-planning README example with synthetic text only when a hosted check is in scope.
