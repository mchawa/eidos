---
type: tech/security
id: SEC-EIDOS
title: "Eidos Security Scope & Proportional Threat Model"
status: active
version: "1.0.0"

operating_envelope:
  deployment_model:
    - local-cli
    - devcontainer
    - ci-runner
    - static-portal
  privilege_model: "Single local OS developer or CI runner user with full repository read/write access; Eidos runs unprivileged with zero setuid/daemon privilege escalation."
  multi_tenant: false
  network_exposure: loopback-only

trusted:
  - id: TRUST-DEVELOPER-WORKSTATION
    subject: "Local developer workstation, OS user, and repository checkout"
    precondition: "Single-user local development where repository code, builds, and tests already execute under the same OS user; invalidated if Eidos runs as a multi-tenant service or elevated/setuid binary."
    scope:
      - SYS-EIDOS
  - id: TRUST-SAME-USER-PROCESSES
    subject: "Concurrent OS processes running under the same local user UID"
    precondition: "OS process and filesystem isolation boundaries match the invoking developer or CI runner UID; invalidated if Eidos manages shared multi-user directories or crosses OS privilege boundaries."
    scope:
      - CNT-EIDOS-CORE
      - CNT-EIDOS-INDEX
      - CNT-EIDOS-VCS
  - id: TRUST-HOST-ENVIRONMENT
    subject: "Local shell environment ($PWD, PATH, OS mount symlinks such as /var -> /private/var, and Dev Container bind mounts)"
    precondition: "Caller controls their local shell and host mount topology outside repo_root; invalidated if untrusted remote callers inject shell state or host paths outside repository containment."
    scope:
      - CMP-PROJECT-RESOLVER
      - CMP-REPO-CONFIG
  - id: TRUST-CONTAINER-ORCHESTRATOR
    subject: "Outer container runtime, Dev Container host, or CI runner sandbox orchestrating isolated workspaces"
    precondition: "Host/container sandboxing, read-only mounts, and environment secret scoping are enforced by the outer runner or orchestrator (e.g., GitHub Actions runner or containerized agent sandbox); invalidated if Eidos itself assumes multi-tenant sandbox responsibility."
    scope:
      - SYS-EIDOS

trust_boundaries:
  - id: TB-FORK-PR-CI-INPUTS
    title: "Untrusted Fork PR Repository Inputs in Read-Only / Lint CI"
    untrusted_inputs:
      - "Fork PR Markdown specs (eidos/**/*.md), YAML frontmatter, and embedded Mermaid fences"
      - "Fork PR repository symlinks, custom path arguments, and modified eidos/eidos.yaml configs"
      - "PR Git branch/tag ref names and commit diff paths supplied to CI drift gates"
    targets:
      - CNT-EIDOS-CORE
      - CNT-EIDOS-VCS
      - CNT-EIDOS-INDEX
    controls: "Enforce fail-closed repository-root path and symlink containment via WorkspaceContext and validate_contained_path (CMP-PROJECT-RESOLVER), safe YAML parsing via fastyaml-rs safe_load_yaml, linear-time CommonMark/code-span scanning (markdown_blocks.py), strict JSON Schema + Markdown dialect validation, QuickJS sandboxed Mermaid syntax validation, and Git argument-injection defense (--end-of-options plus rejecting leading '-' refs in CMP-GIT-DIFF-INSPECTOR)."
    policies:
      - POL-GIT-SOURCE-OF-TRUTH
    invariants:
      - INV-SPEC-VALIDATION
      - INV-WORKSPACE-CONTEXT-BOUNDARY
      - INV-MARKDOWN-LINEAR-TIME-SCANNING
      - INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY
  - id: TB-PORTAL-LOCALHOST-HTTP
    title: "Browser-to-Localhost HTTP & SSE Isolation (eidos portal serve)"
    untrusted_inputs:
      - "Cross-origin browser HTTP requests, DNS-rebinding Host headers, and Origin/Sec-Fetch-Site probes"
      - "Query parameters and static asset path lookups targeting the loopback HTTP/SSE server"
    targets:
      - CMP-PORTAL-SERVER
      - CTR-EIDOS-PORTAL
    controls: "Bind strictly to loopback (127.0.0.1 by default), enforce strict Host, Origin, and Sec-Fetch-Site request validation, emit Cross-Origin-Resource-Policy: same-origin, X-Frame-Options: DENY, and X-Content-Type-Options: nosniff, omit wildcard CORS headers, and enforce contained path lookup for portal assets."
    invariants:
      - INV-PORTAL-XSS-AND-SERVER-ISOLATION
  - id: TB-STATIC-PORTAL-XSS
    title: "Published Static Portal Rendering & Shared-Origin XSS Hygiene (eidos portal build)"
    untrusted_inputs:
      - "Repository specification Markdown bodies, YAML metadata strings, embedded Mermaid diagram blocks, and W3C design token manifests rendered into published static HTML/JSON bundles"
    targets:
      - CMP-PORTAL-BUILDER
      - CMP-PORTAL-ASSETS
      - CMP-PORTAL-GENERATOR
    controls: "Render Markdown via markdown-it with html: false, sanitize rendered HTML with DOMPurify (SANITIZE_DOM: true, FORBID_TAGS, idprefix: 'spec-'), mount Mermaid v12 diagrams under securityLevel 'strict' via native secure keys and dompurifyConfig post-DOMPurify, escape embedded HTML/JSON script delimiters (\\u003c!--, <\\/), reject tokens.manifest paths escaping repo_root, and route all static build writes through symlink-safe safe_fs."
    invariants:
      - INV-PORTAL-XSS-AND-SERVER-ISOLATION
      - INV-PORTAL-DOCUMENT-MERMAID-RENDERING
      - INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ
  - id: TB-SUPPLY-CHAIN-RELEASE
    title: "Package Distribution, CI Workflows, Agent Skills & Dev Container Supply Chain"
    untrusted_inputs:
      - "Third-party GitHub Actions, PyPI/npm build dependencies, Harrier ONNX model artifacts, and Dev Container feature installation inputs"
    targets:
      - CNT-EIDOS-PLUGIN
      - CNT-EIDOS-CORE
    controls: "Maintain zero runtime LLM/network call dependencies (POL-ZERO-AI-CALL-DEPENDENCY), pin GitHub Actions and Dependabot updates with least-privilege workflow permissions, verify SHA-256 and Content-Length manifests for opt-in Harrier ONNX downloads, validate Dev Container Feature scripts without unverified remote script piping, and enforce agentskills.io + symlink containment across bundled skills and onboarding assets."
    policies:
      - POL-ZERO-AI-CALL-DEPENDENCY
    invariants:
      - INV-DEVCONTAINER-FEATURE-CONFORMANCE

