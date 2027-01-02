# Security Scope: {heading}

## 1. Security Posture & Deployment Reality

Document the real runtime and deployment model of this system so security engineering and adversarial code reviews stay proportional to actual risk rather than generic assumptions.

- **Deployment & Execution Model**: Describe how and where the software runs (for example, local CLI, backend service, container, CI runner, desktop app, or static bundle), its OS/IAM privilege level, and whether it executes in a single-tenant or multi-tenant boundary.
- **Privilege Equivalence Principle**: Clarify which local actors, processes, or configuration sources already share the same OS/IAM privilege level as this software. Hardening against an actor who already holds equal or higher execution privileges adds complexity without closing a real security boundary.
- **Proportionality Standard**: Focus defensive engineering and validation controls on genuine trust boundaries (`TB-*`) where untrusted inputs cross into privileged or shared execution contexts. Delegate host, kernel, network, and platform concerns outside those boundaries to explicit `OOS-*` owners.

## 2. Trust Boundary Architecture & Validation Chokepoints

Maintain the **Single-Chokepoint Rule**: every untrusted input crossing a trust boundary (`TB-*`) must pass through a single canonical validation, parsing, or authorization choke point before reaching core business logic or persistence layers.

```mermaid
flowchart LR
    Untrusted["Untrusted Inputs (PRs, Requests, External Payloads)"] -->|Crosses TB-*| Chokepoint["Canonical Validation & Auth Chokepoint"]
    Chokepoint -->|Validated Data| Core["Trusted Internal Components (CNT-* / CMP-*)"]
    TrustedEnv["Trusted Execution Environment (TRUST-*)"] -.->|Assumed Preconditions| Core
    Platform["Host OS / Orchestrator / IAM (OOS-*)"] -.->|Delegated Controls| Core
```

## 3. Actor & Principal Trust Matrix

| Principal / Actor | Trust Level | Authentication / Privilege Basis | Assumed Capabilities & Limits |
| :--- | :--- | :--- | :--- |
| Operator / Local User | Trusted within `TRUST-*` preconditions | Local OS user or authenticated operator session | Full control over local workspace, environment, and configuration; cannot cross external tenant boundaries |
| Automated Pipeline / CI | Semi-trusted (`TB-*` on external inputs) | Scoped CI token or runner identity | Trusted runner host, untrusted third-party PR/artifact inputs |
| External Caller / End User | Untrusted (`TB-*`) | Unauthenticated or scoped API/UI credentials | May supply arbitrary malformed, adversarial, or oversized payloads |
| Third-Party Dependency / Registry | Bounded (`TB-*` supply chain) | Signed releases, lockfiles, and pinned digests | Trusted only after checksum/lockfile verification and minimal privilege isolation |

## 4. Input, Asset & Surface Classification

Classify every recurring surface upfront so automated and human reviewers distinguish real trust boundaries from non-boundaries:

| Surface Category | Concrete Examples | Classification (`TRUST-*` / `TB-*` / `OOS-*`) | Required Control or Delegation |
| :--- | :--- | :--- | :--- |
| 1. Filesystem, Paths & Symlinks | Config files, uploaded paths, workspace traversal, symlinks | Define boundary (`TB-*`) or same-user trust (`TRUST-*`) | Canonicalize and contain untrusted paths inside root; delegate same-user local races to OS permissions if `OOS-*` |
| 2. Environment, Shell & CLI Args | `ENV` vars, flags, `PWD`, shell completions | Define caller trust level (`TRUST-*` vs `TB-*`) | Validate untrusted CI/API arguments; avoid shell interpolation (`shell=False`) |
| 3. Network, HTTP, Browser & Localhost | Inbound HTTP/RPC, loopback servers, CORS, WebSockets, DOM/XSS | Define listener exposure (`network_exposure` + `TB-*`) | Bind loopback-only when local; enforce auth, CSRF, CSP, and output encoding on exposed HTTP/browser surfaces |
| 4. Serialization, Markup & Parsers | YAML, JSON, Markdown, XML, SQL, AST, templates | Untrusted input parsing (`TB-*`) vs trusted local config | Use safe loaders (`safe_load`), strict schemas, linear-time scanning, and parameterized queries; avoid ad-hoc regex WAFs |
| 5. Subprocesses & External Tools | `git`, compilers, language runtimes, child binaries | Argument injection boundary (`TB-*`) | Pass argument arrays with `--` / `--end-of-options` separators; never pass untrusted strings to a shell |
| 6. Persistence, Caches & State | Databases, SQLite caches, temp files, lockfiles | State integrity & tenant isolation boundary | Scope queries by tenant/owner; treat local ephemeral caches as disposable and non-authoritative |
| 7. Secrets, Credentials & Crypto | API tokens, signing keys, session cookies, TLS | Confidentiality & zero-leak boundary | Never log, commit, or embed secrets in specs/bundles; rely on standard platform KMS/TLS primitives |
| 8. Build, CI/CD & Supply Chain | Lockfiles, release workflows, container images, plugins | Supply-chain boundary (`TB-*`) | Pin third-party actions/digests, minimize workflow permissions, and verify build artifacts |

