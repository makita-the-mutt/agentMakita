---
name: agentmakita-architecture-diagrams
description: Create or update diagrams of agentMakita request routing, planner selection, delegation, policy-backed lookups, and local or hosted inference boundaries.
---

# AgentMakita architecture diagrams

Use the README’s architecture and A2A sections to orient yourself, then verify the depicted path in code. For request routing, follow `send_a2a.py` and `a2a_client.py` into `a2a_server.py` and `orchestrator.py`. For outbound lookups, use `opa_broker.py` and the lookup loop in `a2a_server.py`. Treat the standalone listener and the `run_agent.py` one-off path as separate entry points when they are relevant.

Choose a Mermaid sequence diagram for the life of a request or a flowchart for caller entry points and trust boundaries. Use the visualization skill when available and an interactive view would help the reader explore routing decisions. Use synthetic content in examples.

- For planner routing, show hosted Codex planning as the text client default and local planning when the client passes `--local-planning`. The client marks hosted requests on the A2A wire. Show the direct-answer branch when it matters. With delegation, the orchestrator starts temporary worker processes on loopback. Public workers call the hosted planner model and local workers call LM Studio. The orchestrator combines their results locally.
- For data flow, label what crosses each relevant boundary, such as public request text, a structured plan, worker results, or a public HTTPS lookup. For public workers, show their tasks, selected public source guidance, and brokered results crossing the hosted inference boundary. Show OPA authorization, lookup execution, and final synthesis on the local side.
- For policy flow, show the broker’s OPA authorization before hostname resolution and destination authorization before connecting. Give denial its own outcome if lookup failure is part of the diagram.
- For A2A protocol flow, distinguish Agent Card discovery from message delivery and show streamed progress separately from the final reply when streaming is the subject.

Check each arrow against its caller, condition, and payload. Include ports only when they help explain routing, and mark defaults as configurable.