out_of_scope:
  - id: OOS-SAME-USER-TOCTOU
    threat: "Local concurrent same-user filesystem TOCTOU races (e.g., racing safe_rmtree via dir_fd/O_NOFOLLOW/samestat/st_dev choreography or swapping eidos/.cache/index.db / -wal / -shm / .lock inodes mid-process)"
    reason: "Under privilege equivalence, a malicious local process already executing as the same OS user possesses full read/write/exec control over the workspace and user session; kernel-grade TOCTOU races yield zero privilege escalation while adding brittle platform-specific complexity."
    delegated_to: "Host OS user/UID filesystem permissions and kernel process isolation"
  - id: OOS-SHELL-PWD-SMUGGLING
    threat: "Adversarial shell-state / $PWD symlink smuggling heuristics or policing host symlinks outside the repository root"
    reason: "The invoking local developer or CI runner controls their shell environment and host mount topology; simple repository-root containment (resolved.is_relative_to(repo_root.resolve())) natively tolerates legitimate OS mount symlinks (/var -> /private/var, Dev Container bind mounts) without ambient-stop heuristics."
    delegated_to: "Local developer shell environment and host OS / Dev Container mount configuration"
  - id: OOS-CUSTOM-PARSER-WAFS
    threat: "Custom dual-language Mermaid diagram tokenizers, Mermaid @{...} YAML shape scanners, HTML entity-sentinel decoders, or CSS selector/property WAFs layered on top of upstream sanitizers"
    reason: "Re-implementing upstream Mermaid/HTML/CSS parsers in ad-hoc Python/TypeScript regex WAFs creates brittle maintenance churn and breaks valid diagrams without outperforming upstream DOMPurify + Mermaid securityLevel 'strict'; stronger shared-origin isolation belongs to browser-native CSP or iframe sandboxing."
    delegated_to: "Upstream DOMPurify, Mermaid securityLevel 'strict', and static-site hosting Content-Security-Policy (CSP) / iframe sandbox headers"
  - id: OOS-MULTI-TENANT-SANDBOXING
    threat: "Multi-tenant host isolation, untrusted autonomous coding agent execution sandboxing, or cross-repository tenant isolation inside the local Eidos CLI"
    reason: "Eidos is an unprivileged, single-tenant developer CLI and static-site generator (multi_tenant: false) running inside developer-controlled repositories where code execution already occurs during builds and tests."
    delegated_to: "Outer container runtime, Dev Container host, CI runner VM, or agent sandbox orchestrator (container sandboxes, read-only mounts, and environment stripping)"

decisions:
  - id: DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE
    title: "Enforce Proportional Git-Repo Security Boundaries Without Kernel-Grade TOCTOU or Custom Parser WAFs"
    decision: "Bound Eidos's security engineering to its real trust boundaries—untrusted fork-PR read-only CI execution (Git ref argument safety, safe YAML parsing via fastyaml-rs safe_load_yaml, simple repo-root path containment, crash/ReDoS resilience), browser-to-localhost portal isolation (Host/Origin/Sec-Fetch-Site and CORP/framing headers), standard static-portal XSS hygiene (markdown-it html: false, DOMPurify, and Mermaid securityLevel 'strict' + native secure keys/dompurifyConfig), and Eidos's own CI/release/DevContainer supply chain—while explicitly excluding local concurrent same-user TOCTOU attackers, adversarial $PWD shell-state smuggling, custom dual-language Mermaid/CSS parser WAFs, and multi-tenant host isolation from Eidos's threat model (pre-existing legacy hardening invariants remain in force until explicitly simplified or retired via dedicated follow-up SpecDeltas)."
    rationale: "Eidos lives inside developer-controlled Git repositories where code execution already exists at the repo boundary during local development, builds, and tests. Defending against concurrent same-user OS attackers or re-implementing upstream Mermaid/CSS parsers in custom WAFs adds thousands of lines of brittle code and platform-specific edge cases without meaningfully reducing real-world risk, whereas container/orchestrator isolation (e.g. eidos-factory sandboxes) belongs in the host runner."
    rejected_alternatives:
      - option: "Treat Eidos as a multi-tenant network service / setuid binary requiring local TOCTOU elimination and custom Mermaid/CSS tokenizers"
        reason_rejected: "Inflates workspace and portal modules by thousands of lines, breaks legitimate OS mount/symlink and Mermaid workflows, and generates recurring audit churn outside Eidos's deployment envelope."
      - option: "Drop all security boundaries on the assumption that every repository input is always fully trusted"
        reason_rejected: "Leaves real, low-cost boundaries exposed—specifically unreviewed fork PRs in lint-only CI workflows (Git argument injection and symlink host-file exfiltration), browser-to-localhost DNS rebinding on eidos portal serve, and shared-origin XSS on published static portals."
    graduated_from: DLT-2026-248-CODIFY-PROPORTIONAL-FF31
