<!-- Describes agentMakita's architecture and shows how to configure, run, and review the agent and its policies. -->

# agentMakita

**agentMakita orchestrates parallel Codex agents using multiple security frameworks for defense in depth.** A local [orchestrator](#workflow-and-architecture) plans the work, dispatches assignments over Agent2Agent (A2A), and combines the results into one answer. Signed identities limit each worker to one assignment. Open Policy Agent (OPA) governs outbound access, encryption protects saved conversations, and Git privacy checks help prevent accidental disclosure during development.

## Security at a glance

| Control | How it protects your data |
| --- | --- |
| [Short-lived worker identities](#short-lived-worker-identities) | The orchestrator signs a token for one assignment, binding it to the task text, run, worker invocation, permitted capabilities, lookup budget, and deadline. The worker accepts the task once and tracks a distinct action ID for each lookup, up to two per assignment by default. |
| [Open Policy Agent (OPA) policies](#open-policy-agent-opa-policies) | The broker requires approval before DNS resolution and again before connecting. OPA verifies the worker token and checks that the role and capability permit an HTTPS GET for that host, path, and query in the [source catalog](#opa-source-catalog). A denial or unavailable OPA stops the lookup. |
| [GeoIP and search filtering](#geoip-and-search-filtering) | The broker stops a lookup if any destination IP has an unknown or blocked country. It blocks searches that name blocked country domains before contacting Brave Search and filters returned links and snippets. The default blocklist covers China, Iran, North Korea, Russia, Turkey, and Ukraine. |
| [Cloud and local inference](#cloud-and-local-inference) | One mode covers planning, worker inference, and synthesis. The text client defaults to `--cloud` for the orchestrator. Send only public prompts to hosted Codex. Use `--local` for private prompts to keep inference in LM Studio. The broker and OPA run locally in both modes. |
| [Memory encryption](#memory-encryption) | **AES-256-GCM encryption is on by default** for local and cloud conversations saved on disk. The restart script asks before creating a dedicated key and reuses it on later starts. The orchestrator rejects snapshots that fail authentication. |
| [Conversation history](#conversation-history) | The client resumes one active chat per user, mode and port by default. **`--new-chat` starts fresh** and `--no-memory` isolates one turn. [Automatic resets](#automatic-conversation-resets) are off by default. [Named archives](#archive-and-resume-a-conversation) are optional. Cloud turns can send previous public context to hosted Codex. Local history stays separate. |
| [Git privacy checks](#git-privacy-checks) | During development, offline checks limit which files can be committed and scan for sensitive content in files, commit messages, identities and branch names. Local review covers what automated rules can miss. |

**Local inference still allows public lookups.** [General web search](#general-web-search) is enabled in the bundled policy and requires a separate Brave Search API key. Brave receives public search terms even in local mode. Keep sensitive data out of URLs and search terms in both modes. [Disable general web search](#disable-general-web-search) to limit lookups to specific providers.

## Table of contents

- [Getting started](#getting-started)
  - [Try a public lookup](#try-a-public-lookup)
  - [Dependencies](#dependencies)
- [Workflow and architecture](#workflow-and-architecture)
  - [How the planner checks lookup access](#how-the-planner-checks-lookup-access)
  - [Request flows](#request-flows)
  - [Models and worker limits](#models-and-worker-limits)
- [Security](#security)
  - [Short-lived worker identities](#short-lived-worker-identities)
  - [Open Policy Agent (OPA) policies](#open-policy-agent-opa-policies)
  - [GeoIP and search filtering](#geoip-and-search-filtering)
  - [Cloud and local inference](#cloud-and-local-inference)
  - [Memory encryption](#memory-encryption)
  - [Conversation history](#conversation-history)
  - [Git privacy checks](#git-privacy-checks)
    - [Install and run the privacy checks](#install-and-run-the-privacy-checks)
    - [Codex during privacy review](#codex-during-privacy-review)
- [Shared defaults and personal overrides](#shared-defaults-and-personal-overrides)
  - [Set up your personal config.toml](#set-up-your-personal-configtoml)
  - [Set the HTTPS response limit](#set-the-https-response-limit)
  - [Set the worker lifetime](#set-the-worker-lifetime)
  - [Model IDs and defaults](#model-ids-and-defaults)
  - [If a model is unavailable](#if-a-model-is-unavailable)
  - [Configure the planner, workers and synthesizer](#configure-the-planner-workers-and-synthesizer)
  - [Set the Codex API key](#set-the-codex-api-key)
- [Run the agentMakita orchestrator](#run-the-agentmakita-orchestrator)
  - [Start the components individually](#start-the-components-individually)
  - [Restart agentMakita](#restart-agentmakita)
    - [Restart individual listeners](#restart-individual-listeners)
- [A2A client and standalone agent](#a2a-client-and-standalone-agent)
  - [Persistent conversations](#persistent-conversations)
    - [Automatic conversation resets](#automatic-conversation-resets)
    - [Archive and resume a conversation](#archive-and-resume-a-conversation)
    - [Storage and A2A metadata](#storage-and-a2a-metadata)
- [Run a one-off task](#run-a-one-off-task)
  - [Device location](#device-location)
- [Permissions and sensitive data](#permissions-and-sensitive-data)
  - [OPA authorization](#opa-authorization)
    - [OPA source catalog](#opa-source-catalog)
    - [General web search](#general-web-search)
    - [Check whether search is active](#check-whether-search-is-active)
    - [Disable general web search](#disable-general-web-search)
    - [Weighted source selection](#weighted-source-selection)
    - [Worked example — Amazon vs Google stock analysis](#amazon-vs-google-stock-analysis)
    - [Change and test a source permission](#change-and-test-a-source-permission)
    - [Outbound country blocking](#outbound-country-blocking)
      - [Set up GeoIP destination lookups](#set-up-geoip-destination-lookups)
- [Codex development hooks](#codex-development-hooks)
  - [README and diagram review](#readme-and-diagram-review)
- [Local A2A smoke test](#local-a2a-smoke-test)

## Getting started

**You can skip creating `~/.config/agentmakita/config.toml`.** The repository ships with [shared defaults](#shared-defaults-and-personal-overrides) for both cloud and local runs. Create a personal file only to change a setting.

agentMakita was built and tested on Windows with Windows Subsystem for Linux (WSL). Run the setup commands in the WSL shell. On native Linux or macOS, use the dependency links below for manual setup where needed. Those platforms have not been tested end to end.

1. From the repository root, run the [dependency installer](install_dependencies.sh) as your regular user. It checks what's available and asks before each missing component it can install. Press Enter to skip a prompt.

   ```bash
   bash install_dependencies.sh
   export PATH="${CODEX_INSTALL_DIR:-$HOME/.local/bin}:$HOME/.local/bin:$HOME/.lmstudio/bin:$PATH"
   ```

   Run `bash install_dependencies.sh --check` to check dependencies without installing. This mode checks model availability through the running local API. In interactive mode the script can also ask to inspect the local model library, which may start LM Studio. Automatic system packages use APT on Ubuntu or Debian and may require `sudo`. If APT reports stale or missing package metadata, refresh it with `sudo apt update` and rerun. Codex and llmster use their official installers, which may update your user shell profile. To reuse Windows LM Studio from WSL, make `lms.exe` available via `PATH` or set `LM_STUDIO_CLI` to its executable path. The installer can also detect a running Windows LM Studio server through its local API.

2. [Download and load a model in LM Studio](#prepare-the-lm-studio-model). The bundled local model for all three roles is `openai/gpt-oss-20b`. To change any role, [set up your personal config.toml](#set-up-your-personal-configtoml).

   For general web research, [configure a Brave Search API key](#general-web-search) before launching. Text tasks and dedicated providers such as stock quotes work without it.

3. From the repository root, run the [restart script](restart_makita.sh) if your Linux or WSL environment has a systemd user manager and access to `lms` or `lms.exe`. On first use, confirm creation of the [memory encryption key](#memory-encryption). The script starts stopped components and asks for confirmation before restarting running ones. With the shared defaults it manages the LM Studio API on port `1234`, OPA on `8181`, the orchestrator on `8766`, and the standalone listener on `8765`.

   ```bash
   ./restart_makita.sh
   ```

   The default launch runs the orchestrator in the foreground. After memory setup it checks the exported `CODEX_API_KEY` first, then `OPENAI_API_KEY`, and [prompts for a key](#set-the-codex-api-key) only if both are missing or blank. For a background launch without an OpenAI key, use `./restart_makita.sh --local` and pass `--local` to the text client. If you prefer manual foreground processes or lack a systemd user manager, [start the components individually](#start-the-components-individually). See [Restart agentMakita](#restart-agentmakita) for custom ports and existing services.

4. From a second terminal, send a public test prompt to the orchestrator. Add `--local` if you chose the background launch.

   ```bash
   python3 -B send_a2a.py 'Summarize the benefits of keeping a checklist.'
   ```

5. Set up **GeoIP destination-country lookups**. Install the `maxminddb` reader and Country MMDB when prompted in step 1, or follow the [manual GeoIP setup](#set-up-geoip-destination-lookups). The broker uses these local dependencies to identify the country of each destination IP address before OPA evaluates a brokered HTTPS request. The text-only test in step 4 works without a GeoIP database.

### Try a public lookup

After setting up GeoIP, send a public request from a second terminal. The default client and launcher use port `8766`.

```bash
python3 -B send_a2a.py --cloud 'Compare Amazon (AMZN) and Google (GOOGL) by percentage change since the previous close. Use one quote worker per ticker, cite both sources and skip web search.'
```

To run the same request with local inference, select `--local`.

```bash
python3 -B send_a2a.py --local 'Compare Amazon (AMZN) and Google (GOOGL) by percentage change since the previous close. Use one quote worker per ticker, cite both sources and skip web search.'
```

If you set `MAKITA_PORT` for the restart script, use that value with `--port`. Public HTTPS lookups in both modes require OPA approval. The [stock comparison](#amazon-vs-google-stock-analysis) uses dedicated quote endpoints and works with [general web search disabled](#disable-general-web-search).

To try [general web search](#general-web-search) after configuring Brave, use public keywords and ask for citations.

```bash
python3 -B send_a2a.py --local 'Search the web for Python documentation. List the relevant links and summarize their search snippets.'
```

### Dependencies

| Dependency | Used for |
| --- | --- |
| Python 3.11+ with SSL and `tomllib` | The CLI, orchestrator, A2A client and listeners, broker, and tests. A2A uses the Python standard library. [Python downloads](https://www.python.org/downloads/) |
| `PyJWT[crypto]>=2` | Signs and verifies delegated worker identities. The included `cryptography` dependency also provides AES-GCM for conversation storage. The installer offers `python3-jwt` and `python3-cryptography` for system Python or the PyJWT crypto extra in a virtual environment. |
| Codex CLI | Cloud and local inference through `codex exec`. Persistent conversations use [Codex session resume](https://developers.openai.com/codex/noninteractive/#resume-a-non-interactive-session), tested with CLI 0.180.0. The standalone CLI installation is sufficient for this workflow. [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) |
| LM Studio desktop or the headless llmster runtime | The local Responses API defaults to `127.0.0.1:1234`. Use a downloaded model that supports structured JSON through that API. agentMakita defaults to `openai/gpt-oss-20b`. Choose a model that fits your hardware and storage. [Codex integration](https://lmstudio.ai/docs/integrations/codex) · [Headless setup](https://lmstudio.ai/docs/developer/core/headless) |
| Open Policy Agent 1.x | Evaluates the bundled Rego policies for source selection and authorizing brokered requests. It listens on `127.0.0.1:8181` by default. [OPA installation](https://www.openpolicyagent.org/docs#running-opa) |
| `maxminddb` and a Country MMDB file | Local GeoIP destination-country lookups for the OPA policy. Install `maxminddb` in the Python environment you use to run agentMakita. The installer can use the APT package for system Python or pip in an active virtual environment. It offers DB-IP Country Lite, distributed under CC BY 4.0. [Manual GeoIP setup](#set-up-geoip-destination-lookups) · [IP geolocation by DB-IP](https://db-ip.com/) |
| [Brave Search API key](#general-web-search) | Required only for general web search in either inference mode. |
| DNS and trusted CA certificates | Resolve provider hostnames and verify TLS for brokered HTTPS connections. |
| Bash, curl, GNU coreutils, tar, and gzip | Setup and downloads. Bash is needed to launch the installer. The OPA download also uses `sha256sum`. |
| Git | Clone the repository and use the privacy and Codex development hooks. [Git downloads](https://git-scm.com/downloads) |
| systemd user manager, `lms` or `lms.exe`, curl, and GNU coreutils | Optional background service and restart workflow. The restart script uses `systemctl`, `systemd-run`, and `timeout`. The `-debug` flag also requires `journalctl`. Use the foreground commands if the systemd user manager is unavailable. |
| Windows PowerShell (`powershell.exe`) via WSL interop, Windows .NET Framework `System.Device`, and Windows Location services | Optional one-off device location. These come from the Windows host. The installer checks for PowerShell on `PATH`. [Device location](#device-location) |

## Workflow and architecture

**The orchestrator and worker processes always run on your computer.** Python code manages the workflow, signs assignments and saves chats. These operations need no AI model. The local Codex CLI calls the planner, worker and synthesizer models in one mode for the entire request.

- **`--cloud` (default)** uses OpenAI for all model calls. No local model is required. Prompts, resumed cloud context and research results can reach OpenAI.
- **`--local`** uses LM Studio on your computer for all model calls. Public research can still contact external providers.

In the diagram, blue boxes always run locally. Purple boxes show model calls. The orange box is an external data source.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 300
    rankSpacing: 30
    nodeSpacing: 22
    padding: 10
---
flowchart TD
    client["<b>Local client · send_a2a.py</b><br/>Check mode on the Agent Card"]
    client -->|Loopback A2A| orchestrator["<b>Local Python orchestrator</b><br/>Load chat context and lookup rules<br/>No local model required"]
    orchestrator -->|Prompt and context| plan(["<b>Planner model</b><br/>--cloud → OpenAI<br/>--local → LM Studio"])
    plan -->|Direct answer| finish
    plan -->|Assignments| dispatch["<b>Local Python orchestrator</b><br/>Validate the plan and sign tasks"]
    dispatch -.->|Validation feedback if revisions remain| plan
    dispatch -->|Loopback A2A| workers["<b>Local worker processes</b><br/>Run signed tasks in parallel"]
    workers -->|Task and guidance| infer(["<b>Worker model</b><br/>--cloud → OpenAI<br/>--local → LM Studio"])
    infer -->|Research URL| broker["<b>Local worker, broker and OPA</b><br/>Check the URL before DNS<br/>Check IPs before connecting"]
    broker -->|Approved HTTPS| provider["<b>External research provider</b>"]
    provider -->|Public data| broker
    broker -->|Data or denial| infer
    infer -->|Worker findings| collect["<b>Local Python orchestrator</b><br/>Collect results and stop workers"]
    collect -->|Prompt and results| combine(["<b>Synthesizer model</b><br/>--cloud → OpenAI<br/>--local → LM Studio"])
    combine -->|Combined answer| finish["<b>Local Python orchestrator</b><br/>Save the chat if enabled<br/>Return the answer to the client"]

    classDef machine fill:#e8f0ff,stroke:#37599b,color:#142c55
    classDef model fill:#f3ebff,stroke:#7546a3,color:#42206a
    classDef external fill:#fff3da,stroke:#a96818,color:#693e09
    class client,orchestrator,dispatch,workers,broker,collect,finish machine
    class plan,infer,combine model
    class provider external
```

The planner can assign both kinds of tasks in one request.

- **Text tasks** use supplied context and model knowledge, such as comparing two stock prices you provide. Workers receive no lookup permissions.
- **Research tasks** need outside evidence, such as [fetching current Amazon and Google stock prices](#amazon-vs-google-stock-analysis). Workers receive only the capabilities they need. OPA must authorize each public lookup, even with `--local`.

See [Cloud and local inference](#cloud-and-local-inference) for the full exchange, including mode checks and archive requests that skip all model calls.

### How the planner checks lookup access

After validating the route, the orchestrator checks for a [saved conversation](#persistent-conversations) if memory is enabled and a chat ID is supplied. Both planners receive the configured assignment and lookup limits. When worker lookups are enabled, the orchestrator reads the **worker** catalog from local OPA before planning. Hosted Codex receives the public request and available capability names. With `--local`, LM Studio receives the request, the same names and relevant source guidance. Both planners describe each task with `task`, `requires_lookup` and `capabilities`. The planner can also report unsupported parts of the request in `answer`.

The mode stays the same through delegation and synthesis. The client refuses cloud requests on a local-only orchestrator before sending the prompt. An A2A request without cloud metadata uses local inference throughout. An empty or unavailable catalog still permits text tasks. The orchestrator reports which condition it encountered and skips research that needs missing capabilities.

Research tasks must name at least one capability from the catalog. The default maximum is two distinct capabilities per identity. Text tasks must have an empty list. If a plan fails validation and the catalog is nonempty, the orchestrator sends the errors back to the planner. The [defaults](#runtime-limits) allow one revision and 180 seconds for all planning calls combined, separate from the [worker lifetime](#set-the-worker-lifetime). If a revision times out or returns a malformed plan, the orchestrator keeps the supported assignments from the previous plan. All sources share the [lookup budget for that identity](#short-lived-worker-identities).

### Request flows

| Step | From → To | What happens |
| --- | --- | --- |
| 1 | Terminal → Text client | You enter or pipe in a prompt. |
| 2 | Text client ↔ Orchestrator | The client checks the Agent Card and marks cloud requests. Local requests omit the cloud marker. The client includes a chat ID only when both sides enable memory and the request allows it. |
| 3 | Orchestrator ↔ OPA and planner | Load any saved conversation for this mode and ID, read the worker catalog if lookups are enabled, use the selected mode’s planner to plan up to `max_workers` assignments and validate each one. The planner can revise once by default. A direct answer goes to step 8. |
| 4 | Orchestrator ↔ Workers | Set each deadline, confirm research capabilities and sign each accepted assignment. A worker verifies its identity before reporting its port. The orchestrator then sends the task, which the worker admits once. |
| 5 | Workers ↔ Codex | Workers with signed capabilities can propose URLs for the local broker. Text-only workers answer from supplied information. |
| 6 | Workers → Orchestrator | Workers return findings and diagnostics over A2A. The orchestrator stops each worker as it finishes. |
| 7 | Orchestrator ↔ Synthesizer | The cloud or local synthesizer combines the prompt, the previous exchange if available, worker results and gaps. Lookups are disabled. |
| 8 | Orchestrator → Text client → Terminal | The default client streams progress. After a successful turn the orchestrator saves the chat if enabled (encrypted by default) and returns the answer and diagnostics. |

| Other path | From → To | What happens |
| --- | --- | --- |
| Standalone A2A | Text client ↔ Standalone agent ↔ Codex | The standalone listener uses one local model without delegation. |
| One-off | Terminal ↔ One-off launcher ↔ Codex | The launcher uses one local model and exits. |
| Local inference | Codex ↔ [LM Studio](https://lmstudio.ai/) | Codex calls the configured local model. |
| Cloud inference | Codex ↔ OpenAI | The orchestrator and worker processes run locally. The planner, workers and synthesizer use hosted models. |

### Models and worker limits

The [shared defaults](model_defaults.toml) let you choose a model for each role. By default, the orchestrator runs up to **five workers in parallel**. Each assignment has a [180-second deadline](#set-the-worker-lifetime) that includes capability selection, startup, inference, and lookups.

| Role | Responsibility | Cloud default | Local default |
| --- | --- | --- | --- |
| Planner | Answer directly or split the request into independent assignments. | `gpt-6.3-astra` | `openai/gpt-oss-20b` |
| Worker | Complete one assignment using only its permitted lookups. | `gpt-6-luna` | `openai/gpt-oss-20b` |
| Synthesizer | Combine the evidence and explain gaps without making new lookups. | `gpt-6.2-sol` | `openai/gpt-oss-20b` |

Use [personal overrides](#configure-the-planner-workers-and-synthesizer) to select models by role or worker slot without changing the repository defaults. Choosing a model grants no extra lookup permissions. The [source catalog](#opa-source-catalog) controls which providers are available and [ranks them by weight](#weighted-source-selection).

## Security

Each control applies at a different point in the workflow. The first four govern a running request. The next two govern what survives between requests. Git privacy checks protect the repository during development.

### Short-lived worker identities

The orchestrator signs a fresh token (JWT) for each assignment. A worker verifies the token before opening a loopback port and accepts its assigned task only once. For research lookups, Open Policy Agent (OPA) independently verifies the token using the [public key in `verification.json`](#signing-key-lifecycle).

**Two assignments mean two identities.** Even when both workers use the same model, each gets its own token, task and lookup budget. Only the one-assignment rule is fixed among the limits below.

| Limit | Default | Setting in `[orchestrator]` |
| --- | --- | --- |
| Assignments per request | 2–5 | `min_workers` sets the planner’s target minimum. `max_workers` sets the hard maximum. |
| **Assignments per identity** | **1 (fixed)** | Cannot be configured. The worker rejects a second task, including a replay of the first. |
| Distinct lookup capabilities per identity | 0–2 | `max_lookup_capabilities` limits the kinds of lookups granted. Text-only tasks get none. |
| Lookup attempts per identity | Up to 2 | `max_lookup_attempts` applies across all granted capabilities and sources. Denied and failed attempts count. |
| [Identity lifetime](#set-the-worker-lifetime) | 180 seconds | `worker_timeout_seconds` covers capability selection, startup, inference and lookups. |

For example, the [stock comparison](#weighted-source-selection) assigns `AMZN` to one worker and `GOOGL` to another. Each needs one capability, `stock_quote`. Trying Yahoo Finance uses one attempt. Trying CNBC as a fallback uses a second attempt under the same capability. With the defaults, those two identities can make up to four attempts combined. A full request with five research workers can make up to ten (`max_workers × max_lookup_attempts`).

To change these limits for cloud and local workers, edit the existing `[orchestrator]` table in `~/.config/agentmakita/config.toml` and [restart the orchestrator](#restart-individual-listeners). These are the [shared defaults](model_defaults.toml).

```toml
[orchestrator]
min_workers = 2
max_workers = 5
max_lookup_capabilities = 2
max_lookup_attempts = 2
worker_timeout_seconds = 180
```

Use positive integers for worker counts and lifetime. The planner caps its minimum target at the effective maximum, including any `--max-workers` override. It can use fewer workers when sources are limited or answer directly when asked to skip delegation. Both lookup limits accept nonnegative integers. Setting either to `0` disables lookups for delegated workers while keeping text assignments available.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 280
    rankSpacing: 32
    nodeSpacing: 28
    padding: 10
---
flowchart TD
    setup("Signing files at restart?") -->|Neither exists| create["Generate private key in signing.pem<br/>Save public key in verification.json"]
    setup -->|Private key present| validate["Validate key pair and file access<br/>Rebuild missing public file"]
    setup -->|Public file only| stop["Stop restart and recover the key pair"]
    validate -->|Invalid| stop
    validate -->|Valid| trust
    create --> trust{"Can OPA verify a test token<br/>with the public key from verification.json?"}
    trust -->|No| stop
    trust -->|Yes| clock["Start each assignment deadline<br/>180 seconds by default"]
    clock -->|Research| match("Worker model confirms grants<br/>against a fresh catalog?")
    match -->|No| skip["Skip assignment and report the gap"]
    match -->|Yes| sign
    clock -->|Text only, no capabilities| sign["Orchestrator signs one JWT per task with signing.pem<br/>Pipes JWT, public key and numeric limits to worker"]
    sign --> startup("Worker verifies identity and expiry?")
    startup -->|No| fail["Reject before opening a port"]
    startup -->|Yes| bind["Open loopback port and receive A2A task"]
    bind --> admit("Token and task hash match?<br/>Unused and within deadline?")
    admit -->|No| reject["Reject submission before inference"]
    admit -->|Yes| run["Admit once and run the task<br/>Enforce signed grants and attempt limit"]
    run -->|Completion, failure or timeout| close["Stop worker and clear replay state<br/>JWT expires at its deadline"]

    classDef deny fill:#ffefed,stroke:#b74236,color:#76231a
    class stop,skip,fail,reject deny
```

#### Signing key lifecycle

**One key pair serves many assignments.** In both local and cloud modes, agentMakita reuses the same local P-256 key pair across restarts. The keys have no automatic expiry or rotation. Each assignment gets a unique JWT that expires at its [worker deadline](#set-the-worker-lifetime).

The restart script runs [worker_identity.py](worker_identity.py) to create or validate both files in `~/.local/share/agentmakita/identity/` (mode `0700`). No manual editing is needed.

| File | Contents | How agentMakita uses it |
| --- | --- | --- |
| `signing.pem` | Private key, owner-only (`0600`) | The local orchestrator signs worker tokens with this key. Keep it secret and never load it into OPA. |
| `verification.json` | Matching public key in the `makita_worker_public_key` field | OPA loads this file at startup to verify the worker token’s signature on each lookup. The public key cannot sign tokens. |

The helper derives the public key from `signing.pem`. **`verification.json` contains no secrets or worker tokens.** For manual setup, run `python3 -B worker_identity.py` as the orchestrator user and pass the printed path to [OPA](#start-opa).

**Recovery.** If only `verification.json` is missing, rerun the helper to rebuild it from `signing.pem`. If the private key is missing and the public file remains, restore the matching private key or rotate the pair. The public file cannot reconstruct the private key.

**Manual rotation.** After stopping both services and moving the old pair out of the identity directory, [start OPA](#start-opa) with the newly generated `verification.json`. Verify that OPA trusts the new signer before restarting the orchestrator. Keep `signing.pem` private throughout.

#### Worker identity lifecycle and trust boundaries

Before launching each worker, the orchestrator signs an ES256 JWT with subject `agentmakita:worker:<run_id>:<invocation_id>`, role `worker`, both IDs, a SHA-256 digest of the task text, the selected capabilities (`caps`) and the attempt limit (`max_lookup_attempts`). Text-only tokens carry an empty list and zero attempts. Workers on the same request share a run ID and each receives a fresh invocation ID. The [configured worker lifetime](#set-the-worker-lifetime) determines the exact deadline in `expires_at_ns` even though JWT `exp` rounds up to seconds. OPA verifies the signature, issuer, audience, scope and deadline at both authorization stages.

The worker receives its JWT, public key and HTTPS response limit through a startup pipe. The JWT also travels in the loopback A2A authorization header, broker stdin and local OPA input (`worker_token`). Keep OPA input logging and tracing disabled or redact this field. The JWT stays out of model prompts, command arguments, environment variables and progress messages.

The orchestrator uses the same worker model for capability selection and execution. It skips research if the signing key is missing, a capability disappears or the model fails to confirm the planned set. If launched without the persistent signing key, the orchestrator can sign text-only tasks with a temporary key.

The [worker lifetime](#set-the-worker-lifetime) starts before capability selection. The worker verifies the signature, issuer, audience, role, IDs and deadline before reporting its port. It tracks one task and distinct lookup action IDs in memory, rejecting reused IDs and attempts beyond the signed limit. OPA independently verifies each lookup against the public key it loaded at startup. Stopping the worker clears its replay state. The JWT expires at its deadline without a separate revocation step.

Local processes running as the same user remain trusted. Run `python3 -B -m unittest discover -s tests -p test_identity.py` to exercise the flow with disposable keys.

### Open Policy Agent (OPA) policies

The local broker checks each proposed URL against [the Rego policy](policies/makita.rego) and [source catalog](policies/sources.json). Each attempt has up to [12 seconds by default](#runtime-limits) and must finish before the worker identity expires. A denial, timeout, or missing decision stops the lookup. See [Reading an OPA denial](#reading-an-opa-denial) for the two points where OPA can stop a request and [When OPA filters search results](#when-opa-filters-search-results) for what happens after a search succeeds.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 280
    rankSpacing: 32
    nodeSpacing: 28
    padding: 10
---
flowchart TD
    proposal["Worker proposes a public URL"] --> budget("Signed access and time left?<br/>Fresh action ID and attempts left?")
    budget -->|No| deny["Stop and report failure<br/>No request to the provider"]
    budget -->|Yes| first("OPA before DNS<br/>Does worker_allow approve the<br/>JWT, capability, GET and URL?")
    first -->|No or unavailable| deny
    first -->|Yes| resolve["Screen Brave terms when applicable<br/>Resolve public IPs and map countries locally"]
    resolve -->|Failed or blocked| deny
    resolve -->|Addresses and countries| second("OPA before connection<br/>Does worker_allow_destinations<br/>approve the identity, URL and<br/>every destination?")
    second -->|No or unavailable| deny
    second -->|Yes| fetch["Send HTTPS GET to an approved IP<br/>Verify TLS against the original hostname"]
    fetch --> check("Expected status, type and size?")
    check -->|No| error["Withhold body and report failure"]
    check -->|Other provider| data["Return public data to the worker"]
    check -->|Brave Search| filter["Validate JSON and filter citations<br/>Return allowed results or report why none remain"]
    data --> decide["Worker answers or proposes another URL<br/>within the signed limit"]
    filter --> decide
    deny --> decide
    error --> decide

    classDef policy fill:#e8f0ff,stroke:#37599b,color:#142c55
    classDef blocked fill:#ffefed,stroke:#b74236,color:#76231a
    class first,second policy
    class deny,error blocked
```

The first decision checks the role, capability, host, path, query and domain blocklist against the [active policy](#opa-authorization). The second repeats the identity and URL checks. The broker keeps the JWT local and adds the Brave API key only to an approved Brave request. A missing Brave key stops that request. The [response limit](#set-the-https-response-limit) defaults to 1024 KiB.

Text-only workers and the synthesizer have no lookup access. The standalone listener and one-off command use the same two policy stages under the `standalone` role without a worker JWT.

### GeoIP and search filtering

A provider's server address and the domains in its search results are different inputs. The broker uses a local GeoIP database for server addresses. For Brave Search it also checks domain names in both the query and the returned text.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 280
    rankSpacing: 32
    nodeSpacing: 28
    padding: 10
---
flowchart TD
    start["OPA approves the URL before DNS"] --> kind{"Brave Search?"}
    kind -->|Yes| query("Live country list available and<br/>decoded query free of blocked domains?")
    query -->|No| deny["Stop before contacting the provider"]
    kind -->|No| dns
    query -->|Yes| dns["Resolve the provider once<br/>Map every public IPv4 and IPv6 address locally"]
    dns --> check("OPA approves the request again<br/>and every country is known and allowed?")
    check -->|No or lookup failure| deny
    check -->|Yes| fetch["Connect using the approved addresses<br/>Validate the HTTPS response"]
    fetch -->|Other provider| pass["Return validated data"]
    fetch -->|Empty search| empty["Report no web results"]
    fetch -->|Search results| screen["Refresh list and unwrap links<br/>Drop blocked domains in URLs,<br/>titles or snippets"]
    screen -->|Policy unavailable| withhold["Withhold results"]
    screen -->|All usable results blocked| blocked["Report a policy block and counts"]
    screen -->|Some or all allowed| allow["Limit citations and report exclusions<br/>Never follow the links"]

    classDef stop fill:#ffefed,stroke:#b74236,color:#76231a
    class deny,withhold,blocked stop
```

See [outbound country blocking](#outbound-country-blocking) for the country list, filter limits and GeoIP setup. [Search diagnostics](#when-opa-filters-search-results) distinguish an empty response from a policy block.

### Cloud and local inference

The text client selects one inference mode for the whole orchestrated turn. Use `--local` on **every private turn**. The local broker can still send public terms to external providers in either mode.

```mermaid
---
config:
  sequence:
    mirrorActors: false
    actorMargin: 20
    messageMargin: 20
    width: 135
---
sequenceDiagram
    participant C as Text client
    participant O as Local orchestrator
    participant W as Local worker
    participant M as Selected models
    participant B as Local broker and OPA
    C->>O: Discover the Agent Card<br/>before sending prompt
    O-->>C: Modes, memory and named chat support
    alt Requested mode or named action unavailable
        C->>C: Stop before sending the request
    else Archive requested
        C->>O: Archive name and chat ID for this mode
        O->>O: Save a local copy without inference
        O-->>C: Confirmation or error
    else Supported prompt
        alt Cloud by default
            C->>O: Public prompt<br/>with cloud marker
            O->>O: Check cloud access<br/>and API key
            O->>O: Select allowed cloud history
            O->>M: Hosted Codex receives public context,<br/>limits and capability names
        else Explicit local mode
            C->>O: Prompt without<br/>cloud marker
            O->>O: Select allowed local history
            O->>M: LM Studio receives local context, limits,<br/>capability names and source guidance
        end
        M-->>O: Direct answer or plan
        opt Supported assignments in parallel
            O-->>C: Stream progress by default
            O->>M: For research, confirm task capabilities<br/>with the selected worker model
            O->>W: Signed task over<br/>loopback A2A
            W->>M: Task and permitted<br/>source guidance
            loop Public lookups within the signed limit
                M-->>W: Public URL
                W->>B: Local broker checks OPA before DNS<br/>and again before connecting
                B-->>W: Public data or failure
                W->>M: Lookup outcome
            end
            M-->>W: Findings
            W-->>O: Findings and<br/>local diagnostics
            O->>O: Stop workers
            O->>M: Synthesize from prompt, prior exchange,<br/>tasks, replies and gaps
            M-->>O: Combined answer without lookups
        end
        O->>O: Save locally if enabled
        O-->>C: Final answer<br/>and diagnostics
    end
```

Raw diagnostics stay local. A cloud turn can send saved **cloud** context to hosted Codex. Local and cloud conversations stay separate. See [request flows](#request-flows) for standalone and one-off paths and [model settings](#configure-the-planner-workers-and-synthesizer) for per-role overrides.

### Memory encryption

**AES-256-GCM protects saved conversations by default.** [Restart](#restart-agentmakita) checks the memory key before asking for a provider key or managing services. This key is separate from the worker signing PEM.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 280
    rankSpacing: 32
    nodeSpacing: 28
    padding: 10
---
flowchart TD
    start("Persistence and encryption enabled?")
    start -->|No| skip["Skip key setup<br/>Use stateless turns or separate plaintext files"]
    start -->|Yes| key("Check the memory key")
    key -->|Invalid or missing with encrypted chats| stop["Stop restart<br/>Restore the original key if needed"]
    key -->|Missing, no encrypted chats| ask("User confirms in a terminal?")
    ask -->|No| stop
    ask -->|Yes| create["Generate a random 256-bit key<br/>Save with owner-only access"]
    create --> legacy
    key -->|Valid, reuse| legacy("Plaintext chats to migrate?")
    legacy -->|Yes| migrate["Confirm import and ID conflicts<br/>Encrypt and verify each chat<br/>before removing its original"]
    migrate -->|Declined or failed| stop
    migrate -->|Complete| read
    legacy -->|No| read["Authenticate the saved snapshot<br/>for this mode, port and chat ID"]
    read -->|Invalid, even on reset| reject["Reject the turn and preserve the saved chat"]
    read -->|Archive active chat| seal
    read -->|Valid active chat, archive or first turn| turn["Run in a private temporary Codex home"]
    turn -->|Successful answer| seal["Encrypt with a fresh nonce<br/>Reread the key and verify"]
    seal -->|Verification failed| reject
    seal -->|Verified| save["Atomically replace the active snapshot<br/>or create a separate named archive"]

    classDef deny fill:#ffefed,stroke:#b74236,color:#76231a
    class stop,reject deny
```

Back up the key separately from the chats. Anyone with both can read saved data. A replacement key cannot recover old snapshots. [Persistent conversations](#persistent-conversations) covers file locations, permissions, migration and opting out of encryption.

### Conversation history

By default, the text client keeps one active chat per user, inference mode and orchestrator port across terminals and restarts. **Use `--new-chat "prompt"` to start over.** Without a reset, the same thread continues even after a long pause or a change of subject. The orchestrator selects a snapshot by ID. It never searches all saved chats for a similar question. Earlier messages provide context only. The orchestrator checks current policy again for each request.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 280
    rankSpacing: 32
    nodeSpacing: 28
    padding: 10
---
flowchart TD
    start("Both sides enable memory<br/>and this turn allows it?")
    start -->|No or --no-memory| once["Run statelessly or reject<br/>options that require memory"]
    start -->|Yes| id["Read or create a chat ID by<br/>mode and port for A2A metadata"]
    id --> load("Check the selected snapshot")
    load -->|Unreadable or invalid| stop["Report failure and preserve the previous chat"]
    load -->|--archive-chat| copy["Save a named copy locally<br/>Keep the active chat unchanged"]
    load -->|--resume-chat| named("Named snapshot available?")
    named -->|No| stop
    named -->|Yes| resume
    load -->|First turn or --new-chat| fresh["Start with the current prompt only"]
    load -->|Ordinary follow-up| reset("Idle, age or exchange limit reached<br/>or topic change detected?")
    reset -->|Yes| fresh
    reset -->|No| resume["Resume the exact planner thread<br/>Include the last exchange"]
    resume --> local("Local plan proposes a public lookup?")
    local -->|Yes| replan["Replan locally from the<br/>current prompt alone"] --> work
    local -->|No| work
    fresh --> work["Answer directly or delegate<br/>to fresh workers and synthesize"]
    work -->|Turn fails| stop
    work -->|Answer ready| save["Save active thread, exchange,<br/>timestamps and count<br/>Encrypt by default"]
    save --> next["Reuse this ID on the next turn<br/>in the same mode and port"]

    classDef deny fill:#ffefed,stroke:#b74236,color:#76231a
    class stop deny
```

`--new-chat` requires memory on both sides. It replaces the current chat only after a successful turn. `--no-memory` leaves the existing chat untouched. Protect the ID because anyone with the ID and access to the listener can resume the chat. See [persistent conversations](#persistent-conversations) for examples and configuration.

### Git privacy checks

**Development security starts before staging.** The offline [privacy guard](git_privacy.py) restricts publication to reviewed paths and checks for sensitive material from the working tree through outgoing history. [Repository instructions](AGENTS.md) require a local review for private data that automated rules can miss.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 280
    rankSpacing: 32
    nodeSpacing: 28
    padding: 10
---
flowchart TD
    clone["Review and install the three<br/>Git hooks in each clone"] --> edit["Edit files locally"]
    edit --> pre("Does preflight pass for edits,<br/>new files, index, identities<br/>and installed hooks?")
    pre -->|No| hold["Stop and review locally<br/>Correct the cause of the finding"]
    pre -->|Yes| files("Does every proposed path pass<br/>local review and the files scan?")
    files -->|No| hold
    files -->|Yes| stage["Stage only reviewed paths<br/>Inspect staged diff and message"]
    stage -->|Concern| hold
    stage -->|Ready to commit| index("pre-commit<br/>Full index and Git identities pass?")
    index -->|No| hold
    index -->|Yes| message("commit-msg<br/>Proposed message passes?")
    message -->|No| hold
    message -->|Yes| commit["Create the local commit<br/>Review history and intended destination"]
    commit --> push("pre-push<br/>Branch names, reachable snapshots,<br/>messages and identities pass?")
    push -->|No| hold
    push -->|Yes| allow["Allow Git to proceed with the push"]
    hold --> retry["Recheck affected files and history locally<br/>Repeat checks before retrying"]

    classDef deny fill:#ffefed,stroke:#b74236,color:#76231a
    classDef success fill:#e4f6ed,stroke:#257a51,color:#16472f
    class hold deny
    class allow success
```

Run `preflight` and `files` explicitly before staging. The three installed Git hooks run automatically at commit and push time. Optional [Codex development hooks](#codex-development-hooks) also check staging commands, run preflight after edits, run relevant tests and prompt for [README and diagram review](#readme-and-diagram-review).

#### Install and run the privacy checks

Install the privacy hooks once per clone, using a GitHub-provided noreply address and a public handle for the repository's Git identity.

```bash
git config --local user.name '<public GitHub handle>'
git config --local user.email '<GitHub noreply address>'
python3 -B git_privacy.py install
```

The installer copies the guard into Git's local hooks directory. It refuses to overwrite a different hook or install alongside a custom hook path. When updating the guard, review any existing hooks before replacing them with the new version. Keep these hooks enabled in every clone that can push.

Run the offline preflight after edits, even before staging anything. [AGENTS.md](AGENTS.md) directs Codex to run it before finishing an edit, including when the optional development hooks are disabled.

```bash
python3 -B git_privacy.py preflight
```

The check scans unstaged edits, new non-ignored files, the full Git index and the Git author and committer identities. It also verifies that `pre-commit`, `commit-msg` and `pre-push` are executable copies of the current [git_privacy.py](git_privacy.py). It leaves files, hooks and staging unchanged.

- **Unlisted path** — Review new files locally with `git status --short --untracked-files=all`. Keep private files out of Git. Add only individually reviewed public paths to `PUBLIC_PATHS`.
- **Missing hook** — Run `python3 -B git_privacy.py install` after reviewing the guard.
- **Different hook** — Updating the allowlist in the checkout leaves the installed copies unchanged. Compare each copy in Git's hooks directory with the previous trusted guard locally. Preserve customized hooks. Once you have reviewed the changes, replace only confirmed old copies with the reviewed guard, keep them executable and rerun the preflight.

The commit hook scans the index, including previously tracked and force-staged files. The commit message hook checks the message, and the push hook scans every commit reachable from each outgoing branch, including older snapshots and author and committer metadata. These checks run offline and report rule names without showing matched values. The allowed paths are listed in [git_privacy.py](git_privacy.py). Review a new path before adding it to the list.

Before staging, review the files locally for personal or confidential material and scan them with `python3 -B git_privacy.py files README.md`, substituting the exact paths you intend to stage. Git writes content into its local object database as soon as you stage it. Stage files by explicit path, then review the exact staged diff, commit message, and destination before pushing. In a trusted terminal using local inference, run `git diff --cached --no-ext-diff --no-textconv`, `python3 -B git_privacy.py index`, and `python3 -B git_privacy.py history`. Automated patterns can miss confidential prose, identifiers, and encoded or unfamiliar secrets. Keep all such material outside the checkout. Git hooks run on this clone and can be bypassed by other clients. Use GitHub's repository push protection if it is available for the repository. [GitHub push protection](https://docs.github.com/en/code-security/concepts/secret-security/push-protection)

#### Codex during privacy review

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
exclude = ["*PASSWORD*", "*PASSWD*", "*CREDENTIAL*", "CODEX_API_KEY", "OPENAI_API_KEY", "BRAVE_SEARCH_API_KEY", "SSH_AUTH_SOCK"]
```

These defaults restrict Codex shell commands and inherited shell variables. The model endpoint has its own connection, so use local inference for privacy review. Codex applies the project file in trusted checkouts and CLI overrides take precedence. [Codex configuration](https://developers.openai.com/codex/config-basic)

## Shared defaults and personal overrides

[model_defaults.toml](model_defaults.toml) ships with the repository. It sets the cloud and local models, the planner mode, the worker count and lifetime, the HTTPS response limit, [runtime limits](#runtime-limits) and service ports. Leave this file in place. Without a personal file, agentMakita reads these settings directly and creates no personal file. You still need the dependencies and access to the selected models.

**Which file does the restart script use?** `./restart_makita.sh` and the Python entry points look for `~/.config/agentmakita/config.toml` first. If that file is absent, they use the Git-ignored `config.toml` beside `makita_config.py` in this checkout. Only one file supplies overrides. Passing `--config PATH` to a Python entry point selects that file explicitly.

For example, to use Sol for cloud planning and keep all other defaults, put just this table in the selected file and restart the orchestrator. The running listener chooses the planner when it starts.

```toml
[orchestrator.planner]
mode = "cloud"
model = "gpt-6.2-sol"
```

To check the configuration from the repository root without starting a service or contacting a model provider, run the following commands.

```bash
python3 -B makita_config.py
python3 -B makita_config.py --ports
```

With the shared defaults, the second command prints `8766 8765 8181` in orchestrator, standalone and OPA order.

### Set up your personal `config.toml`

Skip this section if the defaults work for you. Otherwise, create `~/.config/agentmakita/config.toml` with only the fields you want to change. For example, this complete personal file limits the orchestrator to three workers and keeps all shared ports, modes and model IDs.

```toml
[orchestrator]
max_workers = 3
```

agentMakita reads the shared defaults first, then applies your settings field by field, including inside nested tables. Omitted settings continue to follow updates to the shared defaults. Explicit command-line options such as `--max-workers` take precedence for that run. See [Model IDs and defaults](#model-ids-and-defaults) for model overrides and the `MAKITA_LOCAL_MODEL` fallback.

To start with the [commented template](config.example.toml) instead, follow these steps.

1. From the repository root, create a private copy. This keeps any existing file intact.

   ```bash
   (
     umask 077
     dir="$HOME/.config/agentmakita"
     mkdir -p "$dir"
     if [ ! -e "$dir/config.toml" ]; then
       cp config.example.toml "$dir/config.toml"
     fi
   )
   ```

2. Open `~/.config/agentmakita/config.toml` in your editor. Uncomment only the settings you want to override, including their table headings if commented. Replace model placeholders with real IDs. Edit existing tables in place. Keep API keys out of this file.

   For example, to use the cloud planner's current model for cloud workers too, edit the existing worker table.

   ```toml
   [workers.defaults]
   cloud_model = "gpt-6.3-astra"
   ```

   With no other overrides, the cloud planner stays on Astra and the cloud synthesizer stays on Sol. Local models are unchanged. Comment out the line to inherit the shared worker default again.

3. Check the personal file explicitly from the repository root. This command reports a missing file or invalid setting.

   ```bash
   python3 -B makita_config.py --config "$HOME/.config/agentmakita/config.toml"
   ```

4. [Restart the affected listener](#restart-individual-listeners) to pick up the settings. A one-off command reads its settings each time. To use a different file, start the listener with `python3 -B orchestrator.py --config PATH`. This replaces the personal file for that process. Pass the same option to `send_a2a.py` and `smoke_a2a.py` so their port and response timeout match the listener. The client cannot change a running listener’s settings.

To return to the shared defaults, comment out the overrides in the selected file and restart affected listeners. An explicit `--config PATH` must exist and still inherits the shared defaults.

Use the tables below in your personal file. The `[cloud]` and `[local]` model tables belong only in `model_defaults.toml`.

| Table | Settings |
| --- | --- |
| `[a2a]` | `opa_port` sets the loopback OPA port for all agentMakita entry points. The default is `8181`. [`max_https_response_kib`](#set-the-https-response-limit) defaults to `1024`. |
| `[memory]` | `encryption` and [`named_conversations`](#archive-and-resume-a-conversation) default to `true`. [Automatic resets](#automatic-conversation-resets) use `inactivity_timeout_seconds`, `max_age_seconds`, `max_exchanges` and `detect_topic_changes`. |
| `[orchestrator]` | `port` defaults to `8766`. See [worker identity limits](#short-lived-worker-identities) for `min_workers`, `max_workers`, `max_lookup_capabilities`, `max_lookup_attempts` and `worker_timeout_seconds`. [`persistent_memory`](#persistent-conversations) defaults to `true`. Use `synthesizer` for local synthesis and `cloud_synthesizer` for hosted synthesis. |
| `[orchestrator.planner]` | Set `mode = "cloud"` with `model` to choose a hosted planner. A local-mode or legacy model-only table configures a local-only listener. |
| `[workers.defaults]` | `model` selects the default local worker model. `cloud_model` selects the default hosted worker model. |
| `[workers.slots."2"]` | Override `model` for local requests or `cloud_model` for cloud requests in the second slot. Use any positive slot number within `max_workers`. |
| `[standalone.default]` | `port` defaults to `8765`. Set `model` to choose the standalone model. Use `--agent NAME` to select another `[standalone.NAME]` table. |
| `[one_off]` | `model` selects the model for `run_agent.py`. |

The shared `mode = "local"` entries under `[orchestrator]`, `[workers.defaults]` and `[standalone.default]` describe the local backends. Leave them set to `local`. The `[orchestrator.planner]` mode controls whether the listener accepts cloud requests. Its default is `cloud`, which also permits `--local` requests.

Older files may contain `[a2a]` settings named `access_mode`, `web_search` or `shell_network_domains`. agentMakita ignores these fields. [OPA policy](policies/makita.rego) controls lookup permissions.

### Runtime limits

Add only the settings you need to the matching tables in your personal file. [config.example.toml](config.example.toml) lists the overrides. Use the same settings for the client and listener, especially for request size, chat names and timeouts. Restart affected listeners after editing. Workers inherit the orchestrator’s limits.

| TOML table | Settings and defaults | What they control |
| --- | --- | --- |
| `[inference]` | `planner_timeout_seconds = 180`, `synthesizer_timeout_seconds = 180` | Total planning time, including revisions, and a separate budget for combining results. |
| `[inference]` | `standalone_timeout_seconds = 180`, `one_off_timeout_seconds = 180` | Direct listener requests and `run_agent.py` respectively, including lookup attempts. |
| `[orchestrator]` | `worker_startup_timeout_seconds = 10`, `worker_stop_timeout_seconds = 3` | Wait for a worker to report its port and for it to exit. Startup also counts against the [worker lifetime](#set-the-worker-lifetime). |
| `[orchestrator]` | `max_plan_revisions = 1`, `max_worker_reply_chars = 12000` | Validation retries after the first plan and characters kept per worker reply for synthesis. |
| `[research]` | `lookup_timeout_seconds = 12`, `https_timeout_seconds = 5`, `opa_timeout_seconds = 3` | Whole lookup, HTTPS socket and local OPA call. Neither socket timeout may exceed the lookup budget. |
| `[research]` | `standalone_max_lookup_attempts = 2` | Attempts for standalone and one-off requests. Workers use the [signed identity limits](#short-lived-worker-identities). |
| `[research]` | `max_search_results = 10`, `max_stock_candidates = 10`, `max_geocoding_results = 10` | Brave results, Yahoo candidates and Open-Meteo places. Each accepts 1–10. |
| `[research]` | `max_search_title_chars = 300`, `max_search_snippet_chars = 600`, `max_stock_name_chars = 160`, `max_exchange_name_chars = 60` | Characters retained per field in broker results. |
| `[a2a]` | `max_request_kib = 64`, `max_opa_response_kib = 64` | Encoded A2A request size and OPA decision size in KiB. |
| `[a2a]` | `agent_card_timeout_seconds = 5`, `http_timeout_seconds = 10`, `request_timeout_buffer_seconds = 25` | Agent Card read, listener socket operations and extra client wait time. |
| `[memory]` | `topic_min_keyword_length = 3`, `topic_min_keywords = 2`, `topic_max_shared_keywords = 0` | Minimum characters per keyword, minimum distinct keywords per prompt and maximum overlap for a [topic change](#automatic-conversation-resets). |
| `[memory]` | `max_chat_name_length = 64` | Maximum characters in an [archive name](#archive-and-resume-a-conversation). Lowering this can prevent resuming longer names until you raise it again. |
| `[infrastructure]` | `lm_studio_port = 1234`, `lm_studio_command_timeout_seconds = 30` | Local API port (1–65535) and time for each LM Studio server start or stop command. |
| `[infrastructure]` | `service_startup_timeout_seconds = 30`, `service_probe_timeout_seconds = 2`, `service_poll_interval_seconds = 1` | Readiness window per service, probe timeout and delay between probes. Both probe settings must fit within the window. |
| `[infrastructure]` | `listener_shutdown_timeout_seconds = 10` | Wait for a directly managed listener to stop during restart. |
| `[infrastructure]` | `location_timeout_seconds = 30`, `location_poll_interval_ms = 250`, `location_process_timeout_seconds = 40` | Windows location fix, polling delay in milliseconds and PowerShell process timeout. The process timeout must exceed the fix timeout. |

Use positive integers. Zero disables plan revisions, standalone lookups or the client buffer for the corresponding setting. Zero for `topic_max_shared_keywords` requires no overlap.

The client adds its buffer to the larger of the standalone budget and the sum of planning, worker startup, one parallel worker lifetime, worker shutdown and synthesis. With the defaults this is **578 seconds**. Additional parallel workers do not multiply the wait.

### Set the HTTPS response limit

The broker accepts up to **1024 KiB (1 MiB)** per public HTTPS response by default, including Brave Search responses. To allow up to 2 MiB per response, set a positive whole number of KiB in the `[a2a]` table of `~/.config/agentmakita/config.toml`. If the table already exists, add or update just the setting.

```toml
[a2a]
max_https_response_kib = 2048
```

[Restart the affected orchestrator or standalone listener](#restart-individual-listeners) after changing this setting. Local and cloud workers inherit the orchestrator’s limit. One-off commands read the setting on each run. OPA needs no restart.

The broker checks the body size in bytes before decoding text or parsing JSON. A body exactly at the limit passes the size check. If it exceeds the limit, the broker discards the body and reports the configured limit. Larger limits can increase model input. OPA decisions and A2A requests have [independent limits](#runtime-limits) of 64 KiB each by default.

### Set the worker lifetime

Each delegated worker gets **180 seconds by default** in both cloud and local mode. The shared value lives in [model_defaults.toml](model_defaults.toml). To allow five minutes per assignment, add or update this setting in the existing `[orchestrator]` table of `~/.config/agentmakita/config.toml` and [restart the orchestrator](#restart-individual-listeners).

```toml
[orchestrator]
worker_timeout_seconds = 300
```

Use a positive whole number of seconds. Remove the override to inherit the shared value again. Each parallel assignment has its own clock. If capability selection and startup take 20 seconds, a 300-second assignment has 280 seconds left for inference and lookups. The [signed identity](#worker-identity-lifecycle-and-trust-boundaries) carries that original deadline. The worker cannot renew it.

A worker must have more than one full lookup budget remaining to start a lookup. Very short lifetimes can prevent research. The [runtime limits](#runtime-limits) default to 10 seconds for startup, 12 seconds per lookup and 180 seconds each for planning, synthesis and standalone requests.

### Model IDs and defaults

Each row shows the default ID in [model_defaults.toml](model_defaults.toml) and the matching setting in your personal file.

| Mode | Role | Shared ID | Personal override |
| --- | --- | --- | --- |
| Cloud | Planner | `gpt-6.3-astra` | `[orchestrator.planner]` with `mode = "cloud"` and `model` |
| Cloud | Worker | `gpt-6-luna` | `[workers.defaults] cloud_model` |
| Cloud | Synthesizer | `gpt-6.2-sol` | `[orchestrator] cloud_synthesizer` |
| Local | Planner | `openai/gpt-oss-20b` | `[orchestrator.planner]` with `mode = "local"` and `model` (local-only listener) |
| Local | Worker | `openai/gpt-oss-20b` | `[workers.defaults] model` |
| Local | Synthesizer | `openai/gpt-oss-20b` | `[orchestrator] synthesizer` |

- **Planner** — The listener has one optional `[orchestrator.planner]` table. A cloud-capable listener also accepts `--local` requests. Setting `mode = "local"` restricts the listener to local requests. For a different local planner on a cloud-capable listener, change `[local] planner` in the shared file if no local synthesis override is set.
- **Local synthesis** — `--synthesizer MODEL` takes precedence over `[orchestrator] synthesizer`. Either override also supplies the local planner unless an explicit local planner model is set.
- **Workers** — A slot override takes precedence over the worker default for its mode. For local workers the order is `--worker SLOT:MODEL`, saved slot, `--worker-model MODEL`, then `[workers.defaults] model`.
- **Fallbacks** — Unset local models use `MAKITA_LOCAL_MODEL` if set, then the matching role under `[local]`. Standalone and one-off commands use their own `--model` or saved `model` first, then the local synthesizer default. The dependency check uses the environment variable or `[local] synthesizer` directly.

Existing orchestrator configurations can still use `model` and `cloud_model`. The new names take precedence when both are present. The orchestrator accepts `--model` as an alias for `--synthesizer`. Standalone agents and one-off tasks continue to use `--model`.

### If a model is unavailable

When Codex reports a missing, unloaded or inaccessible model, agentMakita identifies the mode, role and model ID and points to the relevant setting. Check the diagnostics even if you received an answer. A worker can fail while other workers still return results.

1. Check the ID with the provider. For **local** inference, [start LM Studio](#start-the-lm-studio-api), load the model and run `curl --noproxy '*' -fsS http://127.0.0.1:1234/v1/models`. For **cloud** inference, check which models the project associated with the listener's `CODEX_API_KEY` can use.
2. To switch models, [edit your personal config](#set-up-your-personal-configtoml) or the listener's explicit `--config` file. Use the [setting for the affected role](#model-ids-and-defaults). For example, if cloud worker 2 failed, check `[workers.slots."2"] cloud_model` before changing `[workers.defaults] cloud_model`. Check launch flags and `MAKITA_LOCAL_MODEL` if a local model ID differs from what you expected.
3. [Restart the affected listener](#restart-individual-listeners) and retry. For a one-off command, change `[one_off] model` or pass `--model ID` and rerun it.

Availability is checked when a role runs. A direct planner answer does not test the workers or synthesizer. A connection or authentication error alone does not establish whether a model is available.

### Configure the planner, workers and synthesizer

To run a local-only listener with a separate local planner, add this table to `~/.config/agentmakita/config.toml` and substitute the exact model ID served by LM Studio.

```toml
[orchestrator.planner]
mode = "local"
model = "<LM Studio model ID>"
```

The following example sets all three cloud models for this listener. Choose model IDs available to your Codex account. If a table already exists, edit its settings in place.

```toml
[orchestrator]
cloud_synthesizer = "gpt-6.2-sol"

[orchestrator.planner]
mode = "cloud"
model = "gpt-6.3-astra"

[workers.defaults]
cloud_model = "gpt-6-luna"

# Optionally use a different model for the second assignment.
# [workers.slots."2"]
# cloud_model = "<second hosted worker model ID>"
```

For each cloud assignment, the orchestrator checks the slot's `cloud_model` first, then `[workers.defaults] cloud_model`, then `[cloud] worker` in `model_defaults.toml`. For cloud synthesis, `[orchestrator] cloud_synthesizer` overrides `[cloud] synthesizer`. Local requests ignore these settings.

Restart the orchestrator after saving either configuration. Local mode requires no API key.

### Set the Codex API key

Create a key in your OpenAI project. If you previously pasted a key into chat, committed it, or otherwise shared it, revoke it immediately and create a replacement. [OpenAI API keys](https://platform.openai.com/api-keys) · [API key safety](https://help.openai.com/en/articles/5112595-best-practices-for-api-key-safety)

For cloud mode, open two terminals in the repository root on WSL or Linux with a systemd user manager.

**Terminal 1 — Start the orchestrator and supply the API key**

```bash
source ./restart_makita.sh
```

The script checks `CODEX_API_KEY` first, then `OPENAI_API_KEY`. If either contains a nonblank key, it skips the prompt. If both are missing or blank, the script prompts with input hidden in a terminal and exits with an error in a noninteractive run. When sourced in Bash, the script exports a newly entered key as both variables. Later restarts in the same shell reuse the key. The exports last until you close that shell or run `unset CODEX_API_KEY OPENAI_API_KEY`. For a single launch, run `./restart_makita.sh`, which keeps a newly entered key scoped to that launch.

After obtaining the key, the script checks LM Studio, OPA, and both agentMakita listeners and asks before restarting running components. If this checkout’s orchestrator already owns port `8766`, confirming the restart replaces it on the same port. This works for a foreground run and for the agentMakita user service. Leave Terminal 1 open while using the foreground orchestrator.

On every launch, the script prepares or validates the orchestrator’s worker signing key and checks that OPA trusts it. It can [upgrade the original transient OPA service](#start-opa) after confirmation. The signing key is separate from the OpenAI API key and is also required for worker lookups in local mode.

**Terminal 2 — Send a public request**

```bash
python3 -B send_a2a.py 'Summarize the benefits of keeping a checklist.'
```

If you set `MAKITA_PORT` for the restart script, pass that same port to `send_a2a.py --port`. Pass `--local` to the client to keep planning, worker inference and synthesis local for an individual request. The orchestrator reads the key at startup in Terminal 1.

**If you see `Cloud planning requires CODEX_API_KEY in the orchestrator environment.`**

The listener you reached started without a key. Check that the client port matches the foreground orchestrator. Restart that orchestrator with the key, or pass `--local` to the client for a key-free request.

#### Manual foreground launch

For a manual foreground launch, start LM Studio and OPA and run `python3 -B a2a_server.py --prepare-memory` before this Bash block. Paste the key only when the hidden prompt appears and press Enter.

```bash
(
  set +x
  read -rs -p 'Enter your OpenAI API key ' CODEX_API_KEY || exit 1
  printf '\n'
  export CODEX_API_KEY
  exec python3 -B orchestrator.py
)
```

The subshell keeps the key out of shell history and limits the variable to this launch. Repeat the block when you restart the manual cloud orchestrator. Keep the key out of TOML, `.env` files, shell profiles, command arguments, Git, prompts, and A2A messages.

The orchestrator removes `CODEX_API_KEY` from its inherited environment at startup and passes it in the environment to hosted planning and synthesis calls and authenticated cloud worker processes. Each cloud worker removes the key from its environment before serving requests and supplies it only to its hosted Codex invocations. Checks reject recognizable provider credentials in cloud requests and brokered lookup URLs. Pattern checks can miss encoded or unfamiliar secrets, so use `--local` whenever the request may contain private data.

For a manual launch on the default port, you can omit `--port` from the client command.

```bash
python3 -B send_a2a.py 'Summarize the benefits of keeping a checklist.'
```

If the foreground launch reports `Address already in use`, another process owns the orchestrator port. If an agentMakita listener is already serving cloud planning, try the client command above. If you need a separate instance, add `--port 8767` to both the `orchestrator.py` launch and the `send_a2a.py` command.

The text client defaults to `--cloud` for the orchestrator. Use `--local` for sensitive or unreviewed text. The hosted planner receives the public prompt, worker capability names and any resumed cloud context. A revision also includes the previous plan and validation errors. Hosted workers receive their task, selected public source descriptions and brokered results for that task. Keep source catalog entries suitable for public use. The cloud synthesizer receives the public prompt, previous public exchange if available, assigned tasks, worker replies and evidence gaps. The orchestrator keeps raw worker errors and diagnostics local and sends a generic notice for failed workers. The cloud planner can answer directly when the request skips delegation. Public HTTPS lookups still require OPA authorization.

## Run the agentMakita orchestrator

The orchestrator starts up to five worker processes per request by default. Set `min_workers` in TOML to change the planner’s target minimum. Set `max_workers` in TOML or pass `--max-workers 2` to change the maximum. If the port is occupied, set `[orchestrator].port` in TOML or pass the same `--port` to the orchestrator and text client.

### Start the components individually

#### Prepare the LM Studio model

In LM Studio desktop, download and load a model. For headless LM Studio, run the following commands. Substitute your model if you use a different one. If the installer already downloaded the model, skip `lms get`.

```bash
lms daemon up
lms get openai/gpt-oss-20b
lms load openai/gpt-oss-20b
```

#### Start the LM Studio API

In LM Studio desktop, start the local server on the default port `1234`. If you set [`lm_studio_port`](#runtime-limits), substitute that port in all LM Studio examples. For headless LM Studio, run `lms server start --port 1234`. After the API starts, run the following command from the same shell environment as agentMakita. Copy the exact model ID from the response when configuring a model.

```bash
curl -fsS http://127.0.0.1:1234/v1/models
```

#### Start OPA

From the repository root, run the following commands in a separate terminal. Keep the terminal open while OPA runs.

```bash
opa check --strict policies
verification=$(python3 -B worker_identity.py) &&
  opa run --server --addr=127.0.0.1:8181 --authorization=basic policies "$verification"
```

Run the key helper as the orchestrator user. It creates or reuses a P-256 signing key in `~/.local/share/agentmakita/identity/signing.pem` (mode `0600`) and prints the path to `verification.json`. Pass only that public JSON file alongside the policies to OPA. Never load the identity directory or private key into OPA. See the [signing key lifecycle](#signing-key-lifecycle) for recovery and manual rotation.

**Upgrading an existing OPA service.** Run `./restart_makita.sh` from the original checkout. If the running `agentmakita-opa.service` matches the old transient launch command, the confirmation prompt lists it for recreation with the public verification file. The script preserves permanent and custom service definitions. For those services, run `python3 -B worker_identity.py`, add the printed path alongside the updated policies in the OPA command, and restart that service.

For a manual launch, check the running OPA instance from another terminal before starting agentMakita.

```bash
python3 -B worker_identity.py --check-opa 8181
```

The restart script runs this check automatically before restarting agent listeners or LM Studio. OPA must accept a short-lived identity with no capabilities, reject an untrusted signer, and deny both lookup stages for the probe. The check makes no external requests. It reports how many worker capabilities the policy offers. An empty catalog means workers are text-only. A failed check stops the restart. If you start the orchestrator manually without a signing key, it can still delegate text-only tasks.

#### Start agentMakita

For manual startup, run `python3 -B a2a_server.py --prepare-memory` from the repository root to check the key and migrate any plaintext chats. Use the same `--config PATH` as the orchestrator if you select a custom file. Then run `python3 -B orchestrator.py` in its own terminal with your saved settings. To also start the standalone listener, run `python3 -B a2a_server.py` in another terminal. Press `Ctrl+C` in the corresponding terminal to stop a foreground process.

On Linux with a systemd user manager, you can start a local-only orchestrator in the background and check its status with the following commands.

```bash
cd ~/dev/agentMakita
systemd-run --user --unit=agentmakita-orchestrator --property=Restart=on-failure --property=RestartSec=3s \
  --setenv="PATH=$PATH" "$(command -v python3)" -B "$PWD/orchestrator.py" --local
systemctl --user status agentmakita-orchestrator.service
```

The service survives terminal closure and restarts on failure while the user manager is running. Start it again after reboot. Keep [LM Studio](https://lmstudio.ai/) running for local agents.

### Restart agentMakita

On Linux with a systemd user manager, run [the restart script](restart_makita.sh) from the repository root.

```bash
./restart_makita.sh
```

Both launch modes first check the [memory encryption key](#persistent-conversations) when persistent memory and encryption are enabled. Initial key creation and migration each require a separate confirmation in an interactive terminal. A refusal stops startup. Memory setup completes before provider prompts or service changes.

The script then lists the running components it would restart and asks for confirmation. Enter `y` or `yes` to proceed. Pressing Enter, declining, or running without an interactive terminal when a restart needs confirmation cancels before any component is started or stopped. When all target components are stopped, the script starts them without asking.

The script starts the LM Studio API on the configured port (default `1234`) using `lms.exe` or `lms`, restarting it if the API is already responding. It starts stopped OPA and agentMakita services, restarts running ones, and prints which action it takes for each component. It checks the local endpoints as they come up. The next request starts fresh orchestrator workers automatically.

When a required agentMakita user unit is missing, the script creates a transient unit. On Linux and WSL it uses `ss` and `/proc` to identify existing listeners on the selected ports. If the port belongs to another application or checkout, the script exits before restarting any components.

By default, the terminal shows startup progress, command output, and errors. In cloud mode, it also shows the foreground orchestrator’s output as requests run.

Add `-debug` to print service commands and follow LM Studio server logs and the OPA and agentMakita service journals while the script runs. After OPA verifies worker trust, the script shows the live [OPA catalog](#opa-source-catalog) by agent role.

Both roles use the same OPA service. **Delegated workers** handle tasks assigned by the orchestrator and can use only the capabilities granted for each task. **Standalone agents** handle direct requests and one-off runs. When both roles have the same capabilities and sources, the script prints the list once. Source IDs appear in policy preference order. The listing does not test provider credentials.

```bash
./restart_makita.sh -debug
./restart_makita.sh --local -debug
```

With `--local`, the script stops following logs and returns once startup finishes. To keep watching the background services, run `journalctl --follow --user-unit=agentmakita-opa.service --user-unit=agentmakita-orchestrator.service --user-unit=agentmakita.service`. Substitute your OPA unit name if you set `OPA_UNIT`. For LM Studio, use `lms log stream --source server`.

The restart script reads the same shared defaults and optional personal overrides as the listeners. `OPA_PORT`, `MAKITA_PORT` and `MAKITA_STANDALONE_PORT` override the configured ports for that launch. If you manage OPA or a listener separately, make sure its startup command uses the matching port. By default, the script manages OPA as `agentmakita-opa.service` and starts it with the repository policies if the unit is absent. Set `OPA_UNIT` if you already run OPA under a different systemd user unit. If OPA is running in a terminal, stop that instance before running the script. Set `LM_STUDIO_CLI` to select a specific CLI executable, or run `./restart_makita.sh --help` for the list of overrides.

The default foreground launch, `./restart_makita.sh --cloud`, uses port `8766`. To use port `8767`, run `MAKITA_PORT=8767 ./restart_makita.sh --cloud` and pass `--port 8767` to the client. Use `./restart_makita.sh --local` to manage the background orchestrator service without an OpenAI key prompt. See [Set the Codex API key](#set-the-codex-api-key) for the key prompt and client command.

#### Restart individual listeners

Restart the listener after changing agentMakita’s code or settings. If you started agentMakita in a terminal, press `Ctrl+C` in the terminal running `orchestrator.py` and run its launch command again. For example, from the repository directory with saved settings, run `python3 -B orchestrator.py`.

If you started agentMakita with the systemd command above, restart the user service and check its status.

```bash
systemctl --user restart agentmakita-orchestrator.service
systemctl --user status agentmakita-orchestrator.service
```

If the service is missing, run the `systemd-run` command above again. To stop the service, run `systemctl --user stop agentmakita-orchestrator.service`.

If you run a standalone listener, press `Ctrl+C` in its terminal and relaunch it with `python3 -B a2a_server.py` and any current settings. The next request starts fresh orchestrator workers automatically.

## A2A client and standalone agent

`send_a2a.py` accepts quoted text or stdin. It connects to the configured orchestrator port, which defaults to `8766`. Progress goes to stderr and the answer goes to stdout. Use `--no-progress` for the answer alone or `--json` for a non-streaming response envelope.

A2A listeners bind to `127.0.0.1` and accept connections from local processes without credentials. For a custom [A2A 1.0 JSON-RPC](https://a2a-protocol.org/v1.0.0/specification/#9-json-rpc-protocol-binding) client, read the Agent Card at `http://127.0.0.1:8766/.well-known/agent-card.json`. Use `SendMessage` for a direct response or `SendStreamingMessage` for orchestrator progress and a final answer. The orchestrator handles one user request at a time.

The text client accepts either `--cloud` or `--local`. For compatibility, the cloud request still carries `"metadata": {"urn:agentmakita:public-planning": true}`. A custom A2A client that omits this field uses local models for all roles.

To run the standalone agent, start `python3 -B a2a_server.py` and send a prompt with `python3 -B send_a2a.py --port 8765 "Summarize this task."` It uses `SendMessage` with one local model. The client detects the standalone Agent Card and defaults to local inference there. Explicit `--cloud` requests are rejected.

### Persistent conversations

**Start a new conversation with `python3 -B send_a2a.py --local --new-chat "Your first prompt"`.** The next plain `--local` call continues that conversation. **Repeat `--local` on every private prompt.** Omitting it selects the separate cloud conversation on the orchestrator.

On the first memory-enabled call, `send_a2a.py` saves a random ID in `~/.local/state/agentmakita/chats/local-PORT/client` or `cloud-PORT/client`. Each subsequent call reads the same ID and sends it in A2A metadata. All terminals for that OS user share the active chat for that mode and port, even across restarts. The orchestrator opens the matching snapshot directly. It does not compare the prompt with other saved chats.

To disable memory for both modes, set the following in the existing `[orchestrator]` table of `~/.config/agentmakita/config.toml` and [restart the orchestrator](#restart-individual-listeners).

```toml
[orchestrator]
persistent_memory = false
```

The client skips reading and saving history if either side disables memory. A disabled listener also rejects chat metadata from custom clients. Saved files stay in place. Set `persistent_memory = true` or remove the override and restart to resume the saved chats. `--new-chat` requires memory on both sides.

With the default settings, try these prompts.

```bash
python3 -B send_a2a.py --local --new-chat "Draft a three-sentence invitation to a picnic."
python3 -B send_a2a.py --local "Shorten that to one sentence."
python3 -B send_a2a.py --local --no-memory "What is 12 times 9?"
python3 -B send_a2a.py --local "Translate the invitation into Spanish."
```

- `--no-memory` skips both reading and saving the chat. This also works with `--json` and `--no-progress`.
- **`--new-chat`** keeps the client ID, starts a fresh planner thread without prior context and resets the counters. It replaces the active snapshot only after a successful reply. If planning or synthesis fails, the previous conversation survives. [Archive it first](#archive-and-resume-a-conversation) if you want to come back to it.
- A local plan that proposes public lookups from saved context triggers a fresh plan using the current prompt alone. Repeat any public lookup terms needed for the follow-up. The local synthesizer can still use the previous exchange.

The planner uses `codex exec resume` with the exact saved thread ID in a temporary Codex home. The orchestrator also supplies the last prompt and final answer to the planner and synthesizer so follow-ups can refer to an answer assembled from worker results. Workers get their assignments and run in fresh sessions. Automatic [Codex Memories](https://developers.openai.com/codex/memories/) stay disabled. Older turns can be compacted as context fills up.

#### Automatic conversation resets

All automatic resets are off by default. To enable them, edit the existing `[memory]` table in `~/.config/agentmakita/config.toml` and [restart the orchestrator](#restart-individual-listeners). The running orchestrator applies its settings to both modes. Passing `--config` only to the client cannot change the listener's limits.

```toml
[memory]
inactivity_timeout_seconds = 1800
max_age_seconds = 86400
max_exchanges = 20
detect_topic_changes = true
named_conversations = true
```

| Setting | Default | What the example does |
| --- | --- | --- |
| `inactivity_timeout_seconds` | `0` | Start fresh after 30 minutes since the last successful reply. |
| `max_age_seconds` | `0` | Start fresh 24 hours after the first successful reply, even if the chat stayed active. |
| `max_exchanges` | `0` | Keep 20 successful prompt and reply pairs together. Prompt 21 starts a new chat. |
| `detect_topic_changes` | `false` | Start fresh when the local word comparison detects an unrelated prompt. |
| `named_conversations` | `true` | Allow manual archive and resume commands. Set to `false` on either side to disable them for the CLI. |

The three reset limits in this table accept nonnegative integers. Zero disables that limit. Before resuming an ordinary turn, the orchestrator checks the limits in table order. **Any one match starts a new thread.** Equality counts. Streaming progress reports the reason. No background timer deletes chats. The old snapshot remains until the new reply succeeds. Failed requests, `--no-memory` and archiving leave the count and timers unchanged. For older snapshots without counters, the orchestrator counts one exchange and uses the file modification time for both timestamps.

Topic detection compares only the previous and current user prompts locally, without an extra model call. It ignores case, short words and common English words. With the [default thresholds](#runtime-limits), each prompt needs at least two distinct keywords of three or more characters and the prompts must share none. Follow-up cues such as “that”, “it” or “continue” keep the thread. This heuristic can split related prompts with different vocabulary or miss a topic change. Use `--new-chat` for an explicit boundary.

#### Archive and resume a conversation

```bash
python3 -B send_a2a.py --local --new-chat "Draft an invitation to a picnic."
python3 -B send_a2a.py --local --archive-chat picnic
python3 -B send_a2a.py --local --new-chat "Explain lunar eclipses."
python3 -B send_a2a.py --local --resume-chat picnic "Add a rain date to the invitation."
python3 -B send_a2a.py --local "Shorten it to one sentence."
```

- `--archive-chat NAME` saves a separate copy of the last successful chat without a prompt or model call. The active chat stays in place. An empty chat or a duplicate name returns an error.
- `--resume-chat NAME "prompt"` explicitly resumes the archived thread, skipping automatic resets for that turn. On success the result becomes active with one exchange and fresh timers. The archive stays at its original point, so you can resume it again. Archive your current work under another name first if you want to keep both.
- Names are case-sensitive and scoped to the client ID, mode and port. Use ASCII letters, digits, hyphens or underscores, starting with a letter or digit. The default length is 1–64 characters. Adjust [`max_chat_name_length`](#runtime-limits) on both client and listener. Keep the `client` file and remember the names. A missing archive returns an error.
- Use one of `--new-chat`, `--no-memory`, `--archive-chat` or `--resume-chat` per call. Both sides must enable persistent memory and named conversations for archive and resume. Disabling either setting leaves saved files in place.

#### Storage and A2A metadata

**Encryption is on by default.** During the first `./restart_makita.sh` or `./restart_makita.sh --local`, enter `y` or `yes` to create a random 256-bit key at `~/.local/share/agentmakita/memory/encryption.key`. Later starts reuse it. Keep a secure backup separate from the snapshots. This key is independent of the worker signing PEM. If encrypted chats exist and the key is missing, startup stops so you can restore the original. A replacement cannot recover the chats.

The orchestrator encrypts the Codex session, prompts, plans and replies together using AES-256-GCM with a fresh nonce per save. Each `.enc` file is bound to the mode, port and chat ID. A failed authentication blocks reading or replacing that chat, even with `--new-chat`. The key directory and each `local-PORT` or `cloud-PORT` directory under `~/.local/state/agentmakita/chats/` require mode `0700`. The key, snapshots and plaintext `client` ID require mode `0600` and must belong to the current user.

**Upgrading plaintext chats.** Pause chat activity during migration. Setup asks before converting existing `.json` snapshots across all ports and modes. It decrypts and verifies each new file before removing the original. If interrupted, rerun setup. Older backups can still contain plaintext.

**To keep memory but turn off encryption**, add this override to your personal config and restart.

```toml
[memory]
encryption = false
```

This uses separate plaintext snapshots and leaves encrypted files untouched. Re-enabling encryption prompts for migration. If the same ID has two different histories, setup asks to save the plaintext history encrypted under a new random ID and keeps the existing encrypted chat active.

**What remains visible.** Processes with access to the key and snapshots can read saved conversations. The planner uses a private temporary directory for decrypted data, preferring `/dev/shm` on Linux. Cloud turns still send resumed public context to hosted Codex. Keep chat IDs, snapshots and keys private and out of Git. Snapshots grow with use. A changed Codex session format may require `--new-chat` or `--no-memory`.

When memory is enabled, the Agent Card advertises `urn:agentmakita:chat`. Custom clients can set that key in `params.metadata` to `{"id": "<32 lowercase hex characters>", "new": false}`. Generate a random ID per conversation and keep it private. Anyone who can reach the listener and knows the ID can resume that conversation. Omitting the key keeps the request stateless. Standalone listeners, one-off commands and older orchestrators remain stateless. [Restart the orchestrator](#restart-individual-listeners) after upgrading to enable memory.

Set `"new": true` for the same behavior as `--new-chat`. When the chat extension advertises `params.namedConversations = true`, you can instead add `"archive": "picnic"` or `"resume": "picnic"` to the chat object with `"new": false`. Archive requests still require a nonempty A2A text part, which the orchestrator ignores. The name travels in loopback metadata and selects a separate snapshot ID derived from the active ID and name. Archives use the same encryption and permission settings as active chats.

## Run a one-off task

Run directly from the repository with LM Studio and OPA on their local ports. The one-off command runs one local model, exits after answering and uses the `standalone` policy role.

```bash
python3 -B run_agent.py 'Fetch https://api.weather.gov/points/47.6062,-122.3321 and cite the source.'
```

The answer goes to stdout and lookup diagnostics go to stderr.

### Device location

On WSL, direct questions such as “Where am I?” or “Tell me my current location” ask the Windows location provider for a one-time reading. Enable **Location services** in Windows under **Settings → Privacy & security → Location** and allow access if Windows prompts you.

```bash
python3 -B run_agent.py 'tell me my current location'
```

`--use-current-location` is enabled by default for direct location questions. Use `--no-use-current-location` to skip the device lookup. The reading stays within that request and is available only to local inference. A prompt like “Tell me the weather at my current location” goes through the public lookup path and asks for a city and state or ZIP code. Include one in the weather prompt to proceed.

Automatic device location currently uses the Windows provider. On other platforms, find your general location separately and include the city and region or postal code in your prompt.

- **macOS** — Open Maps and click **Current Location**. If prompted, allow Maps to use Location Services in **System Settings → Privacy & Security → Location Services**. [Apple Maps guide](https://support.apple.com/guide/maps/show-your-current-location-mpsa33caac1f/mac)
- **Linux desktop** — Use the current-location button in a desktop map app such as GNOME Maps if your distribution and location provider support it. [GNOME Maps](https://apps.gnome.org/Maps/)
- **Headless Linux or other systems** — Use a city and region or postal code you know, or look up a nearby city with a local GPS tool if you have a receiver. [gpsd](https://gpsd.gitlab.io/gpsd/)

For example, run `python3 -B run_agent.py 'Tell me the current weather in Seattle, Washington.'`.

## Permissions and sensitive data

Keep credentials, private logs, personal data, and confidential material out of lookup URLs and cloud requests. Progress can show task text and findings in your terminal. agentMakita runs Codex with shell access, built-in web search, MCP, and other direct tools disabled. Use local inference for private tasks.

### OPA authorization

OPA checks each brokered request before DNS resolution and again with the resolved destination countries before connecting. By default, `makita_allow_any_domain` in [policies/sources.json](policies/sources.json) is `true`: an authorized `general_web_search` worker or standalone request can fetch a public HTTPS URL on any host. Exact catalog entries continue to authorize their own endpoints and capabilities. The any-domain rule still requires HTTPS GET, a valid worker capability where applicable, a public destination, an unblocked domain and an allowed GeoIP country. It does not make the browser follow search result links.

`makita_blocked_domains` is a domain blocklist. An entry such as `example.com` blocks both that exact host and every subdomain such as `shop.example.com`, for catalog and any-domain requests. Keep it as an array of domain names; a missing or malformed list fails closed. `makita_blocked_destination_countries` is checked independently against every resolved IP address. A request is denied if any destination country is unknown or listed. The [lookup diagram](#open-policy-agent-opa-policies) and the catalog below describe the bundled rules.

To turn off access to unlisted hosts, set `makita_allow_any_domain` to `false` and reload OPA. Requests then need an enabled, matching entry under `makita_sources`. The Brave API is a separate catalog entry: leaving `makita_sources.brave_search.enabled` true still permits Brave search while the any-domain rule is off. To disable general web search completely, turn off both settings as described in [Disable general web search](#disable-general-web-search). These policy switches apply in local and cloud inference, including standalone and one-off runs.

#### OPA source catalog

The catalog is the `makita_sources` object in [policies/sources.json](policies/sources.json). Each **source** has a unique ID and describes an allowed endpoint, its roles and the exact path and query patterns it accepts. A **capability** names the task a source can perform. For example, `yahoo_stock_quote` and `cnbc_stock_quote` are two sources for one capability, `stock_quote`. The [weights](#weighted-source-selection) put Yahoo first.

The repository ships **13 configured source entries grouped into 12 capabilities**, plus the synthetic `any_https_domain` rule when `makita_allow_any_domain` is true. When worker lookups are enabled, both cloud and local planners see the enabled worker capabilities from the running OPA instance. A worker also needs the capability in its signed assignment. Standalone and one-off runs use the `standalone` catalog. Planners and synthesizers cannot fetch URLs themselves.

The URLs below show default counts. For Brave, Yahoo symbol lookup and Open-Meteo geocoding, OPA substitutes the [configured result count](#runtime-limits) for `RESULT_COUNT` in both the advertised URL and the allowed query pattern. The broker also caps returned rows. When upgrading, reload [makita.rego](policies/makita.rego) and [sources.json](policies/sources.json) together. Later count changes take effect through the requesting process without editing OPA files.

| Capability | Permitted HTTPS GET |
| --- | --- |
| `general_web_search` | A web query API. The bundled example is [Brave Web Search](https://api-dashboard.search.brave.com/api-reference/web/search/get) at `api.search.brave.com/res/v1/web/search`. Configure a provider endpoint in the catalog; provider-specific authentication or response handling may need a broker adapter. |
| `stock_symbol_lookup` | Yahoo Finance at `query1.finance.yahoo.com/v1/finance/search?q={public_company_or_symbol}&quotesCount=10&newsCount=0&listsCount=0`. The broker returns equity candidates with their issuer names, symbols and exchanges. |
| `stock_quote` | Yahoo Finance, weight 100, at `query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1d&interval=1d`. CNBC, weight 90, at `quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols={ticker}&requestMethod=itv&exthrs=1&output=json`. |
| `place_geocoding` | Open-Meteo at `geocoding-api.open-meteo.com/v1/search` with a URL-encoded public place name, `count=10`, and `language=en`. |
| `weather_current_conditions` | Open-Meteo at `api.open-meteo.com/v1/forecast` with latitude, longitude, the configured temperature, humidity, weather code and wind speed fields, and `timezone=auto`. |
| `weather_point_metadata` | National Weather Service at `api.weather.gov/points/{latitude},{longitude}`. The response supplies the daily and hourly forecast URLs. |
| `weather_daily_forecast` | National Weather Service at `api.weather.gov/gridpoints/{office}/{x},{y}/forecast`. |
| `weather_hourly_forecast` | National Weather Service at `api.weather.gov/gridpoints/{office}/{x},{y}/forecast/hourly`. |
| `nyc_emergency_alerts_and_public_safety` | [Notify NYC](https://a858-nycnotify.nyc.gov/) recent public notices from the English-language feed listed in the [source catalog](policies/sources.json) under `notify_nyc_recent`. This short feed can include updates and cancellations. |
| `nyc_subway_service_status` | [Subway Now](https://www.subwaynow.app/) route status at `api.subwaynow.app/api/routes`. This third-party feed covers the NYC subway only. |
| `us_active_weather_alerts` | [National Weather Service](https://www.weather.gov/documentation/services-web-api) active alerts for a US point at `api.weather.gov/alerts/active?point={latitude},{longitude}`. |
| `air_quality_current_estimates` | [Open-Meteo and CAMS](https://open-meteo.com/en/docs/air-quality-api) at `air-quality-api.open-meteo.com/v1/air-quality` with latitude, longitude, `current=us_aqi,pm2_5,pm10` and `timezone=auto`. These are modeled estimates. |

For `stock_quote`, replace `{ticker}` with a single symbol in the provider’s format. OPA accepts 1–10 uppercase letters or digits followed by up to two optional suffixes. Each suffix starts with a dot or hyphen and contains 1–4 uppercase letters or digits. Examples include `AAPL`, `BRK-B` and `7203.T`. OPA checks the format. The provider determines whether the listing exists and has quote data. Supply the ticker when a company has multiple listings or share classes.

For example, when you run `python3 -B send_a2a.py 'What is the price of Amazon stock?'`, a worker first looks up Amazon by name. This two-step task needs two capabilities and two attempts. Once it confirms the issuer and listing, it can request a quote for `AMZN` from either provider. The `stock_quote` capability does not cover the public webpages `www.cnbc.com/quotes/AMZN` and `finance.yahoo.com/quote/AMZN/`. Even an approved API URL must pass the destination-country check before the broker fetches the quote.

All public HTTPS lookups go through agentMakita’s OPA broker. The A2A client sends the prompt and the planner assigns lookups to workers. A delegated worker can propose URLs within its [signed lookup budget](#short-lived-worker-identities). The standalone listener and one-off invocations retain a separate limit of two URLs per request. Text-only workers and the synthesizer receive an answer-only schema. An unexpected URL field from either role is ignored. For workers the broker requires an explicit Boolean `true` from `POST /v1/data/makita/worker_allow` before resolving the hostname and from `POST /v1/data/makita/worker_allow_destinations` before connecting. Other roles use `allow` and `allow_destinations` on the same loopback listener. A denial, malformed response, timeout, or unavailable OPA blocks the fetch. Text-only answers can still run because they make no brokered requests. Use `--opa-port PORT` or `[a2a].opa_port` if OPA uses a different loopback port.

OPA receives `run_id`, `invocation_id`, `action_id`, `role` (`worker` or `standalone`), `tool`, `method` (`GET`), `resource` (`scheme`, `host`, `path`, and `query` when present), and `expires_at_ns`. Plain URLs use `fetch_public_url`. URLs with query strings use `fetch_public_url_with_query`. agentMakita shares a run ID across stages of a request, generates a fresh action ID for each attempted lookup, and reports the ID and outcome in diagnostics. The listener and OPA endpoint assume trusted local operators.

The broker supports public HTTPS GET on port 443 and accepts text or JSON up to the [configured response limit](#set-the-https-response-limit) of 1024 KiB by default. It verifies TLS and rejects nonpublic addresses, redirects, URL credentials, and fragments. OPA denies query strings unless the matching source explicitly permits them. The decision and fetch share a 12-second deadline.

#### Reading OPA lookup diagnostics

Each `OPA action` ID identifies one lookup attempt. Read the outcome after the ID. The same worker can have a [denied request](#reading-an-opa-denial), a [filtered search](#when-opa-filters-search-results) or a successful lookup. A country-domain denial identifies the matched domain or suffix and country code. Diagnostics omit the remaining search terms, URL paths, credentials, identity tokens and response bodies.

For example, a worker assigned both stock capabilities might successfully fetch a Yahoo Finance quote. The terminal shows which capability matched that request and lists the worker’s full set of grants separately.

```text
agentMakita worker 1: OPA action <id>: public HTTPS GET succeeded. host=query1.finance.yahoo.com, capability=stock_quote, reason=OPA allowed the URL and all resolved destinations. Worker grants=stock_quote+stock_symbol_lookup.
```

After a successful fetch, the broker asks local OPA for the matching capabilities using the `approval` endpoint. If the explanation is unavailable or time is running short, the broker reports `capability=unknown` and keeps the result. Both authorization checks must still pass before the fetch.

#### Reading an OPA denial

If OPA policy stops a lookup, the worker reply and final answer flag the denial. The diagnostic tells you where it happened. In each case the broker sends no HTTPS request to the proposed destination.

| Diagnostic | Where the lookup stopped |
| --- | --- |
| `OPA denied this action.` | Before DNS resolution. Check the URL template, enabled source, role, identity and capability grant. |
| `OPA country policy denied this search because it targets a blocked country domain.` | Before DNS resolution. The broker found a blocked domain in the search terms and withheld the entire query. |
| `OPA country policy unavailable or invalid. Search request withheld.` | The broker could not verify the list before sending the search. Check that OPA has loaded the current policies. |
| `OPA denied the resolved destinations.` | After DNS resolution and before connecting. Check `reason` for a blocked or unknown destination country or a failed authorization check. |

For example, a worker with the right stock capability can still be denied if it adds an unsupported query parameter.

```text
agentMakita worker 1: OPA action <id>: OPA denied this action. host=query1.finance.yahoo.com, capability=stock_quote, reason=query does not match the endpoint template. Worker grants=stock_quote.
```

Here the worker already has the required grant. Check the source’s query template in [policies/sources.json](policies/sources.json). Other reasons include a disabled source, a missing grant, an invalid worker identity or a blocked destination country. On denial, `capability` identifies the closest catalog match. It reads `none` for an unrecognized host or `ambiguous` when several capabilities fit.

When OPA denies the request or its resolved destinations, the broker asks local OPA for a reason using the `denial` endpoint. If that explanation is unavailable, the lookup stays blocked and the broker reports `policy explanation unavailable`. The model’s follow-up receives only the action ID and a generic denial for that lookup.

For a search such as `site:temu.cn products`, the broker checks the decoded terms against OPA’s country list. The worker learns why the search stopped. Only the local diagnostic includes the matched domain and country.

```text
agentMakita worker 1: OPA action <id>: OPA country policy denied this search because it targets a blocked country domain. No request was sent to Brave Search. host=api.search.brave.com, capability=general_web_search, domain=temu.cn, country=CN (China). Worker grants=general_web_search.
```

#### When OPA filters search results

OPA can allow a request to Brave Search while its country policy blocks the results. For example, if all three usable results match blocked country domains, the worker receives no links or snippets from that search. The worker reply and final answer explain why, and the terminal shows the counts.

```text
agentMakita worker 1: OPA action <id>: OPA country policy blocked all usable results for this search. No content was returned. host=api.search.brave.com, capability=general_web_search, reason=blocked country domain, blocked=3, returned=0. Worker grants=general_web_search.
```

With one fully blocked search, the answer includes this notice even if other searches returned evidence.

> One search returned no usable content because OPA country policy blocked every result.

| Example diagnostic | What happened |
| --- | --- |
| `blocked=3, returned=0` | OPA country policy excluded all three usable results. The worker received no content from this search. |
| `blocked=2, returned=1` | The worker received one permitted result. The answer flags partial filtering. |
| `Brave Search returned no web results. Country filtering had no results to evaluate.` | Brave returned a valid search response without web matches. Try shorter public terms. |
| `Brave Search requires BRAVE_SEARCH_API_KEY or a private brave_search_api_key file.` | The broker lacks credentials. [Configure the key](#general-web-search) for the process running the lookup. |
| HTTP 401 or 403 from Brave | Check the API key and access to Web Search on the subscription. |
| `Public HTTPS response exceeded 1024 KiB.` | The response body exceeded the [HTTPS response limit](#set-the-https-response-limit). The message shows the active limit. |
| HTTP 429 from Brave | Check the plan’s rate and quota limits. Parallel workers can issue searches at the same time. |
| Unexpected HTTP status, non-JSON response, invalid JSON or missing usable citations | The broker could not extract reliable web results. Provider error bodies stay out of model inputs and diagnostics. |
| `OPA country policy unavailable or invalid. Search results withheld.` | The broker could not verify the blocklist and withheld the results. Check that OPA has loaded the current policies. |

The counts describe one search. They reveal no blocked URLs, titles or snippets and cannot establish which specific pages were excluded.

#### General web search

`general_web_search` is the capability for querying a web search API. **Brave is the bundled example, not a policy requirement:** any web query API can be used by configuring its HTTPS endpoint and request shape in the source catalog. If that API needs provider-specific credentials or returns a different response format, add the corresponding broker authentication and response handling. The bundled `brave_search` source uses a [Brave Search API key](https://brave.com/search/api/) and parses Brave Web Search results in both local and cloud mode. The planner still favors dedicated providers when they cover a task. Codex’s built-in search stays disabled.

**For all launch modes**, store the key as a single line in `~/.config/agentmakita/brave_search_api_key` outside the checkout. Use a regular file owned by the account running agentMakita with mode `0600`. The broker reads it on each search. This works with the background services started by `./restart_makita.sh --local` and the standalone listener. The following Bash example uses hidden input and refuses to overwrite an existing file.

```bash
(
  set +ax
  set -eC
  umask 077
  mkdir -p ~/.config/agentmakita
  IFS= read -rs -p 'Brave Search API key ' key
  printf '\n'
  [[ -n "$key" ]]
  printf '%s\n' "$key" > ~/.config/agentmakita/brave_search_api_key
)
```

**When you start `restart_makita.sh` interactively**, it first uses `BRAVE_API_KEY` from the environment. If that variable is unset or blank, it asks for the Brave key with terminal input hidden. It exports a prompted key to the child restart process and forwards the key to the foreground orchestrator. For a foreground orchestrator, standalone listener or one-off runner launched directly, `BRAVE_API_KEY` takes precedence over the private key file. `BRAVE_SEARCH_API_KEY` remains accepted as a compatibility alias when `BRAVE_API_KEY` is unset. Setting a key on `send_a2a.py` alone has no effect on a running server. The orchestrator passes the key only to workers granted `general_web_search`. Codex subprocesses receive no Brave key.

**Bundled Brave example: what leaves the machine.** The broker checks the query and destination with OPA and [GeoIP](#outbound-country-blocking), then sends a GET to the [Brave Web Search API](https://api-dashboard.search.brave.com/api-reference/web/search/get) with the key in the `X-Subscription-Token` header. Keep credentials, private context and personal data out of prompts and URLs. The public query can contain up to 200 UTF-8 bytes. Use `+` or `%20` between words and keep the fixed parameters in order. Each search uses one lookup attempt.

```text
https://api.search.brave.com/res/v1/web/search?q=python+documentation&result_filter=web&text_decorations=false&count=10
```

The broker reads `web.results` from JSON, [filters blocked country domains](#outbound-country-blocking) and returns up to [ten titles, links and snippets by default](#runtime-limits). Snippets may be incomplete or stale. **Result links grant no access.** The broker never follows them automatically. Reading a result page requires a matching catalog entry, a fresh OPA decision and, for a worker, the corresponding signed capability.

#### Check whether search is active

The bundled catalog enables search by default. The **running OPA instance** determines what agents can use. After upgrading, [restart agentMakita and OPA](#restart-agentmakita) to load the new code and policy together. Then inspect both live catalogs. A listing confirms policy access only. A successful lookup also requires a valid Brave key. Adjust the port if needed.

```bash
for role in worker standalone; do
  echo "$role"
  curl -fsS -H 'Content-Type: application/json' -d "{\"input\":{\"role\":\"$role\"}}" \
    http://127.0.0.1:8181/v1/data/makita/sources |
    python3 -B -c '
import json, sys
sources = json.load(sys.stdin)["result"]
for entry in sources.get("general_web_search", []):
    print(entry["url_template"])
'
done
```

Expect a URL starting with `https://api.search.brave.com/res/v1/web/search` under both `worker` and `standalone`. If either role shows a different provider or no URL despite `"enabled": true`, check that OPA loaded this checkout’s `policies` directory and that you queried the same port agentMakita uses. Then [try a public lookup](#try-a-public-lookup) and check the broker diagnostics for the outcome.

#### Disable general web search

**Disable search if you want information limited to the specific providers above.** The any-domain rule and Brave API entry are separate permissions. Setting only `makita_allow_any_domain` to `false` restricts direct fetches to configured catalog endpoints, but Brave search can still return snippets from other sites. Setting only the Brave entry to disabled stops Brave requests, but the any-domain rule still allows an authorized general-web-search assignment to fetch a supplied public HTTPS URL. Set both switches to `false` to remove general web search access.

1. In [policies/sources.json](policies/sources.json), set `"makita_allow_any_domain": false` and change `"enabled": true` to `"enabled": false` inside `makita_sources.brave_search`. Keep both fields in place. An omitted source `enabled` defaults to `true`; an omitted any-domain setting does not enable the generic rule. These switches apply to cloud and local inference, including standalone and one-off runs. Personal `config.toml` settings do not control them.
2. Run `opa check --strict policies` from the repository root. For a catalog-only edit, reload OPA with `systemctl --user restart agentmakita-opa.service` or stop the foreground process and repeat [Start OPA](#start-opa).
3. [Check both live catalogs](#check-whether-search-is-active) to confirm the change.

With the other bundled entries unchanged, verify that `general_web_search` is absent and both `stock_symbol_lookup` and `stock_quote` are present in each live catalog. You can still run the [Amazon vs Google comparison](#amazon-vs-google-stock-analysis) in either inference mode. Once OPA loads the change it also denies new search requests from workers signed before the change. To restore general web search, set `makita_allow_any_domain` and the Brave source `enabled` value to `true`, then reload OPA. To disable all public lookups, set `makita_allow_any_domain` to `false`, set `makita_sources` to `{}`, and reload OPA.

#### Weighted source selection

Under `makita_sources`, give each source a unique ID and set its lowercase `host`, anchored `path_pattern` (a regular expression), and allowed `roles`. Set its `capability` and a `path_template` with named placeholders to guide URL construction. Optional `notes` can explain prerequisites, such as getting a forecast URL from point metadata. Set a numeric `weight` to rank sources for the same capability. A source with weight `100` appears before one with weight `50`. Omitted weights default to zero, and ties are sorted by source ID.

For a source that requires a query string, set an anchored `query_pattern` that matches the entire URL-encoded query and include the query in `path_template`. OPA matches `path_pattern` against the path and `query_pattern` against the string after `?` in its original parameter order. A source without `query_pattern` permits plain paths only.

OPA groups sources by capability and sorts them by weight for the requested role. When worker lookups are enabled, [both planners](#how-the-planner-checks-lookup-access) see the full list of worker capability names. Only the local planner receives selected source descriptions. For each research assignment, the worker model independently chooses the minimum set of capabilities, including any prerequisites. The orchestrator signs only a matching set. The worker receives guidance for its signed capabilities. Standalone and one-off requests select guidance from the `standalone` catalog. OPA authorizes every URL independently of source ranking.

This weather request needs two capabilities and two lookup attempts for one worker.

```bash
python3 -B send_a2a.py 'Get the current weather for São Paulo, Brazil.'
```

The worker resolves the public place name to coordinates, then fetches modeled current conditions in the same task. Coordinates supplied in the prompt skip geocoding. Include a state, province, or country to distinguish places with the same name. Both lookups require OPA authorization and pass through the destination-country checks. Measured station observations require a source that provides them. For a text-only deployment, set `makita_sources` to an empty object. [Open-Meteo geocoding](https://open-meteo.com/en/docs/geocoding-api) · [Open-Meteo current conditions](https://open-meteo.com/en/docs)

#### Amazon vs Google stock analysis

This worked example shows how agentMakita handles a single request from planning to synthesis. Two workers fetch quotes in parallel, one for each company. The synthesizer compares the percentage changes and cites both sources.

**Symbol lookup and quotes both work with [general web search disabled](#disable-general-web-search).** To scope agents to these tasks, enable only `yahoo_stock_symbol_lookup`, `yahoo_stock_quote` and `cnbc_stock_quote` in [the catalog](policies/sources.json). If you disable symbol lookup too, supply tickers for price comparisons. After changing code and policies, [restart agentMakita and OPA](#restart-agentmakita) to load both.

This comparison needs two worker slots with at least one capability and one lookup attempt each. Google refers to Alphabet Class A (`GOOGL`) here.

```bash
python3 -B send_a2a.py 'Compare Amazon (AMZN) and Google (GOOGL) using one quote worker per ticker and no web search. Show the latest regular-session USD prices, timestamps, previous closes and sources. Which had the higher percentage change, and by how many percentage points? Flag missing data or mismatched sessions.'
```

The orchestrator asks the planner to split the lookups so both workers can run in parallel. Each worker independently confirms its capability before the orchestrator signs the assignment.

| Assignment | Signed capability | Assigned ticker |
| --- | --- | --- |
| Amazon worker | `stock_quote` | `AMZN` |
| Alphabet Class A worker | `stock_quote` | `GOOGL` |

The assignment tells each worker which ticker to look up. OPA allows a worker signed only for `stock_quote` to request any matching ticker, one per GET, on either quote endpoint. It denies general web search and other URLs. Yahoo Finance ranks first and CNBC is the fallback. Both providers remain subject to [GeoIP checks](#outbound-country-blocking). Check the progress messages for the selected capabilities and the final broker diagnostics for successful lookups.

The synthesizer uses the workers’ evidence without making another request. For each stock, the percentage change is `100 × (regular-session price / previous close − 1)`. The difference between the two changes is measured in percentage points. Compare quotes from the same trading session, show both timestamps and cite the sources. If a provider omits the data needed for a comparison or the sessions differ, report the gap and leave the comparison open.

To compare another pair, change only the prompt. The same capability and policy cover Apple and Meta.

```bash
python3 -B send_a2a.py 'Compare Apple (AAPL) and Meta (META) by percentage change since the previous close. Cite both quotes and skip web search.'
```

To include a company without supplying its ticker, use a third worker slot.

```bash
python3 -B send_a2a.py 'Compare Amazon (AMZN), Google (GOOGL) and Anthropic by percentage change since the previous close. Verify the Anthropic listing, cite each source and skip general web search.'
```

The planner lists each requested company, including companies it believes are private. The orchestrator schedules the stock lookups before background research. The Amazon and Google workers can fetch quotes immediately. The Anthropic worker uses its first GET for `stock_symbol_lookup`. It checks the issuer, exchange and share class, then uses its second GET for `stock_quote`. The broker requires the requested ticker to appear in the returned equity candidates. This uses both attempts, so there is no third request for a fallback quote.

The synthesizer gives retrieved listings and quotes priority over planner assumptions. An empty, failed or ambiguous lookup leaves the listing unverified. It does not establish that the company is private. Supply a ticker, exchange or share class to resolve ambiguity. A confirmed listing without a usable quote still leaves a gap in the price comparison.

#### Change and test a source permission

1. To use CNBC alone for quotes, set `"enabled": false` on `yahoo_stock_quote` in [policies/sources.json](policies/sources.json). Leave `cnbc_stock_quote` enabled so workers can still use `stock_quote`. This change applies to every ticker.

2. From the repository root, validate the policy and evaluate a standalone Yahoo Finance request offline. The second command prints `true` with the bundled defaults and `false` with Yahoo Finance disabled. Change the role to `synthesizer` to confirm that it returns `false` in either case.

   ```bash
   opa check --strict policies
   opa eval --format pretty --data policies 'data.makita.allow with input as {
     "role": "standalone",
     "tool": "fetch_public_url_with_query",
     "method": "GET",
     "expires_at_ns": time.now_ns() + 60000000000,
     "resource": {"scheme": "https", "host": "query1.finance.yahoo.com",
                  "path": "/v8/finance/chart/MSFT", "query": "range=1d&interval=1d"}
   }'
   ```

3. Reload your running OPA instance. For the default managed unit, run `systemctl --user restart agentmakita-opa.service`. For a foreground instance, stop it and repeat the [OPA launch command](#start-opa) from the repository root. Check which sources the live instance offers workers, then rerun your prompt. Adjust the port if you use a custom listener.

   ```bash
   curl -fsS -H 'Content-Type: application/json' -d '{"input":{"role":"worker"}}' \
     http://127.0.0.1:8181/v1/data/makita/sources
   ```

To change the authorization logic itself, edit [policies/makita.rego](policies/makita.rego). Keep the decision names used by agentMakita. With `--authorization=basic`, OPA’s [API access policy](policies/server.rego) allows `GET /health` and `POST` under `/v1/data/makita/` for `sources`, `allow`, `allow_destinations`, `search_blocked_countries`, `worker_allow`, `worker_allow_destinations`, `worker_ready`, `approval` and `denial`. The startup check uses `worker_ready` to verify the signer. That decision grants no lookup permissions. Other API requests are denied.

#### Outbound country blocking

The bundled OPA policy denies brokered HTTPS lookups if any resolved destination is in China (`CN`), Iran (`IR`), North Korea (`KP`), Russia (`RU`), Turkey (`TR`), or Ukraine (`UA`). Edit `makita_blocked_destination_countries` in [policies/sources.json](policies/sources.json) to change the list. The broker resolves the hostname once, looks up each public IPv4 and IPv6 address locally, and sends the resulting country codes to OPA as `destination_countries`. If OPA approves them all, the broker uses those same addresses for the connection and verifies TLS against the original hostname.

The country lookup uses the IP address of the provider’s server. For weather, the city in the prompt is a separate input to the weather provider.

**General web search checks country policy at three points.** Both workers and standalone lookups use the same list in local and cloud mode.

1. **Before DNS** the broker reads `search_blocked_countries` from local OPA and checks the decoded search terms. A blocked domain anywhere in the query stops the entire search. With the defaults, `temu.cn`, `site:temu.cn` and `shop.temu.cn` all trigger a [search denial](#reading-an-opa-denial). If the list is unavailable or malformed, the broker withholds the request.
2. **Before connecting** OPA checks the GeoIP countries of all Brave Search addresses. The broker does not resolve domains mentioned in search terms.
3. **Before returning results** the broker unwraps links locally and reads the live list again. It drops the entire result if its link, title or snippet contains a blocked country domain. For example, a result linking to `news.example.ir` never reaches the worker, even if the query itself contained no domain.

The broker neither resolves nor visits result links. A site on a generic domain such as `.com` can still appear regardless of where it is hosted, and articles about a blocked country can still appear. The filter applies in both local and cloud mode. Worker replies and the final answer flag full and partial blocks. [Search diagnostics](#when-opa-filters-search-results) show how many results were blocked and returned. If the list is unavailable or malformed, the broker withholds search results. [Restart agentMakita and OPA](#restart-agentmakita) after upgrading to load the new policy endpoint.

##### Set up GeoIP destination lookups

1. Install the `maxminddb` package in the Python environment that runs agentMakita. For Ubuntu’s system Python, run the following commands. For a virtual environment, install the package there and use that environment’s Python for the checks and the agent. [MaxMind DB Python reader](https://maxminddb.readthedocs.io/en/latest/)

   ```bash
   sudo apt install python3-maxminddb
   /usr/bin/python3 -B -c 'import maxminddb'
   ```

2. Download and extract a Country database in MMDB format. MaxMind GeoLite2 Country requires a MaxMind account and license key. DB-IP Country Lite is a compatible alternative available without an account. Choose the **MMDB** download, and retain the DB-IP attribution when using its data. [MaxMind GeoLite2 databases](https://dev.maxmind.com/geoip/geolite2-free-geolocation-data/) · [DB-IP Country Lite](https://db-ip.com/db/download/ip-to-country-lite)

   Extract the `.mmdb` from the MaxMind archive or use `gzip -dk` on the DB-IP `.mmdb.gz` download. For DB-IP, compare the checksum of the extracted `.mmdb` with the value on the download page. Then copy the database to the broker’s default path, replacing `Country.mmdb` with the name of the extracted file.

   ```bash
   mkdir -p ~/.local/share/agentmakita
   install -m 644 Country.mmdb ~/.local/share/agentmakita/GeoLite2-Country.mmdb
   ```

   To keep the database under a different name or directory, set `MAKITA_GEOIP_DB` to its absolute path in the agent process or service environment.

3. With LM Studio and OPA running, try a weather lookup from the repository root.

   ```bash
   /usr/bin/python3 -B run_agent.py 'Tell me the current weather in Seattle, Washington.'
   ```

A missing reader, an unreadable or invalid database, or an address with no known country blocks the lookup. If you see `GeoIP reader unavailable`, check the import with the same Python interpreter that launches the agent. If you see `GeoIP database unavailable or invalid`, check that the configured path points to the extracted MMDB file.

This policy applies to HTTPS connections made by the broker. IP geolocation reflects the resolved endpoint and can be inaccurate, particularly when a proxy or VPN is involved. Keep the local database current. [MaxMind geolocation accuracy](https://support.maxmind.com/knowledge-base/articles/maxmind-geolocation-accuracy)

## Codex development hooks

From the repository root, copy the example into your local Codex project directory.

```bash
mkdir -p .codex
cp --update=none codex-hooks.example.json .codex/hooks.json
```

If `.codex/hooks.json` already exists, merge the example's event handlers into its `hooks` object. Start a Codex session in the repository, then use `/hooks` to review and trust the commands.

The annotated listing below documents [codex-hooks.example.json](codex-hooks.example.json). Copy the example file for installation because JSON does not support comments.

```jsonc
// Set up agentMakita's Codex development checks and test reminders.
{
  // Register handlers by Codex lifecycle event.
  "hooks": {
    // Check development tool availability when a session starts or resumes.
    "SessionStart": [
      {
        // Match the startup and resume reasons for SessionStart.
        "matcher": "startup|resume",
        // List the actions to run for the matched session event.
        "hooks": [
          {
            // Execute the action as a shell command.
            "type": "command",
            // Label the development tool check in the Codex hooks browser.
            "statusMessage": "agentMakita: Check development tools",
            // Check PATH for python3, opa, and codex, and report any missing tools.
            "command": "missing=; for tool in python3 opa codex; do command -v \"$tool\" >/dev/null 2>&1 || missing=\"$missing $tool\"; done; if [ -n \"$missing\" ]; then printf '{\"systemMessage\":\"agentMakita development tools missing from PATH:%s\"}\\n' \"$missing\"; fi"
          }
        ]
      }
    ],
    // Save a baseline before Codex processes the user's prompt.
    "UserPromptSubmit": [
      {
        // List the actions to run whenever a prompt is submitted.
        "hooks": [
          {
            // Execute the action as a shell command.
            "type": "command",
            // Label the source snapshot in the Codex hooks browser.
            "statusMessage": "agentMakita: Record checkout baseline",
            // Record fingerprints of the index and working files for this turn.
            "command": "python3 -B \"$(git rev-parse --show-toplevel)/dev_hooks.py\""
          }
        ]
      }
    ],
    // Check supported shell commands before Codex runs them.
    "PreToolUse": [
      {
        // Run this handler for the Bash tool.
        "matcher": "Bash",
        // List the actions to run before a matching tool call.
        "hooks": [
          {
            // Execute the action as a shell command.
            "type": "command",
            // Label the Git staging privacy check in the Codex hooks browser.
            "statusMessage": "agentMakita: Review Git staging",
            // Run the repository script to scan explicit staging paths with the offline privacy checker.
            "command": "python3 -B \"$(git rev-parse --show-toplevel)/dev_hooks.py\""
          }
        ]
      }
    ],
    // Check for repository changes when the Codex turn ends.
    "Stop": [
      {
        // List the actions to run at the end of the turn.
        "hooks": [
          {
            // Execute the action as a shell command.
            "type": "command",
            // Label the end-of-turn checks in the Codex hooks browser.
            "statusMessage": "agentMakita: Check Git privacy, tests and README review",
            // Check privacy first, run relevant tests and prompt for documentation review.
            "command": "python3 -B \"$(git rev-parse --show-toplevel)/dev_hooks.py\"",
            // Allow up to 65 seconds for the Stop handler, including test execution and reporting.
            "timeout": 65
          }
        ]
      }
    ]
  }
}
```

When the index or working files change during a turn, the Stop hook runs the [Git privacy preflight](#git-privacy-checks). A failure sends Codex back once for local review. After a passing check, edits to Python, Rego, TOML, JSON or shell files also trigger the unit suite. Existing handlers that call `dev_hooks.py` for both `UserPromptSubmit` and `Stop` pick up this behavior automatically.

For staging, run only `git add -- path/to/file` in a dedicated shell tool call from the repository root and list each path explicitly. Run scans, diff checks, commits, and pushes in separate calls. The hook calls the same offline scan as `python3 -B git_privacy.py files`. The repository Git privacy hooks are still required for commits and pushes.

agentMakita disables Codex hooks in its inference subprocesses.

### README and diagram review

[AGENTS.md](AGENTS.md) directs Codex to use the [architecture diagrams skill](.agents/skills/agentmakita-architecture-diagrams/SKILL.md) whenever code, configuration, policy or architecture changes. Before staging or finishing, Codex checks the final behavior against the README, including examples, defaults, tables and every Mermaid diagram. It updates affected material in the same task. If everything remains accurate, it briefly explains why. This review applies even with hooks disabled or when the README has already been edited.

The optional [development hook](dev_hooks.py) compares working files with the start of the turn. If another project file changes while `README.md` stays untouched or is missing, it asks Codex to review the documentation once. This includes changes to repository instructions and skills. Ignored personal settings and staging alone do not trigger the reminder.

```mermaid
flowchart TD
    changed["Index or working files changed"] --> privacy{"Privacy preflight passed?"}
    privacy -->|No| fix["Return to Codex for local privacy review"]
    privacy -->|Yes| source{"Code, policy or configuration changed?"}
    source -->|Yes| tests["Run unit tests"] --> review
    source -->|No| review{"Another working file changed and<br/>README untouched or missing?"}
    review -->|No| report["Report check results"]
    review -->|Yes| prompt["Return results and ask Codex once<br/>to review README and Mermaid diagrams"]
    prompt --> stale{"Documentation needs changes?"}
    stale -->|Yes| update["Update affected text and diagrams<br/>Run privacy preflight again"]
    stale -->|No| explain["Explain why the documentation still matches"]
```

The hook checks file metadata. Codex verifies the meaning of the changes. For a manual review of changes made outside a Codex turn, ask Codex to use `$agentmakita-architecture-diagrams` on the relevant diff.

## Local A2A smoke test

With the orchestrator running, send a synthetic request over loopback. This test omits cloud metadata, so it uses local models even on a cloud-capable listener.

```bash
python3 -B smoke_a2a.py
```

The smoke test reads the configured orchestrator port. Use `--port PORT` for a temporary override. The smoke test requires at least two workers. It checks for successful worker replies, worker shutdown, closed worker ports, and a completed answer with both expected sums.
