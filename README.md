<!-- Describes agentMakita's architecture and shows how to configure, run, and review the agent and its policies. -->

# agentMakita

> **Disclaimer** — This is my personal exploratory work and is not associated with my employer.

**agentMakita runs independent agents in parallel and limits what each one can do.** A local [orchestrator](#workflow-and-architecture) uses Codex to plan the work, dispatches assignments over Agent2Agent (A2A), and combines the results into one answer.

## Runtime security

| Control | What agentMakita enforces |
| --- | --- |
| [Short-lived worker identities](#short-lived-worker-identities) | The orchestrator signs a token for one assignment, binding it to the task text, run, worker invocation, permitted capabilities, and deadline. The worker accepts the task once and tracks a distinct action ID for each lookup, up to two per assignment. |
| [Open Policy Agent (OPA) policies](#opa-authorization) | The broker requires approval before DNS resolution and again before connecting. OPA verifies the worker token and checks that the role and capability permit an HTTPS GET for that host, path, and query in the [source catalog](#opa-source-catalog). A denial or unavailable OPA stops the lookup. |
| [GeoIP and search filtering](#outbound-country-blocking) | The broker stops a lookup if any destination IP has an unknown or blocked country. It blocks searches that name blocked country domains before contacting Brave Search and filters returned links and snippets. The default blocklist covers China, Iran, North Korea, Russia, Turkey, and Ukraine. |
| [Cloud and local inference](#request-flows) | One mode covers planning, worker inference, and synthesis. The text client defaults to `--cloud` for the orchestrator. Send only public prompts to hosted Codex. Use `--local` for private prompts to keep inference in LM Studio. The broker and OPA run locally in both modes. |

**Local inference still allows public lookups.** [General web search](#general-web-search) is enabled in the bundled policy and requires a separate Brave Search API key. Brave receives public search terms even in local mode. Keep sensitive data out of URLs and search terms in both modes. [Disable general web search](#disable-general-web-search) to limit lookups to specific providers.

## Development and operational governance

### Models and worker limits

The [shared defaults](model_defaults.toml) let you choose a model for each role. The orchestrator runs up to **five workers in parallel** by default. Each assignment has a [180-second deadline](#set-the-worker-lifetime) that includes capability selection, startup, inference, and lookups.

| Role | Responsibility | Cloud default | Local default |
| --- | --- | --- | --- |
| Planner | Answer directly or split the request into independent assignments. | `gpt-6.3-astra` | `openai/gpt-oss-20b` |
| Worker | Complete one assignment using only its permitted lookups. | `gpt-6-luna` | `openai/gpt-oss-20b` |
| Synthesizer | Combine the evidence and explain gaps without making new lookups. | `gpt-6.2-sol` | `openai/gpt-oss-20b` |

Use [personal overrides](#configure-the-planner-workers-and-synthesizer) to select models by role or worker slot without changing the repository defaults. Choosing a model grants no extra lookup permissions. The [source catalog](#opa-source-catalog) controls which providers are available and [ranks them by weight](#weighted-source-selection).

### Git privacy and development checks

The [Git privacy checks](#git-privacy-checks) run offline. They limit publication to approved paths and scan for sensitive content. [Repository instructions](AGENTS.md) require local review for private material that automated scans can miss.

- **After edits**, `preflight` checks unstaged changes, new non-ignored files, the full index, Git identities, and all three installed privacy hooks.
- **Before staging**, `files` checks the explicit paths you plan to add. Review the exact staged diff locally before committing.
- **At commit**, `pre-commit` checks the full index and Git identities. `commit-msg` scans the proposed message.
- **Before push**, `pre-push` checks branch names and scans every commit reachable from the outgoing branches, including file snapshots, messages, and author and committer identities.

[Install the Git hooks](#git-privacy-checks) in each clone. Optional [Codex development hooks](#codex-development-hooks) also check staging commands, run the privacy preflight after edits, run relevant tests and prompt for [README and diagram review](#readme-and-diagram-review).

## Table of contents

- [Runtime security](#runtime-security)
- [Development and operational governance](#development-and-operational-governance)
  - [Models and worker limits](#models-and-worker-limits)
  - [Git privacy and development checks](#git-privacy-and-development-checks)
- [Workflow and architecture](#workflow-and-architecture)
  - [How the planner checks lookup access](#how-the-planner-checks-lookup-access)
  - [Signing key lifecycle](#signing-key-lifecycle)
  - [How a worker gets its identity](#how-a-worker-gets-its-identity)
  - [Worker identity lifecycle and trust boundaries](#worker-identity-lifecycle-and-trust-boundaries)
  - [How OPA authorizes a lookup](#how-opa-authorizes-a-lookup)
  - [Request flows](#request-flows)
- [Getting started](#getting-started)
  - [Try a public lookup](#try-a-public-lookup)
  - [Dependencies](#dependencies)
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
- [Run a one-off task](#run-a-one-off-task)
  - [Device location](#device-location)
- [Permissions and sensitive data](#permissions-and-sensitive-data)
  - [OPA authorization](#opa-authorization)
    - [OPA source catalog](#opa-source-catalog)
    - [General web search](#general-web-search)
    - [Check whether search is active](#check-whether-search-is-active)
    - [Disable general web search](#disable-general-web-search)
    - [Short-lived worker identities](#short-lived-worker-identities)
    - [Weighted source selection](#weighted-source-selection)
    - [Worked example — Amazon vs Google stock analysis](#amazon-vs-google-stock-analysis)
    - [Change and test a source permission](#change-and-test-a-source-permission)
    - [Outbound country blocking](#outbound-country-blocking)
      - [Set up GeoIP destination lookups](#set-up-geoip-destination-lookups)
- [Git privacy checks](#git-privacy-checks)
  - [Codex during privacy review](#codex-during-privacy-review)
- [Codex development hooks](#codex-development-hooks)
  - [README and diagram review](#readme-and-diagram-review)
- [Local A2A smoke test](#local-a2a-smoke-test)

## Workflow and architecture

The client, orchestrator, workers, broker and OPA run locally. Each worker gets only the capabilities needed for its assignment. A request can include both research workers and text-only workers. The [Amazon vs Google example](#amazon-vs-google-stock-analysis) shows how the orchestrator splits independent lookups across workers.

### How the planner checks lookup access

The orchestrator reads the **worker** catalog from local OPA before planning. Hosted Codex receives the public request and available capability names. With `--local`, LM Studio receives the request, the same names and relevant source guidance. Both planners describe each task with `task`, `requires_lookup` and `capabilities`. The planner can also report unsupported parts of the request in `answer`.

```mermaid
flowchart TD
client["Text client reads the orchestrator Agent Card"] --> mode{"Request mode?"}
    mode -->|"--cloud (default)"| available{"Cloud advertised?"}
    available -->|No| reject["Stop before sending the prompt"]
    available -->|Yes| marked["Send A2A request with cloud metadata"]
    mode -->|"--local"| plain["Send unmarked A2A request"]
    marked --> enabled{"Cloud configured and key present?"}
    enabled -->|No| fail["Reject cloud request"]
    enabled -->|Yes| catalog["Read enabled worker capabilities from local OPA"]
    plain --> catalog
    catalog -->|Cloud| hosted["Cloud planner via hosted Codex<br/>Public prompt and capability names"]
    catalog -->|Local| local["Local planner via LM Studio<br/>Prompt, names and selected guidance"]

    hosted --> plan{"Plan contains tasks?"}
    local --> plan
    plan -->|No| direct["Return the planner's answer"]
    plan -->|Yes| check{"All tasks fit the catalog,<br/>lookup budget and worker limit?"}
    check -->|No| retry{"First plan and a<br/>nonempty catalog?"}
    retry -->|Yes| revise["Ask the same planner to revise once<br/>Include the plan and validation errors"]
    revise -->|New plan| plan
    revise -->|Revision failed| skip
    retry -->|No| skip["Skip invalid tasks and report gaps"]
    skip --> valid{"Any supported tasks?"}
    valid -->|No| gap["Return limitations and diagnostics"]
    valid -->|Yes| delegate["Prepare supported tasks in parallel"]
    check -->|Yes| delegate
    delegate -->|Cloud| cw["Cloud worker model per slot"] --> cs["Cloud synthesizer"]
    delegate -->|Local| lw["Local worker model per slot"] --> ls["Local synthesizer"]
```

The mode stays the same through delegation and synthesis. The client refuses cloud requests on a local-only orchestrator before sending the prompt. An unmarked A2A request uses local inference throughout. An empty or unavailable catalog still permits text tasks. The orchestrator reports which condition it encountered and skips research that needs missing capabilities.

Research tasks must name one or two distinct capabilities from the catalog. Text tasks must have an empty list. Both planning attempts share a 180-second deadline, separate from the [worker lifetime](#set-the-worker-lifetime). If the revision times out or returns a malformed plan, the orchestrator keeps the supported assignments from the first plan. The broker enforces the two-request limit even when a single capability has multiple sources.

### Signing key lifecycle

The orchestrator reuses the same **P-256 signing key** across restarts in both local and cloud modes. The key has no automatic expiry or rotation. Each worker gets a fresh JWT that expires at its [worker deadline](#set-the-worker-lifetime).

The restart script runs [worker_identity.py](worker_identity.py) as the orchestrator user. For manual setup, run `python3 -B worker_identity.py` as that user. The helper keeps both files outside the repository in `~/.local/share/agentmakita/identity/`. It creates the directory with mode `0700`.

```mermaid
flowchart TD
    setup{"Which files are present?"}
    setup -->|"Neither"| generate["Generate a P-256 key<br/>Save signing.pem with mode 0600"]
    setup -->|"signing.pem exists"| validate["Check directory and key ownership,<br/>owner-only access and P-256 key"]
    setup -->|"Only verification.json"| fail["Stop setup<br/>Preserve existing files"]
    validate -->|"Invalid"| fail
    validate -->|"Valid"| publicFile{"Does verification.json<br/>match the signing key?"}
    publicFile -->|"Malformed or mismatched"| fail
    publicFile -->|"Missing"| write["Derive the public key<br/>Write verification.json"]
    generate --> write
    publicFile -->|"Yes, reuse both files"| path["Print the verification.json path"]
    write --> path
    path --> check{"Does OPA pass the trust check<br/>with the public key?"}
    check -->|"No"| blocked["Stop restart before<br/>starting agent listeners"]
    check -->|"Yes"| ready["Orchestrator signs worker JWTs<br/>OPA verifies them for lookups"]
    ready -.->|"Manual rotation"| rotate["Stop the orchestrator and OPA<br/>Set both files aside securely<br/>Repeat setup with neither file present"]

    classDef deny fill:#ffefed,stroke:#b74236,color:#76231a
    classDef success fill:#e4f6ed,stroke:#257a51,color:#16472f
    class fail,blocked deny
    class ready success
```

**Recovery.** If only `verification.json` is missing, rerun the helper to rebuild it from `signing.pem`. If the private key is missing and the public file remains, restore the matching private key or rotate the pair. The public file cannot reconstruct the private key.

**Manual rotation.** After stopping both services and moving the old pair out of the identity directory, [start OPA](#start-opa) with the newly generated `verification.json`. Verify that OPA trusts the new signer before restarting the orchestrator. Keep `signing.pem` private throughout.

### How a worker gets its identity

All A2A traffic travels over loopback. The sequence shows one supported assignment. Other assignments run in parallel. The orchestrator selects the slot's cloud or local worker model according to the request mode. It uses that model for capability selection before starting the worker process with the same model.

```mermaid
---
config:
  sequence:
    mirrorActors: false
    actorMargin: 24
    messageMargin: 18
---
sequenceDiagram
    participant C as A2A client
    participant O as Orchestrator
    participant P as Local OPA
    participant M as Worker model
    participant W as Worker
    participant B as Local broker
    participant S as Synthesizer

    Note over O,S: Cloud uses hosted Codex for both models. Local uses LM Studio.
    O->>O: Set this assignment's deadline<br/>Default lifetime 180 seconds
    alt Research task
        O->>P: Refresh worker catalog
        P-->>O: Available sources
        O->>M: Task and capability names
        M-->>O: Independently selected names
        O->>O: Require the same set as the plan
        O-->>C: Stream selected names or failure
    else Text task
        O-->>C: Stream reason for text-only assignment
    end
    opt Assignment passed checks
        O->>O: Sign a short-lived JWT
        Note over O,W: Worker role, run and invocation IDs,<br/>task hash, capabilities and deadline
        O->>W: Send JWT, public key and HTTPS response limit via startup pipe
        W->>W: Verify signature, issuer, audience,<br/>role, IDs and deadline
        W-->>O: Report loopback port after verification
        O->>W: Send A2A task with bearer JWT
        W->>W: Match bearer token, then check unused status,<br/>deadline and task hash. Admit once.
        alt Signed lookup capabilities
            W->>P: Read worker catalog
            P-->>W: Sources grouped by capability
            W->>M: Task and selected source guidance
            loop Up to two lookup attempts
                M-->>W: Proposed public URL
                W->>B: URL, JWT, action ID and response limit
                B->>P: Check URL, then destinations
                P-->>B: Authorization decisions
                B-->>W: Public data or failure
                W->>M: Brokered result or failure
            end
        else Empty capabilities
            W->>M: Task with answer-only format
        end
        M-->>W: Findings
        W-->>O: Findings and diagnostics over A2A
        O->>O: Stop worker on completion, failure or timeout
    end
    Note over O,S: After all assignments finish, keep raw diagnostics local
    O->>S: Original prompt, tasks, replies and gaps
    S-->>O: Combined answer without lookups
    O-->>C: Final answer and diagnostics
```

The orchestrator skips a research assignment if the signing key is missing, the catalog loses a required capability, or the worker model fails to confirm the planned set. A text task gets an empty capability list. Final synthesis uses the original request, worker results and reported gaps. Direct answers skip worker creation and synthesis.

### Worker identity lifecycle and trust boundaries

The **orchestrator** issues one signed identity per accepted assignment using [worker_identity.py](worker_identity.py). Workers, the broker and OPA run locally in both modes. The worker trusts the public key delivered through its startup pipe. OPA independently checks the token against the public key loaded when OPA starts.

```mermaid
flowchart TD
    subgraph host["Local machine · trusted processes"]
        keys["Key setup · worker_identity.py<br/>Create or reuse a P-256 key pair"]
        keys -->|"Private signing.pem"| issuer["Orchestrator<br/>Set deadline, confirm capabilities<br/>and sign a one-task JWT"]
        issuer -->|"Startup pipe · JWT, public key and HTTPS response limit"| boot["Worker verifies signature and claims<br/>before opening its loopback listener"]
        boot -->|"Port ready"| admit["Worker checks the A2A bearer token,<br/>deadline and task hash. Admit once."]
        issuer -->|"Loopback A2A · task and bearer JWT"| admit
        admit -->|"Signed lookup scope only"| broker["Broker receives URL, JWT, IDs and response limit<br/>Up to two actions per worker"]
        keys -->|"Public verification.json"| opa["OPA rechecks the JWT and scope<br/>before DNS and before connection"]
        broker <-->|"Local policy input and decisions"| opa
        admit -->|"Completion, failure or timeout"| stop["Orchestrator stops the worker<br/>Replay state ends on exit<br/>JWT expires at the signed deadline"]
        admit <-->|"Local mode · model inputs and replies"| local["LM Studio"]
    end
    subgraph external["External services · no worker JWT or signing key"]
        cloud["Hosted Codex"]
        site["Approved public source"]
        brave["Web query API<br/>(Brave is bundled)"]
    end
    admit <-->|"Cloud mode · public task, guidance,<br/>lookup results and model replies"| cloud
    broker <-->|"Other approved HTTPS requests and data"| site
    broker <-->|"Approved search · provider credentials<br/>Public terms and results"| brave

    classDef identity fill:#e8f0ff,stroke:#37599b,color:#142c55
    classDef outside fill:#fff4dc,stroke:#a26414,color:#613c0c
    class issuer,boot,admit,opa identity
    class cloud,site,brave outside
```

An invalid or expired startup identity prevents the worker from opening a port. A wrong bearer token, altered task or replay fails before inference. A denied lookup stops at the broker. Text-only workers skip the broker entirely. If the persistent signing key is missing, the orchestrator can sign a text-only task with a temporary key.

The [worker lifetime](#set-the-worker-lifetime) starts **before capability selection**. Signing the JWT, starting the worker and making a lookup all use the same deadline. Stopping the process closes its listener and clears its replay state. The signed token expires at its deadline and has no separate revocation step. See [short-lived worker identities](#short-lived-worker-identities) for the exact claims and logging precautions.

### How OPA authorizes a lookup

The local broker checks each proposed URL against [the Rego policy](policies/makita.rego) and [source catalog](policies/sources.json). Each attempt has up to 12 seconds and must finish before the worker identity expires. A denial, timeout, or missing decision stops the lookup. See [Reading an OPA denial](#reading-an-opa-denial) for the two points where OPA can stop a request and [When OPA filters search results](#when-opa-filters-search-results) for what happens after a search succeeds.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 390
    rankSpacing: 32
---
flowchart TD
    role{"Which role in cloud or local mode?"} -->|Text-only worker or synthesizer| answer["Answer from supplied evidence<br/>No URL field or broker call"]
    role -->|Worker with signed capabilities| worker["Model may propose a public URL"]
    worker -->|Answer without a URL| done["Return findings to the orchestrator"]
    worker -->|URL proposed| action["Check deadline and record a fresh action ID<br/>At most two attempts per invocation"]
    action -->|Expired or over limit| blocked
    action -->|"JWT, IDs, URL and deadline"| first["1. OPA before DNS<br/>worker_allow<br/>Verify JWT with the configured public key<br/>Check role, IDs, expiry and signed capability<br/>Match catalog source or enabled any-domain rule<br/>Reject explicitly blocked domains"]
    first -->|Allow Brave Search endpoint| terms["Broker checks decoded search terms<br/>against the live OPA country list"]
    terms -->|Blocked domain or unavailable list| blocked
    terms -->|Permitted| dns
    first -->|Allow other HTTPS URL| dns["Broker resolves public IP addresses<br/>and maps each to a country using local GeoIP"]
    dns -->|Resolution or GeoIP failure| blocked
    dns -->|Resolved addresses| second["2. OPA before connection<br/>worker_allow_destinations<br/>Repeat the identity and URL checks<br/>Require every country to be known and allowed"]
    second -->|Allow Brave Search| key{"Local Brave key available?"}
    key -->|No| blocked
    key -->|Yes, add Brave header| fetch
    second -->|Allow other HTTPS URL| fetch["Broker sends HTTPS GET to an approved IP<br/>The JWT stays local"]
    first -->|Deny| blocked["Stop and report failure<br/>No HTTPS request"]
    second -->|Deny| blocked
    fetch --> checks{"Expected status and content type?<br/>Body within the configured limit?<br/>Default 1024 KiB"}
    checks -->|No| error["Report failure without response body"]
    checks -->|Yes, other provider| result["Return public data to the worker"]
    checks -->|Yes, Brave Search| response{"HTTP 200 and valid web search JSON?"}
    response -->|No| error
    response -->|Yes| snippets["Filter results using the OPA country blocklist<br/>Return remaining titles, links and snippets<br/>Do not follow result links"]

    classDef policy fill:#e8f0ff,stroke:#37599b,color:#142c55,stroke-width:2px
    classDef deny fill:#ffefed,stroke:#b74236,color:#76231a
    classDef success fill:#e4f6ed,stroke:#257a51,color:#16472f
    class first,terms,second policy
    class blocked,error deny
    class result,snippets,answer success
```

The worker rejects repeated task submissions and duplicate action IDs in memory. OPA checks each request independently. The standalone listener and one-off command use the same two policy stages under the `standalone` role without a worker JWT.

### Request flows

| Step | From → To | What happens |
| --- | --- | --- |
| 1 | Terminal → Text client | You enter or pipe in a prompt. |
| 2 | Text client ↔ Orchestrator | The client checks the Agent Card and marks cloud requests. Local requests omit the marker. |
| 3 | Orchestrator ↔ OPA and planner | Read the worker catalog, use the selected mode’s planner to plan up to `max_workers` assignments and validate each one. The planner can revise once. A direct answer goes to step 8. |
| 4 | Orchestrator ↔ Workers | Set each deadline, confirm research capabilities and sign each accepted assignment. A worker verifies its identity before reporting its port. The orchestrator then sends the task, which the worker admits once. |
| 5 | Workers ↔ Codex | Workers with signed capabilities can propose URLs for the local broker. Text-only workers answer from supplied information. |
| 6 | Workers → Orchestrator | Workers return findings and diagnostics over A2A. The orchestrator stops each worker as it finishes. |
| 7 | Orchestrator ↔ Synthesizer | The cloud or local synthesizer combines the prompt, worker results and gaps. Lookups are disabled. |
| 8 | Orchestrator → Text client → Terminal | The default client streams progress, including replanning, capability selections, skipped tasks and findings. The final response carries the answer and diagnostics. |

| Other path | From → To | What happens |
| --- | --- | --- |
| Standalone A2A | Text client ↔ Standalone agent ↔ Codex | The standalone listener uses one local model without delegation. |
| One-off | Terminal ↔ One-off launcher ↔ Codex | The launcher uses one local model and exits. |
| Local inference | Codex ↔ [LM Studio](https://lmstudio.ai/) | Codex calls the configured local model. |
| Cloud inference | Codex ↔ OpenAI | The orchestrator and worker processes run locally. The planner, workers and synthesizer use hosted models. |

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

3. From the repository root, run the [restart script](restart_makita.sh) if your Linux or WSL environment has a systemd user manager and access to `lms` or `lms.exe`. It starts stopped components and asks for confirmation before restarting running ones. With the shared defaults it manages the LM Studio API on port `1234`, OPA on `8181`, the orchestrator on `8766`, and the standalone listener on `8765`.

   ```bash
   ./restart_makita.sh
   ```

   The default launch runs the orchestrator in the foreground. It checks the exported `CODEX_API_KEY` first, then `OPENAI_API_KEY`, and [prompts for a key](#set-the-codex-api-key) only if both are missing or blank. For a background launch without an OpenAI key, use `./restart_makita.sh --local` and pass `--local` to the text client. If you prefer manual foreground processes or lack a systemd user manager, [start the components individually](#start-the-components-individually). See [Restart agentMakita](#restart-agentmakita) for custom ports and existing services.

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
| `PyJWT[crypto]>=2` | Signs and verifies delegated worker identities. The installer offers `python3-jwt` and `python3-cryptography` for system Python or the PyJWT crypto extra in a virtual environment. |
| Codex CLI | Cloud and local inference through `codex exec`. The standalone CLI installation is sufficient for this workflow. [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) |
| LM Studio desktop or the headless llmster runtime | The local Responses API at `127.0.0.1:1234`. Use a downloaded model that supports structured JSON through that API. agentMakita defaults to `openai/gpt-oss-20b`. Choose a model that fits your hardware and storage. [Codex integration](https://lmstudio.ai/docs/integrations/codex) · [Headless setup](https://lmstudio.ai/docs/developer/core/headless) |
| Open Policy Agent 1.x | Evaluates the bundled Rego policies for source selection and authorizing brokered requests. It listens on `127.0.0.1:8181` by default. [OPA installation](https://www.openpolicyagent.org/docs#running-opa) |
| `maxminddb` and a Country MMDB file | Local GeoIP destination-country lookups for the OPA policy. Install `maxminddb` in the Python environment you use to run agentMakita. The installer can use the APT package for system Python or pip in an active virtual environment. It offers DB-IP Country Lite, distributed under CC BY 4.0. [Manual GeoIP setup](#set-up-geoip-destination-lookups) · [IP geolocation by DB-IP](https://db-ip.com/) |
| [Brave Search API key](#general-web-search) | Required only for general web search in either inference mode. |
| DNS and trusted CA certificates | Resolve provider hostnames and verify TLS for brokered HTTPS connections. |
| Bash, curl, GNU coreutils, tar, and gzip | Setup and downloads. Bash is needed to launch the installer. The OPA download also uses `sha256sum`. |
| Git | Clone the repository and use the privacy and Codex development hooks. [Git downloads](https://git-scm.com/downloads) |
| systemd user manager, `lms` or `lms.exe`, curl, and GNU coreutils | Optional background service and restart workflow. The restart script uses `systemctl`, `systemd-run`, and `timeout`. The `-debug` flag also requires `journalctl`. Use the foreground commands if the systemd user manager is unavailable. |
| Windows PowerShell (`powershell.exe`) via WSL interop, Windows .NET Framework `System.Device`, and Windows Location services | Optional one-off device location. These come from the Windows host. The installer checks for PowerShell on `PATH`. [Device location](#device-location) |

## Shared defaults and personal overrides

[model_defaults.toml](model_defaults.toml) ships with the repository. It sets the cloud and local models, the planner mode, the worker count and lifetime, the HTTPS response limit, and the ports for the orchestrator, standalone listener and OPA. Leave this file in place. Without a personal file, agentMakita reads these settings directly and creates no personal file. You still need the dependencies and access to the selected models.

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
| `[orchestrator]` | `port` defaults to `8766`, `max_workers` to `5` and [`worker_timeout_seconds`](#set-the-worker-lifetime) to `180`. Use `synthesizer` for local synthesis and `cloud_synthesizer` for hosted synthesis. |
| `[orchestrator.planner]` | Set `mode = "cloud"` with `model` to choose a hosted planner. A local-mode or legacy model-only table configures a local-only listener. |
| `[workers.defaults]` | `model` selects the default local worker model. `cloud_model` selects the default hosted worker model. |
| `[workers.slots."2"]` | Override `model` for local requests or `cloud_model` for cloud requests in the second slot. Use any positive slot number within `max_workers`. |
| `[standalone.default]` | `port` defaults to `8765`. Set `model` to choose the standalone model. Use `--agent NAME` to select another `[standalone.NAME]` table. |
| `[one_off]` | `model` selects the model for `run_agent.py`. |

The shared `mode = "local"` entries under `[orchestrator]`, `[workers.defaults]` and `[standalone.default]` describe the local backends. Leave them set to `local`. The `[orchestrator.planner]` mode controls whether the listener accepts cloud requests. Its default is `cloud`, which also permits `--local` requests.

Older files may contain `[a2a]` settings named `access_mode`, `web_search` or `shell_network_domains`. agentMakita ignores these fields. [OPA policy](policies/makita.rego) controls lookup permissions.

### Set the HTTPS response limit

The broker accepts up to **1024 KiB (1 MiB)** per public HTTPS response by default, including Brave Search responses. To allow up to 2 MiB per response, set a positive whole number of KiB in the `[a2a]` table of `~/.config/agentmakita/config.toml`. If the table already exists, add or update just the setting.

```toml
[a2a]
max_https_response_kib = 2048
```

[Restart the affected orchestrator or standalone listener](#restart-individual-listeners) after changing this setting. Local and cloud workers inherit the orchestrator’s limit. One-off commands read the setting on each run. OPA needs no restart.

The broker checks the body size in bytes before decoding text or parsing JSON. A body exactly at the limit passes the size check. If it exceeds the limit, the broker discards the body and reports the configured limit. Larger limits can increase model input. The separate 64 KiB limits for OPA decisions and A2A requests stay unchanged.

### Set the worker lifetime

Each delegated worker gets **180 seconds by default** in both cloud and local mode. The shared value lives in [model_defaults.toml](model_defaults.toml). To allow five minutes per assignment, add or update this setting in the existing `[orchestrator]` table of `~/.config/agentmakita/config.toml` and [restart the orchestrator](#restart-individual-listeners).

```toml
[orchestrator]
worker_timeout_seconds = 300
```

Use a positive whole number of seconds. Remove the override to inherit the shared value again. Each parallel assignment has its own clock. If capability selection and startup take 20 seconds, a 300-second assignment has 280 seconds left for inference and lookups. The [signed identity](#worker-identity-lifecycle-and-trust-boundaries) carries that original deadline. The worker cannot renew it.

Startup still has a 10-second limit. A worker needs more than 12 seconds remaining to start a lookup, and each lookup gets at most 12 seconds. Very short lifetimes can prevent research. The planner, synthesizer and standalone listener keep their separate 180-second inference limits.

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

For a manual foreground launch, start LM Studio and OPA first, then run this Bash block. Paste the key only when the hidden prompt appears and press Enter.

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

The text client defaults to `--cloud` for the orchestrator. Use `--local` for sensitive or unreviewed text. The hosted planner receives the public prompt and worker capability names. A revision also includes the previous plan and validation errors. Hosted workers receive their task, selected public source descriptions and brokered results for that task. Keep source catalog entries suitable for public use. The cloud synthesizer receives the public prompt, assigned tasks, worker replies and evidence gaps. The orchestrator keeps raw worker errors and diagnostics local and sends a generic notice for failed workers. The cloud planner can answer directly when the request skips delegation. Public HTTPS lookups still require OPA authorization.

## Run the agentMakita orchestrator

The orchestrator starts up to five worker processes per request by default. Set `max_workers` in TOML or pass `--max-workers 2` to change the limit. If the port is occupied, set `[orchestrator].port` in TOML or pass the same `--port` to the orchestrator and text client.

### Start the components individually

#### Prepare the LM Studio model

In LM Studio desktop, download and load a model. For headless LM Studio, run the following commands. Substitute your model if you use a different one. If the installer already downloaded the model, skip `lms get`.

```bash
lms daemon up
lms get openai/gpt-oss-20b
lms load openai/gpt-oss-20b
```

#### Start the LM Studio API

In LM Studio desktop, start the local server on port `1234`. For headless LM Studio, run `lms server start --port 1234`. After the API starts, run the following command from the same shell environment as agentMakita. Copy the exact model ID from the response when configuring a model.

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

From the repository root, run `python3 -B orchestrator.py` in its own terminal with your saved settings. To also start the standalone listener, run `python3 -B a2a_server.py` in another terminal. Press `Ctrl+C` in the corresponding terminal to stop a foreground process.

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

The script lists the running components it would restart and asks for confirmation. Enter `y` or `yes` to proceed. Pressing Enter, declining, or running without an interactive terminal when a restart needs confirmation cancels before any component is started or stopped. When all target components are stopped, the script starts them without asking.

The script starts the LM Studio API on port `1234` using `lms.exe` or `lms`, restarting it if the API is already responding. It starts stopped OPA and agentMakita services, restarts running ones, and prints which action it takes for each component. It checks the local endpoints as they come up. The next request starts fresh orchestrator workers automatically.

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

The default foreground launch, `./restart_makita.sh --cloud`, uses port `8766`. To use port `8767`, run `MAKITA_PORT=8767 ./restart_makita.sh --cloud` and pass `--port 8767` to the client. Use `./restart_makita.sh --local` to manage the background orchestrator service without a key prompt. See [Set the Codex API key](#set-the-codex-api-key) for the key prompt and client command.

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

`makita_blocked_domains` is a domain blocklist. An entry such as `example.com` blocks both that exact host and every subdomain such as `shop.example.com`, for catalog and any-domain requests. Keep it as an array of domain names; a missing or malformed list fails closed. `makita_blocked_destination_countries` is checked independently against every resolved IP address. A request is denied if any destination country is unknown or listed. The [lookup diagram](#how-opa-authorizes-a-lookup) and the catalog below describe the bundled rules.

To turn off access to unlisted hosts, set `makita_allow_any_domain` to `false` and reload OPA. Requests then need an enabled, matching entry under `makita_sources`. The Brave API is a separate catalog entry: leaving `makita_sources.brave_search.enabled` true still permits Brave search while the any-domain rule is off. To disable general web search completely, turn off both settings as described in [Disable general web search](#disable-general-web-search). These policy switches apply in local and cloud inference, including standalone and one-off runs.

#### OPA source catalog

The catalog is the `makita_sources` object in [policies/sources.json](policies/sources.json). Each **source** has a unique ID and describes an allowed endpoint, its roles and the exact path and query patterns it accepts. A **capability** names the task a source can perform. For example, `yahoo_stock_quote` and `cnbc_stock_quote` are two sources for one capability, `stock_quote`. The [weights](#weighted-source-selection) put Yahoo first.

The repository ships **13 configured source entries grouped into 12 capabilities**, plus the synthetic `any_https_domain` rule when `makita_allow_any_domain` is true. Both cloud and local planners see the enabled worker capabilities from the running OPA instance. A worker also needs the capability in its signed assignment. Standalone and one-off runs use the `standalone` catalog. Planners and synthesizers cannot fetch URLs themselves.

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

For example, when you run `python3 -B send_a2a.py 'What is the price of Amazon stock?'`, a worker first looks up Amazon by name. Once it confirms the issuer and listing, it can request a quote for `AMZN` from either provider. The public webpages `www.cnbc.com/quotes/AMZN` and `finance.yahoo.com/quote/AMZN/` fail the source check because their hosts and paths have no matching entry. Even an approved API URL must pass the destination-country check before the broker fetches the quote.

All public HTTPS lookups go through agentMakita’s OPA broker. The A2A client sends the prompt and the planner assigns lookups to workers. A worker with signed lookup capabilities, standalone listener or one-off invocation can propose up to two distinct URLs. Text-only workers and the synthesizer receive an answer-only schema. An unexpected URL field from either role is ignored. For workers the broker requires an explicit Boolean `true` from `POST /v1/data/makita/worker_allow` before resolving the hostname and from `POST /v1/data/makita/worker_allow_destinations` before connecting. Other roles use `allow` and `allow_destinations` on the same loopback listener. A denial, malformed response, timeout, or unavailable OPA blocks the fetch. Text-only answers can still run because they make no brokered requests. Use `--opa-port PORT` or `[a2a].opa_port` if OPA uses a different loopback port.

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

**Bundled Brave example: what leaves the machine.** The broker checks the query and destination with OPA and [GeoIP](#outbound-country-blocking), then sends a GET to the [Brave Web Search API](https://api-dashboard.search.brave.com/api-reference/web/search/get) with the key in the `X-Subscription-Token` header. Keep credentials, private context and personal data out of prompts and URLs. The public query can contain up to 200 UTF-8 bytes. Use `+` or `%20` between words and keep the fixed parameters in order. Each search uses one of the worker’s two lookup attempts.

```text
https://api.search.brave.com/res/v1/web/search?q=python+documentation&result_filter=web&text_decorations=false&count=10
```

The broker reads `web.results` from JSON, [filters blocked country domains](#outbound-country-blocking) and returns up to ten titles, links and snippets. Snippets may be incomplete or stale. **Result links grant no access.** The broker never follows them automatically. Reading a result page requires a matching catalog entry, a fresh OPA decision and, for a worker, the corresponding signed capability.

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

#### Short-lived worker identities

Before launching each worker, the orchestrator signs an ES256 JWT with subject `agentmakita:worker:<run_id>:<invocation_id>`, role `worker`, both IDs, a SHA-256 digest of the task text and the selected capabilities (`caps`). Workers on the same request share a run ID and each receives a fresh invocation ID. The [configured worker lifetime](#set-the-worker-lifetime) determines the exact deadline in `expires_at_ns` even though JWT `exp` rounds up to seconds. OPA verifies the signature, issuer, audience, scope and deadline at both authorization stages.

The worker receives its JWT, public key and HTTPS response limit through a startup pipe. The JWT also travels in the loopback A2A authorization header, broker stdin and local OPA input (`worker_token`). Keep OPA input logging and tracing disabled or redact this field. The JWT stays out of model prompts, command arguments, environment variables and progress messages.

Each worker admits its assigned task once and tracks up to two distinct action IDs in memory for that invocation. The orchestrator terminates the worker on completion. Replay tracking covers the worker process. OPA decisions are stateless, and local processes running as the same user remain trusted. Run `python3 -B -m unittest discover -s tests -p test_identity.py` to exercise the flow with disposable keys.

#### Weighted source selection

Under `makita_sources`, give each source a unique ID and set its lowercase `host`, anchored `path_pattern` (a regular expression), and allowed `roles`. Set its `capability` and a `path_template` with named placeholders to guide URL construction. Optional `notes` can explain prerequisites, such as getting a forecast URL from point metadata. Set a numeric `weight` to rank sources for the same capability. A source with weight `100` appears before one with weight `50`. Omitted weights default to zero, and ties are sorted by source ID.

For a source that requires a query string, set an anchored `query_pattern` that matches the entire URL-encoded query and include the query in `path_template`. OPA matches `path_pattern` against the path and `query_pattern` against the string after `?` in its original parameter order. A source without `query_pattern` permits plain paths only.

OPA groups sources by capability and sorts them by weight for the requested role. [Both planners](#how-the-planner-checks-lookup-access) see the full list of worker capability names. Only the local planner receives selected source descriptions. For each research assignment, the worker model independently chooses the minimum set of capabilities, including any prerequisites. The orchestrator signs only a matching set. The worker receives guidance for its signed capabilities. Standalone and one-off requests select guidance from the `standalone` catalog. OPA authorizes every URL independently of source ranking.

For a lookup that uses two capabilities, try a weather request with a public place name.

```bash
python3 -B send_a2a.py 'Get the current weather for São Paulo, Brazil.'
```

The worker resolves the public place name to coordinates, then fetches modeled current conditions in the same task. Coordinates supplied in the prompt skip geocoding. Include a state, province, or country to distinguish places with the same name. Both lookups require OPA authorization and pass through the destination-country checks. Measured station observations require a source that provides them. For a text-only deployment, set `makita_sources` to an empty object. [Open-Meteo geocoding](https://open-meteo.com/en/docs/geocoding-api) · [Open-Meteo current conditions](https://open-meteo.com/en/docs)

#### Amazon vs Google stock analysis

This worked example shows how agentMakita handles a single request from planning to synthesis. Two workers fetch quotes in parallel, one for each company. The synthesizer compares the percentage changes and cites both sources.

**Symbol lookup and quotes both work with [general web search disabled](#disable-general-web-search).** To scope agents to these tasks, enable only `yahoo_stock_symbol_lookup`, `yahoo_stock_quote` and `cnbc_stock_quote` in [the catalog](policies/sources.json). If you disable symbol lookup too, supply tickers for price comparisons. After changing code and policies, [restart agentMakita and OPA](#restart-agentmakita) to load both.

With at least two worker slots, try this request. Google refers to Alphabet Class A (`GOOGL`) here.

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

## Git privacy checks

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
exclude = ["*PASSWORD*", "*PASSWD*", "*CREDENTIAL*", "CODEX_API_KEY", "OPENAI_API_KEY", "BRAVE_SEARCH_API_KEY", "SSH_AUTH_SOCK"]
```

These defaults restrict Codex shell commands and inherited shell variables. The model endpoint has its own connection, so use local inference for privacy review. Codex applies the project file in trusted checkouts and CLI overrides take precedence. [Codex configuration](https://developers.openai.com/codex/config-basic)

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