---
# Security Scope: Eidos Security Scope & Proportional Threat Model

## 1. Security Posture & Deployment Reality

Eidos (`SYS-EIDOS`) is a local-first, offline-capable Git-native specification engine, SQLite/AST knowledge graph, CLI (`CNT-EIDOS-CLI`), Agent Skills onboarding layer (`CNT-EIDOS-PLUGIN`), and static/loopback Living Web Portal (`CNT-EIDOS-PORTAL`). It is **not** a multi-tenant network service, privileged daemon, or autonomous agent execution sandbox.

- **Deployment & Execution Model**: Runs strictly as an unprivileged local CLI process on developer workstations (`local-cli`), inside Dev Containers / Codespaces (`devcontainer`), inside ephemeral CI/CD runners (`ci-runner`), and as a compiled static HTML/JSON bundle (`static-portal`). Its only network listener is the opt-in `eidos portal serve` loopback preview server (`network_exposure: loopback-only`, `127.0.0.1` by default). Eidos makes zero runtime LLM or external SaaS API calls (`POL-ZERO-AI-CALL-DEPENDENCY`).
- **Privilege Equivalence Principle**: Eidos operates inside developer-controlled Git repositories where arbitrary code execution already exists at the repository boundary during local builds, linters, package installs, and test runs. Any local process running under the same OS user UID (`TRUST-SAME-USER-PROCESSES`) or holding write access to the developer's shell (`TRUST-HOST-ENVIRONMENT`) already shares full read/write/exec privileges over the workspace. Hardening Eidos against a same-user adversary cannot raise the security bar and only introduces platform-specific fragility.
- **Proportionality Standard (`DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE`)**: Engineering and adversarial diff reviews MUST concentrate defensive controls on Eidos's four concrete, reachable trust boundaries (`TB-FORK-PR-CI-INPUTS`, `TB-PORTAL-LOCALHOST-HTTP`, `TB-STATIC-PORTAL-XSS`, and `TB-SUPPLY-CHAIN-RELEASE`). Threats that assume a compromised same-user host, require re-implementing upstream sanitizers as custom parser WAFs, or assume multi-tenant isolation are explicitly excluded (`OOS-*`) and delegated to the host OS, browser CSP, or outer container orchestrator.

## 2. Trust Boundary Architecture & Validation Chokepoints

Eidos enforces the **Single-Chokepoint Rule**: every untrusted input crossing one of the four declared `TB-*` boundaries MUST pass through a single canonical validation, containment, or sanitization chokepoint component before reaching graph indexing, VCS drift evaluation, HTTP responses, or static bundle emission.

| Boundary (`TB-*`) | Canonical Chokepoint Component(s) | Primary Enforcement Mechanism |
| :--- | :--- | :--- |
| `TB-FORK-PR-CI-INPUTS` | `CMP-PROJECT-RESOLVER`, `CMP-SPEC-PARSER`, `CMP-SPEC-VALIDATOR`, `CMP-GIT-DIFF-INSPECTOR` | `WorkspaceContext` + `validate_contained_path`, `safe_load_yaml`, linear-time `markdown_blocks.py`, QuickJS `mermaid.parse()`, `--end-of-options` + leading-`-` ref guard |
| `TB-PORTAL-LOCALHOST-HTTP` | `CMP-PORTAL-SERVER` | Loopback `127.0.0.1` bind, strict `Host`/`Origin`/`Sec-Fetch-Site` validation, `CORP`/`X-Frame-Options`/`nosniff`, zero wildcard CORS |
| `TB-STATIC-PORTAL-XSS` | `CMP-PORTAL-BUILDER`, `CMP-PORTAL-GENERATOR`, `CMP-PORTAL-ASSETS` (`UIC-PORTAL-READER`) | `safe_fs` symlink-safe writes, JSON script-delimiter escaping, `markdown-it` (`html: false`), `DOMPurify` (`SANITIZE_DOM: true`), Mermaid v12 `securityLevel: 'strict'` |
| `TB-SUPPLY-CHAIN-RELEASE` | `CNT-EIDOS-PLUGIN`, `CMP-SEMANTIC-EMBEDDING-ENGINE` | Pinned CI workflows & Dev Container Feature conformance, `HARRIER_ARTIFACT_MANIFEST` SHA-256 + `Content-Length` verification, `agentskills.io` + symlink checks |

