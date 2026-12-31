---
name: agentmakita-architecture-diagrams
description: Review and update README.md and its Mermaid diagrams whenever agentMakita code, configuration, policies or architecture change. Also use for standalone architecture diagrams.
---

# agentMakita README and architecture diagrams

## Review after a change

1. Compare the task's final changes with the documented behavior. Include additions, removals and renamed options. Use repository defaults and synthetic examples. Keep personal overrides and runtime data private.
2. Check affected setup steps, commands, examples, defaults, tables, policy descriptions and development instructions. Search for repeated claims, including the governance summary and request flows. Update links and the table of contents if headings move.
3. Inspect each Mermaid block for affected roles, branches, payloads, limits and trust boundaries. Update the prose and all affected diagrams together. Add a diagram when a new flow needs one. Leave accurate material alone, including for internal refactors.
4. Recheck changed arrows against the implementation and verify Markdown fences and links. Validate changed Mermaid locally when a renderer is available. Report any unverified parts and explain a no-change review briefly.

## Trace the architecture

Use the README’s architecture and A2A sections to orient yourself, then verify the depicted path in code. For request routing, follow `send_a2a.py` and `a2a_client.py` into `a2a_server.py` and `orchestrator.py`. For outbound lookups, use `opa_broker.py` and the lookup loop in `a2a_server.py`. Treat the standalone listener and the `run_agent.py` one-off path as separate entry points when they are relevant.

Choose a Mermaid sequence diagram for the life of a request or a flowchart for caller entry points and trust boundaries. Use the visualization skill when available and an interactive view would help the reader explore routing decisions. Use synthetic content in examples.

- For orchestrated requests, trace the text client's default `--cloud` mode and explicit `--local` mode. Check Agent Card discovery and the hosted request marker. Follow the selected mode through planning, per-slot worker inference and synthesis. A direct answer skips workers and synthesis.
- Distinguish local processes from model calls. Temporary workers use loopback A2A. OPA authorization and brokered HTTPS lookups run locally in both modes. Check which public prompt, capabilities, tasks, guidance, results and synthesis inputs cross the hosted boundary at each stage.
- For policy flow, show the broker’s OPA authorization before hostname resolution and destination authorization before connecting. Give denial its own outcome if lookup failure is part of the diagram.
- For A2A protocol flow, distinguish Agent Card discovery from message delivery and show streamed progress separately from the final reply when streaming is the subject.

Check each arrow against its caller, condition, and payload. Include ports only when they help explain routing, and mark defaults as configurable.