## 5. In-Scope Trust Boundaries (`TB-*`)

Document each in-scope trust boundary declared in YAML frontmatter `trust_boundaries:` below. Keep frontmatter IDs (`TB-*`), `targets`, `policies`, and `invariants` synchronized with these subsections.

### `TB-<NAME>`: `<Boundary Title>`
- **Untrusted Inputs**: Enumerate the exact attacker-controlled inputs crossing this boundary.
- **Protected Targets**: List the owning `CNT-*`, `CMP-*`, `CTR-*`, or design specs guarded at this chokepoint.
- **Enforced Controls**: Describe the canonical validation, containment, sanitization, or authorization mechanism.
- **Bound Governance**: Cite the enforcing `POL-*` policies and test-bound `INV-*` invariants.

## 6. Explicit Trust Assumptions (`TRUST-*`) & Invalidation Preconditions

Document each trust assumption declared in YAML frontmatter `trusted:` below, including the exact architectural change that would invalidate it.

### `TRUST-<NAME>`: `<Trusted Subject>`
- **Scope**: System-wide (empty `scope: []`) or specific `SYS-*`/`CNT-*`/`CMP-*` targets.
- **Assumed Condition**: State what is trusted and why it holds under the current `operating_envelope`.
- **Invalidation Precondition**: Specify the exact deployment or feature change that invalidates this assumption and requires promoting it into an in-scope `TB-*` boundary.

## 7. Out-of-Scope Threat Classes (`OOS-*`) & Delegated Controls

Document each threat class explicitly excluded in YAML frontmatter `out_of_scope:` below so reviewers do not re-litigate settled architectural boundaries.

### `OOS-<NAME>`: `<Excluded Threat Class>`
- **Exclusion Rationale**: Explain why defending against this threat inside application code is disproportionate, impossible under privilege equivalence, or outside system goals.
- **Delegated Owner**: Name the OS, container runtime, cloud IAM, network perimeter, or external process responsible for enforcing this boundary (`delegated_to`).

## 8. Adversarial Review Calibration: Report vs. Do Not Report

| Finding Category | In-Scope (Report with `TB-*` Citation) | Out-of-Scope (Do Not Report as Blocker/Warning) |
| :--- | :--- | :--- |
| Input & Path Handling | Untrusted input crossing a declared `TB-*` that escapes containment, injects arguments, or causes unbounded work | Hypothetical attacks requiring an already-trusted local principal covered by `TRUST-*` or `OOS-*` |
| Auth, Exposure & XSS | Missing auth/origin checks or injection/XSS across an exposed network, loopback, or rendered UI `TB-*` | Multi-tenant isolation or remote network attacks when `multi_tenant: false` and no listener exists |
| Parsers & Subprocesses | Unsafe deserialization, shell injection, or quadratic DoS on untrusted inputs declared in `TB-*` | Custom regex WAFs or defensive churn on trusted local developer/operator inputs |
| Secrets & Supply Chain | Secret leakage, unpinned CI workflow permissions, or untrusted code execution across a release/CI `TB-*` | Host-level OS compromise, physical access, or kernel privilege escalation delegated via `OOS-*` |

**`TB-*` Citation Rule**: Every security `[BLOCKER]` or `[WARNING]` raised during an adversarial diff review MUST cite the exact in-scope `TB-*` identifier from this specification and demonstrate a concrete, reachable trigger path crossing that boundary. Threats covered by an active `TRUST-*` assumption or `OOS-*` exclusion MUST NOT be filed as `[BLOCKER]` or `[WARNING]`.

> [!IMPORTANT]
> **`[ENVELOPE-CHALLENGE]` Protocol (Non-Blocking)**: If an auditor believes a real vulnerability is masked by a stale `TRUST-*` assumption or an overly broad `OOS-*` exclusion (for example, a change introduces a new network listener, multi-tenant data path, or untrusted plugin surface), emit a strictly non-blocking `[ENVELOPE-CHALLENGE]` note naming the exact `TRUST-*` or `OOS-*` ID, the invalidated precondition or new attack surface, and recommending an update to `eidos/security.md` for human or architect review.

## 9. Scope-Change Triggers & Maintenance

Update `eidos/security.md` (via a SpecDelta when changing architecture or boundaries) whenever any of the following occur:

- Introducing a new network listener, webhook receiver, HTTP endpoint, or non-loopback bind address.
- Transitioning from single-user/single-tenant (`multi_tenant: false`) to shared or multi-tenant execution (`multi_tenant: true`).
- Executing untrusted third-party code, plugins, templates, or user-supplied scripts.
- Elevating process privileges (setuid, root daemons, broad cloud IAM roles, or write-scoped CI tokens).
- Adding a new untrusted external input parser, browser rendering surface, or persistent credential store.