```mermaid
flowchart LR
    ForkPR["Untrusted Fork PR (Specs, Symlinks, Git Refs)"] -->|TB-FORK-PR-CI-INPUTS| CoreChoke["WorkspaceContext + SpecParser + GitDiffInspector"]
    BrowserTab["Browser Tab / DNS Rebinding Probe"] -->|TB-PORTAL-LOCALHOST-HTTP| PortalSrv["CMP-PORTAL-SERVER (Loopback + Host/Origin Guard)"]
    PortalInputs["Published Spec Markdown, Mermaid, Tokens"] -->|TB-STATIC-PORTAL-XSS| PortalBuild["CMP-PORTAL-BUILDER + DOMPurify + Mermaid Strict"]
    Upstream["CI Actions, Model Mirrors, DevContainer Feature"] -->|TB-SUPPLY-CHAIN-RELEASE| SupplyGuard["SHA-256 Manifests + Pinned Workflows + Skills Checks"]

    CoreChoke -->|Validated Contained Data| CoreEngine["CNT-EIDOS-CORE / CNT-EIDOS-INDEX / CNT-EIDOS-VCS"]
    PortalSrv -->|Authorized Same-Origin Reads| PortalUI["CNT-EIDOS-PORTAL (Live Local Preview)"]
    PortalBuild -->|Sanitized Static Bundle| StaticSite["Static Portal Output (GitHub/Internal Pages)"]
    SupplyGuard -->|Verified Artifacts| CoreEngine

    TrustedLocal["Developer Workstation & Outer Orchestrator (TRUST-*)"] -.->|Assumed Preconditions| CoreEngine
    DelegatedOS["Host OS UID, Browser CSP, Container Sandbox (OOS-*)"] -.->|Delegated Controls| CoreEngine
```

## 3. Actor & Principal Trust Matrix

| Principal / Actor | Trust Level | Authentication / Privilege Basis | Assumed Capabilities & Limits |
| :--- | :--- | :--- | :--- |
| Local Developer / Architect (`PER-SOFTWARE-ENGINEER`, `PER-SOFTWARE-ARCHITECT`) | Trusted (`TRUST-DEVELOPER-WORKSTATION`, `TRUST-HOST-ENVIRONMENT`) | Local OS user session with full Git repo read/write access | Controls workspace files, shell environment, and `eidos/eidos.yaml`; shares OS privilege level with `eidos` |
| Autonomous Coding Agent (`PER-AUTONOMOUS-AGENT`) | Trusted at CLI layer; isolated externally (`TRUST-CONTAINER-ORCHESTRATOR`) | Invokes `eidos` CLI inside developer session or outer container sandbox | Queries `eidos context`, `eidos drift`, and `eidos validate`; host/repo sandboxing belongs to outer orchestrator (`OOS-MULTI-TENANT-SANDBOXING`) |
| Fork PR Contributor (Read-Only / Lint CI) | Untrusted (`TB-FORK-PR-CI-INPUTS`) | Unreviewed GitHub/GitLab pull request diff | Can craft arbitrary Markdown, YAML, Mermaid fences, `eidos.yaml`, symlinks, and branch/ref strings; MUST NOT exfiltrate CI host files, inject Git flags, or stall CI via ReDoS |
| Untrusted Browser Tab / Shared-Origin Portal Viewer | Untrusted (`TB-PORTAL-LOCALHOST-HTTP`, `TB-STATIC-PORTAL-XSS`) | Arbitrary web page in user's browser or co-hosted static site origin | May attempt localhost DNS rebinding/CSRF against `eidos portal serve` or encounter adversarial spec Markdown/Mermaid when viewing published static portals |
| External Registry / Model Mirror / CI Action | Bounded (`TB-SUPPLY-CHAIN-RELEASE`) | Pinned commit SHAs, lockfiles, and `SHA-256` + `Content-Length` manifests | Trusted only after cryptographic digest verification or pinned workflow/lockfile resolution |

## 4. Input, Asset & Surface Classification

Every classic security audit surface is explicitly classified below for Eidos so automated and human reviewers immediately separate real boundaries from non-boundaries:

| Surface Category | Concrete Eidos Examples | Classification (`TRUST-*` / `TB-*` / `OOS-*`) | Required Control or Delegation |
| :--- | :--- | :--- | :--- |
| 1. Filesystem, Paths & Symlinks | Repo symlinks in `eidos/`, `source_path`, `specification_file`, `tokens.manifest`, `eidos portal build --out`, `.agents/skills/` vs. host `/var -> /private/var` or same-user `rmtree` races | `TB-FORK-PR-CI-INPUTS`, `TB-STATIC-PORTAL-XSS` (repo-root escape); `OOS-SAME-USER-TOCTOU`, `OOS-SHELL-PWD-SMUGGLING` (local races & outside-repo host mounts) | Fail-closed repo-root containment via `WorkspaceContext` / `validate_contained_path` and `safe_fs`; delegate same-user inode races and outside-repo OS mounts to OS UID permissions |
| 2. Environment, Shell & CLI Args | `EIDOS_*` env vars, `$PWD`, `PATH`, CLI `--base`/`--head`/`--path` flags | `TRUST-HOST-ENVIRONMENT` (local shell); `TB-FORK-PR-CI-INPUTS` (CI ref/path inputs) | Fail-closed parsing of `EIDOS_*` in `CMP-REPO-CONFIG` and ref validation in `CMP-GIT-DIFF-INSPECTOR`; never police `$PWD` symlink heuristics (`OOS-SHELL-PWD-SMUGGLING`) |
| 3. Network, HTTP, Browser & Localhost | `eidos portal serve` HTTP/SSE (`127.0.0.1:3000`), static HTML portal bundles, opt-in PyPI update check / Harrier mirror fetch | `TB-PORTAL-LOCALHOST-HTTP`, `TB-STATIC-PORTAL-XSS`, `TB-SUPPLY-CHAIN-RELEASE` | Strict `Host`/`Origin`/`Sec-Fetch-Site` + `CORP`/`X-Frame-Options`/`nosniff`, zero wildcard CORS, `DOMPurify` + Mermaid `strict`, HTTP(S)-only mirror URLs with SHA-256 verification |
| 4. Serialization, Markup & Parsers | YAML frontmatter (`fastyaml-rs`), `eidos/eidos.yaml`, CommonMark/GFM specs (`markdown-it-py` / `markdown-it`), Mermaid v12 (`quickjs-ng` / browser), JSON (`orjson`), AST (`ast-grep-py`) | `TB-FORK-PR-CI-INPUTS`, `TB-STATIC-PORTAL-XSS`; `OOS-CUSTOM-PARSER-WAFS` | Always use `safe_load_yaml`, strict Draft 2020-12 JSON Schemas (`additionalProperties: false`), linear-time `markdown_blocks.py`, `html: false`, `DOMPurify`, and Mermaid `strict`; never build custom Mermaid/CSS parser WAFs |
| 5. Subprocesses & External Tools | `git diff`, `git show`, `git rev-parse`, `git ls-tree` in `CMP-GIT-DIFF-INSPECTOR` / `project_git.py` | `TB-FORK-PR-CI-INPUTS` | Always invoke `subprocess.run` with explicit argument lists (`shell=False`), `--end-of-options` / `--` separators, and leading-`-` ref rejection |
| 6. Persistence, Caches & State | Ephemeral local SQLite index (`eidos/.cache/index.db`, `-wal`, `-shm`, `.lock`), Harrier ONNX model cache under `eidos/.cache/models/` | `TRUST-SAME-USER-PROCESSES`, `OOS-SAME-USER-TOCTOU` | Parameterized SQL queries, gitignored disposable cache rebuilt from Git specs; do not add same-user sidecar inode/symlink TOCTOU loops |
| 7. Secrets, Credentials & Crypto | Zero runtime API keys or credential stores (`POL-ZERO-AI-CALL-DEPENDENCY`); CI release publishing tokens (`GHCR`/`PyPI`) | `TB-SUPPLY-CHAIN-RELEASE` | Never store secrets in `eidos/`, `eidos.yaml`, or portal `data.json`; rely on GitHub Actions OIDC trusted publishing and least-privilege workflow permissions |
| 8. Build, CI/CD & Supply Chain | `.github/workflows/*.yml`, `pyproject.toml`, `pnpm-lock.yaml`, `devcontainer-features/src/eidos/install.sh`, `assets/portal/bundle.html.gz`, `skills/` | `TB-SUPPLY-CHAIN-RELEASE` | Pin CI actions/dependencies, enforce `INV-DEVCONTAINER-FEATURE-CONFORMANCE`, verify bundled `skills/` conformance and `.agents/skills/` parity in `pytest` |

## 5. In-Scope Trust Boundaries (`TB-*`)

### `TB-FORK-PR-CI-INPUTS`: Untrusted Fork PR Repository Inputs in Read-Only / Lint CI
- **Entrypoints & Untrusted Inputs**: `eidos validate`, `eidos drift`, `eidos index sync`, and `eidos context` invoked inside read-only or lint CI jobs over unreviewed fork PR trees—consuming modified `eidos/**/*.md` files, YAML frontmatter, embedded Mermaid blocks, `eidos/eidos.yaml`, committed symlinks, and Git ref arguments (`--base`, `--head`).
- **Protected Targets & Assets**: `CNT-EIDOS-CORE`, `CNT-EIDOS-VCS`, and `CNT-EIDOS-INDEX`, protecting the CI runner filesystem outside `repo_root` (secrets, runner environment files, host `/etc`) and CI runner CPU/availability.
- **Enforced Controls**:
  - `CMP-PROJECT-RESOLVER` (`WorkspaceContext` + `validate_contained_path`) checks both uncollapsed raw paths and `os.path.normpath` paths strictly below `repo_root`, preventing symlink escape into host files during validation, drift, or HEAD snapshot extraction.
  - `CMP-SPEC-PARSER` loads YAML exclusively through `safe_load_yaml` (`fastyaml-rs`), preventing arbitrary Python object instantiation, and scans Markdown fences/inline code spans in strictly linear `O(N)` time via `markdown_blocks.py` to prevent catastrophic regex backtracking (ReDoS).
  - `CMP-SPEC-VALIDATOR` enforces strict Draft 2020-12 schemas (`additionalProperties: false`), `markdown_dialect`, and sandboxed `quickjs-ng` Mermaid parsing.
  - `CMP-GIT-DIFF-INSPECTOR` invokes `git` with argument arrays (`shell=False`), `--end-of-options`, and leading-`-` ref rejection so crafted branch names cannot inject Git CLI flags (such as `--output=` or `--exec=`).
- **Bound Governance**: `POL-GIT-SOURCE-OF-TRUTH`, `INV-SPEC-VALIDATION`, `INV-WORKSPACE-CONTEXT-BOUNDARY`, `INV-MARKDOWN-LINEAR-TIME-SCANNING`, `INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY`.
- **Failure Modes to Guard**: Symlinked spec/config/onboarding files leaking host file contents into error logs or portal bundles; quadratic regex backtracking stalling CI runners; Git flag injection via attacker-controlled branch or tag names.

### `TB-PORTAL-LOCALHOST-HTTP`: Browser-to-Localhost HTTP & SSE Isolation (`eidos portal serve`)
- **Entrypoints & Untrusted Inputs**: HTTP GET requests and `/api/events` Server-Sent Events connections reaching `CMP-PORTAL-SERVER` (`src/eidos/portal/server.py`) from any browser tab running on the developer's machine while `eidos portal serve` is active.
- **Protected Targets & Assets**: `CMP-PORTAL-SERVER` and `CTR-EIDOS-PORTAL`, protecting proprietary repository specifications, architecture diagrams, and operational memories from silent cross-origin scraping.
- **Enforced Controls**:
  - Default bind address restricted strictly to loopback (`127.0.0.1`).
  - Strict `Host` header validation rejecting DNS-rebinding hostnames, paired with `Origin` and `Sec-Fetch-Site` checks blocking cross-site browser fetches and SSE subscriptions.
  - Hardened response headers (`Cross-Origin-Resource-Policy: same-origin`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`) with zero wildcard `Access-Control-Allow-Origin: *` headers.
  - Contained static asset path resolution preventing path traversal out of the portal asset directory.
- **Bound Governance**: `INV-PORTAL-XSS-AND-SERVER-ISOLATION`.
- **Failure Modes to Guard**: Malicious external websites scraping local `data.json` or `/api/events` via DNS rebinding, `<script>`/fetch cross-origin reads, or clickjacking iframes.

### `TB-STATIC-PORTAL-XSS`: Published Static Portal Rendering & Shared-Origin XSS Hygiene (`eidos portal build`)
- **Entrypoints & Untrusted Inputs**: Specification Markdown bodies, frontmatter strings, embedded Mermaid code blocks, and `tokens.manifest` W3C Design Token files compiled by `CMP-PORTAL-GENERATOR` and `CMP-PORTAL-BUILDER` into static HTML/JSON bundles hosted on shared origins (such as GitHub Pages or internal company documentation portals) and rendered by `CMP-PORTAL-ASSETS` (`UIC-PORTAL-READER`).
- **Protected Targets & Assets**: `CMP-PORTAL-BUILDER`, `CMP-PORTAL-ASSETS`, and `CMP-PORTAL-GENERATOR`, protecting browser viewer sessions on shared documentation origins and preventing symlink-clobber writes on the build host.
- **Enforced Controls**:
  - `markdown-it` configured strictly with `html: false` and token-level extraction of fenced `mermaid` blocks into deterministic `.md-mermaid-slot` placeholders before sanitization (blocking raw HTML slot spoofing).
  - Unconditional `DOMPurify` sanitization (`SANITIZE_DOM: true`, `FORBID_TAGS`, `idprefix: "spec-"`) before DOM insertion.
  - Mermaid v12 diagrams mounted post-`DOMPurify` via sibling React portals under `securityLevel: "strict"` with native `secure` keys and `dompurifyConfig`.
  - Embedded JSON and HTML comment delimiter escaping (`\u003c!--`, `<\/`) preventing script-tag breakout in `--single-file` and chunked builds.
  - Strict containment rejecting `tokens.manifest` paths outside `repo_root` and routing all static output writes (`index.html`, `data.json`, `assets/`, `specs/`) through symlink-safe `safe_fs`.
- **Bound Governance**: `INV-PORTAL-XSS-AND-SERVER-ISOLATION`, `INV-PORTAL-DOCUMENT-MERMAID-RENDERING`, `INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ`.
- **Failure Modes to Guard**: Stored XSS executing JavaScript on a shared documentation origin via raw HTML in Markdown, script-tag breakout in inline JSON, or unsafe Mermaid SVG injection; static build overwriting files outside `--out` via pre-planted symlinks.

### `TB-SUPPLY-CHAIN-RELEASE`: Package Distribution, CI Workflows, Agent Skills & Dev Container Supply Chain
- **Entrypoints & Untrusted Inputs**: GitHub Actions release/CI workflows, PyPI and npm build dependencies, opt-in Harrier ONNX semantic model downloads (`model_mirror_url`), OCI Dev Container Feature installation (`devcontainer-features/src/eidos/install.sh`), and workspace-installed `skills/*/SKILL.md` files.
- **Protected Targets & Assets**: `CNT-EIDOS-PLUGIN` and `CNT-EIDOS-CORE`, protecting downstream developer workstations and CI runners installing `eidos-ai`, its Dev Container Feature, or its Agent Skills.
- **Enforced Controls**:
  - Zero runtime AI/LLM network calls or API key dependencies (`POL-ZERO-AI-CALL-DEPENDENCY`).
  - Opt-in Harrier ONNX model downloads require `http(s)` URLs and unconditional `HARRIER_ARTIFACT_MANIFEST` `SHA-256` and `Content-Length` verification before persisting into `eidos/.cache/models/`.
  - OCI Dev Container Feature (`install.sh`) avoids unverified remote script piping, enforces prerequisite and Python compatibility guardrails, and is validated by `INV-DEVCONTAINER-FEATURE-CONFORMANCE`.
  - `CMP-AGENT-ONBOARDING` enforces strict symlink containment when discovering `.agents/skills/` / `.<client>/skills/`, refuses symlinked `AGENTS.md` / `CLAUDE.md` writes, and never overwrites malformed markers or hand-edited blocks without `--force`.
- **Bound Governance**: `POL-ZERO-AI-CALL-DEPENDENCY`, `INV-DEVCONTAINER-FEATURE-CONFORMANCE`.
- **Failure Modes to Guard**: Tampered ONNX weights or untrusted scheme downloads (e.g., `file://`), compromised CI publishing tokens, or symlinked workspace skill/onboarding files redirecting writes outside the repo.

## 6. Explicit Trust Assumptions (`TRUST-*`) & Invalidation Preconditions

### `TRUST-DEVELOPER-WORKSTATION`: Local Developer Workstation, OS User & Repository Checkout
- **Scope**: `SYS-EIDOS` (system-wide).
- **Assumed Condition**: The local developer invoking `eidos` already has full read/write/exec control over the repository checkout, Git hooks, build scripts, and test suite under their OS user account.
- **Safe Coding Permissions**: Standard Python file I/O (`Path.read_text`, `Path.write_text`), direct SQLite access in `eidos/.cache/`, and normal CLI ergonomics are safe for local developer workflows without OS-level privilege dropping or local user authentication.
- **Invalidation Precondition**: Running Eidos as a privileged/setuid binary, system daemon, or hosted multi-user SaaS API.

### `TRUST-SAME-USER-PROCESSES`: Concurrent OS Processes Running Under the Same Local User UID
- **Scope**: `CNT-EIDOS-CORE`, `CNT-EIDOS-INDEX`, `CNT-EIDOS-VCS`.
- **Assumed Condition**: No hostile process is concurrently racing local filesystem operations under the exact same OS UID with the goal of escalating privileges via `eidos`.
- **Safe Coding Permissions**: Simple pre-operation path containment (`validate_contained_path`) and standard atomic/advisory file locks for concurrency correctness are sufficient; code does NOT need `O_NOFOLLOW` `dir_fd` tree walkers, `st_dev`/`st_ino` re-verification loops, or SQLite `-wal`/`-shm` sidecar inode checks.
- **Invalidation Precondition**: Sharing a mutable `eidos/.cache/` or output directory across multiple mutually untrusted OS users or privilege levels.

### `TRUST-HOST-ENVIRONMENT`: Local Shell Environment & Host OS Mount Topology
- **Scope**: `CMP-PROJECT-RESOLVER`, `CMP-REPO-CONFIG`.
- **Assumed Condition**: The local user or CI runner controls `$PWD`, `PATH`, and OS-level parent mount symlinks outside `repo_root` (such as macOS `/var -> /private/var`, Linux `/tmp` symlinks, or Dev Container bind mounts).
- **Safe Coding Permissions**: Resolve `repo_root` cleanly and validate containment strictly *below* `repo_root` without inspecting `$PWD` for `cd -L` symlink smuggling or walking parent directories above `repo_root`.
- **Invalidation Precondition**: Exposing Eidos CLI invocation directly to untrusted remote callers who control environment variables or working-directory mount namespaces.

### `TRUST-CONTAINER-ORCHESTRATOR`: Outer Container Runtime, Dev Container Host & CI Runner Sandbox
- **Scope**: `SYS-EIDOS` (system-wide).
- **Assumed Condition**: When autonomous coding agents or untrusted CI workloads execute in shared infrastructure, the outer container runtime or orchestrator enforces process namespaces, read-only mounts, network egress policies, and secret isolation.
- **Safe Coding Permissions**: Keep Eidos lightweight, deterministic, and focused on specification/code-graph governance rather than embedding seccomp/sandbox wrappers or multi-tenant isolation layers.
- **Invalidation Precondition**: Embedding an untrusted code execution engine or multi-tenant hosted runner directly inside Eidos itself.

## 7. Out-of-Scope Threat Classes (`OOS-*`) & Delegated Controls

### `OOS-SAME-USER-TOCTOU`: Local Concurrent Same-User Filesystem TOCTOU Races
- **Exclusion Rationale**: Defending against a hostile same-user process racing `safe_rmtree` via `dir_fd`/`O_NOFOLLOW`/`samestat`/`st_dev` choreography or swapping `eidos/.cache/index.db` / `-wal` / `-shm` / `.lock` inodes mid-execution adds hundreds of lines of OS-dependent complexity without closing a privilege boundary. These legacy controls were explicitly retired in `DLT-2026-250-SIMPLIFY-PROPORTIONAL-5761`.
- **Delegated Owner**: Host OS user/UID filesystem permissions and kernel process isolation.

### `OOS-SHELL-PWD-SMUGGLING`: Adversarial Shell-State / `$PWD` Symlink Smuggling
- **Exclusion Rationale**: Heuristics parsing `$PWD` to detect `cd -L` into symlinked subdirectories or walking outermost `.git` ambient-stop tables break legitimate macOS `/private/var` and Dev Container bind mounts while offering zero defense against an attacker who already controls the shell. Retired in `DLT-2026-250-SIMPLIFY-PROPORTIONAL-5761`.
- **Delegated Owner**: Local developer shell environment and host OS / Dev Container mount configuration.

### `OOS-CUSTOM-PARSER-WAFS`: Custom Dual-Language Mermaid, YAML Shape, Entity-Sentinel & CSS WAFs
- **Exclusion Rationale**: Maintaining custom Python and TypeScript tokenizers for Mermaid `@{...}` YAML shapes, HTML entity-sentinel decoders, or CSS selector/property allowlists duplicates upstream `DOMPurify` and Mermaid `securityLevel: "strict"` poorly, generates false-positive breakage on valid diagrams, and was retired in `DLT-2026-250-SIMPLIFY-PROPORTIONAL-5761`. Stronger shared-origin isolation, if ever required, belongs to browser-native CSP or iframe sandboxing.
- **Delegated Owner**: Upstream `DOMPurify`, Mermaid `securityLevel: "strict"`, and static-site hosting Content-Security-Policy (CSP) / iframe sandbox headers.

### `OOS-MULTI-TENANT-SANDBOXING`: Multi-Tenant Host & Autonomous Agent Execution Sandboxing
- **Exclusion Rationale**: Eidos (`multi_tenant: false`) is a local single-tenant developer tool and static bundle generator, not an agent sandbox or multi-tenant server.
- **Delegated Owner**: Outer container runtime, Dev Container host, CI runner VM, or agent sandbox orchestrator (container sandboxes, read-only mounts, and environment stripping).

## 8. Adversarial Review Calibration: Report vs. Do Not Report

Ground every adversarial code and diff review in Eidos's real codebase patterns using `eidos context --envelope --uncommitted --json`:

| Finding Category | In-Scope (Report with `TB-*` Citation) | Out-of-Scope (Do Not Report as Blocker/Warning) |
| :--- | :--- | :--- |
| Filesystem & Containment | PR-committed symlink escaping `repo_root` in `CMP-PROJECT-RESOLVER`, `CMP-SPEC-VALIDATOR`, `CMP-DRIFT-DETECTOR`, or `CMP-PORTAL-BUILDER` (`TB-FORK-PR-CI-INPUTS`, `TB-STATIC-PORTAL-XSS`) | Same-user concurrent TOCTOU races on `safe_rmtree`, temp dirs, or `eidos/.cache/index.db` / `-wal` / `-shm` / `.lock` (`OOS-SAME-USER-TOCTOU`, `TRUST-SAME-USER-PROCESSES`) |
| Shell, Env & Subprocesses | Unescaped `--base`/`--head` Git ref injection, missing `--end-of-options`, or `shell=True` on repo/PR-derived strings (`TB-FORK-PR-CI-INPUTS`) | `$PWD` `cd -L` symlink heuristics, host `PATH` tampering, or symlinks above `repo_root` such as `/var -> /private/var` (`OOS-SHELL-PWD-SMUGGLING`, `TRUST-HOST-ENVIRONMENT`) |
| Localhost Server & Headers | Weakening `Host`/`Origin`/`Sec-Fetch-Site` checks, adding wildcard CORS, binding `0.0.0.0` by default, or dropping `CORP`/`X-Frame-Options` on `CMP-PORTAL-SERVER` (`TB-PORTAL-LOCALHOST-HTTP`) | Remote unauthenticated internet exploitation assuming public exposure when bound to `127.0.0.1` without an opt-in `--host` change, or multi-tenant RBAC (`OOS-MULTI-TENANT-SANDBOXING`) |
| Markdown, Mermaid & Portal XSS | Enabling `markdown-it` `html: true`, bypassing `DOMPurify` (`SANITIZE_DOM: true`), weakening Mermaid `securityLevel: "strict"`, or breaking JSON `\u003c!--` / `<\/` escaping (`TB-STATIC-PORTAL-XSS`) | Missing custom regex/tokenizer WAFs for Mermaid `@{...}` shapes, CSS selectors, or double-encoded HTML entity sentinels on top of `DOMPurify` + Mermaid `strict` (`OOS-CUSTOM-PARSER-WAFS`) |
| Parsers & DoS Resilience | Using `yaml.load` instead of `safe_load_yaml`, introducing super-linear regex backtracking on spec Markdown/frontmatter, or crashing on malformed UTF-8 (`TB-FORK-PR-CI-INPUTS`) | Requiring memory/CPU cgroup quotas or multi-tenant rate limiting inside local CLI commands (`OOS-MULTI-TENANT-SANDBOXING`) |
| Supply Chain & Skills | Skipping `HARRIER_ARTIFACT_MANIFEST` SHA-256 verification, allowing non-`http(s)` model mirror URLs, piping unverified remote scripts in `install.sh`, or removing symlink checks on `.agents/skills/` (`TB-SUPPLY-CHAIN-RELEASE`) | Assuming local developer machine root compromise or autonomous agent container escape (`TRUST-DEVELOPER-WORKSTATION`, `TRUST-CONTAINER-ORCHESTRATOR`) |

**`TB-*` Citation Rule**: Every security `[BLOCKER]` or `[WARNING]` raised during an adversarial diff review MUST cite the exact in-scope `TB-*` identifier from this specification (`TB-FORK-PR-CI-INPUTS`, `TB-PORTAL-LOCALHOST-HTTP`, `TB-STATIC-PORTAL-XSS`, or `TB-SUPPLY-CHAIN-RELEASE`) and demonstrate a concrete, reachable trigger path crossing that boundary. Threats covered by an active `TRUST-*` assumption or `OOS-*` exclusion MUST NOT be filed as `[BLOCKER]` or `[WARNING]`.

> [!IMPORTANT]
> **`[ENVELOPE-CHALLENGE]` Protocol (Non-Blocking)**: If an auditor believes a real vulnerability is masked by a stale `TRUST-*` assumption or an overly broad `OOS-*` exclusion (for example, a diff introduces a non-loopback network listener, multi-tenant data path, or untrusted plugin execution surface), emit a strictly non-blocking `[ENVELOPE-CHALLENGE]` note naming the exact `TRUST-*` or `OOS-*` ID, the invalidated precondition or new attack surface, and recommending an update to `eidos/security.md` for human or architect review.

## 9. Scope-Change Triggers & Maintenance

Mutate `eidos/security.md` (`SEC-EIDOS`) via a Planned Mode SpecDelta (`DLT-*`) whenever any of the following architectural changes occur (note that `eidos drift --uncommitted --json` automatically surfaces non-blocking `security_impact` advisories whenever a diff touches entities bound to a `TB-*` boundary, and auditors query this specification directly via `eidos context --envelope --uncommitted --json`):

- Introducing any new network listener, webhook receiver, HTTP/RPC endpoint, or changing `eidos portal serve` default binding away from loopback (`127.0.0.1`).
- Transitioning any Eidos component from single-user/single-tenant (`multi_tenant: false`) to shared or multi-tenant execution (`multi_tenant: true`).
- Executing untrusted repository code, user-supplied Python/JS plugins, or external templates inside Eidos CLI or Portal processes.
- Introducing runtime external network calls, credential/token storage, or LLM API integrations (which would also violate `POL-ZERO-AI-CALL-DEPENDENCY`).
- Adding a new untrusted input parser, browser rendering surface, or distribution channel outside the four existing `TB-*` boundaries.
