---
name: eidos-ops
description: "Repository bootstrap, brownfield extraction (eidos init, eidos spec discover), index maintenance (status, health, eval, semantic embeddings), and Living Web Portal (eidos portal serve/build). Load when bootstrapping or reverse-engineering a codebase into eidos/, tuning the index/semantic search, or serving/building the portal."
license: MIT
metadata:
  author: mchawa
  version: "6.2.0"
  min_cli_version: "1.0.0"
---
# Eidos Operations: Bootstrap, Brownfield Extraction, Index & Web Portal (`eidos-ops`)

Covers repository-level lifecycle operations in Eidos:
1. **Greenfield Init (`eidos init`)**: Bootstrapping a new repo with the Eidos spec skeleton (`system.md`, `security.md`).
2. **Brownfield Extraction**: Reverse-engineering an existing codebase into Arc42/C4 specs, security scope (`SEC-*`), domains, capabilities, and test-bound invariants.
3. **Knowledge Graph & Semantic Index (`eidos index`)**: Index telemetry, SQLite graph sync, and opt-in Harrier ONNX embeddings.
4. **Living Web Portal (`eidos portal serve`, `eidos portal build`)**: Local preview server or static bundle export.

---

## 1. Greenfield Repository Bootstrapping (`eidos init`)

```bash
# 1. Scaffold 11-directory eidos/ skeleton, eidos/.gitignore, eidos/system.md, and eidos/security.md
eidos init --title "My System"

# 2. Scaffold Arc42 Master Architecture, domains, personas, and C4 containers
#    (load 'eidos-spec' or run 'eidos spec schema <type>' for YAML schemas)
eidos spec schema
eidos spec create architecture ARCH-MY-SYSTEM --title "My System Architecture"
eidos spec create domain DOM-CORE --title "Core Application Domain"
eidos spec create persona PER-DEVELOPER --title "Application Developer"
eidos spec create container CNT-APP-API --title "Core Application API"

# 3. Populate eidos/system.md (SYS-*), eidos/security.md (SEC-*), and eidos/architecture/system-architecture.md

# 4. Sync index and verify workspace health
eidos index sync --force
eidos validate eidos --json
eidos doctor --json
```

---

## 2. Brownfield Reverse-Engineering & Codebase Extraction

When adopting Eidos in an **existing codebase**, never invent speculative architecture. Extract the **actual as-built architecture** across 8 phases:

1. **Initialize & Map Topology**: Run `eidos init` if `eidos/` is absent, then `eidos spec discover --json` to enumerate polyglot manifests, API schemas, test roots, and unmapped source roots. Once initial `CNT-*` `source_path` bindings exist, run `eidos index sync --force` and use `eidos index repo-map --max-tokens 2000` and `eidos index find-symbol <Name> --json`.
2. **Author C4 Level 1, Arc42 & Security Scope (`SYS-*`, `ARCH-*`, `SEC-*`)**: Populate `eidos/system.md` (`SYS-*`), `eidos/architecture/system-architecture.md` (`ARCH-*` `c4_context`), and `eidos/security.md` (`SEC-*`: `operating_envelope`, `trusted` `TRUST-*`, `trust_boundaries` `TB-*`, `out_of_scope` `OOS-*`; verify via `eidos context --envelope --json`).
3. **Extract Containers (`CNT-*`) & Components (`CMP-*`)**:
   * Create `eidos/architecture/containers/<slug>.md` for each deployable service, CLI, web app, worker, or library with exact `source_path`.
   * Use `eidos index repo-map --max-tokens 1500` and `eidos index find-symbol <ClassOrFunction> --json` to scaffold standalone `eidos/architecture/components/<slug>.md` (`id: CMP-*`, `container: CNT-*`, `source_path`, `## Responsibility`, `## Public Surface`) via `eidos spec create component <CMP-ID> --title "..."`.
   * Record non-obvious trade-offs in `decisions:` (`DEC-*`).
4. **Extract Contracts (`CTR-*`) & Import Boundaries**: Create `eidos/architecture/contracts/<slug>.md` (`specification_file`), inspect `ast_http`/`ast_import` edges via `eidos index blast-radius <CNT-ID> --min-confidence derived --json`, wire `provides:`/`consumes:` on `CNT-*`, and optionally set `import_boundaries` on `ARCH-*`.
5. **Extract Domains (`DOM-*`), Personas (`PER-*`) & Capabilities (`CAP-*`)**: Group bounded contexts (`eidos/domains/<slug>/domain.md`), create `eidos/personas/<slug>.md`, and author `eidos/domains/<slug>/capabilities/<cap>.md` linking `business.personas`, `business.policies`, and `technical.containers`.
6. **Extract Design Systems & Flows (If Applicable)**: Scaffold `DS-*` (`tokens.json`), `UIC-*`, `CLT-*`, `SCR-*`, and `FLOW-*` under `eidos/design/`.
7. **Bind Tests to Invariants (`INV-*`)**: Locate tests (`eidos index find-symbol "test_" --json`), declare `INV-*` (`test_binding: "<test_file>::<test_func>"`) on owning specs, and mention each `INV-*` ID in the test docstring/comment.
8. **Sync, Inspect & Verify Zero Drift**:
   ```bash
   eidos index sync --force
   eidos index status --json
   eidos index repo-map --max-tokens 1500
   eidos index search "core" --json
   eidos context -c CNT-APP-API --tier guardrails --json
   eidos context --envelope --json
   eidos index blast-radius CNT-APP-API --depth 2 --min-confidence derived --json
   eidos drift --uncommitted --json
   ```
   Done only when `eidos drift --uncommitted --json` exits `0` (`is_clean: true`).

---

## 3. Knowledge Graph, Governance Health & Semantic Index Operations (`eidos index`)

```bash
# Inspect index health, AST telemetry, entity/edge counts, co-change stats, and dirty status
eidos index status --json

# Governance health scorecard & Git-history retrieval evaluation (Recall@K, MRR, Hit@Budget)
eidos index health --json
eidos index eval --json              # add --compare-semantic when embeddings are ready

# Force-rebuild FTS5 + AST graph (preserves cached spec_embeddings)
eidos index sync --force

# Optional: local Harrier ONNX embeddings (requires uv tool install --python 3.14 "eidos-ai[semantic]")
eidos index semantic status --json
eidos index semantic setup --model quantized
eidos index semantic sync
```

---

## 4. Living Web Portal & Static Site Operations (`eidos portal`)

Includes interactive C4 topology with an optional C4 Risk Heatmap overlay (`hotspots` and `shadow_boundary_violations`).

### 4.1 Serve Locally

```bash
# Serve locally (default http://127.0.0.1:3000)
eidos portal serve
eidos portal serve --host 127.0.0.1 --port 8420 --open
```

### 4.2 Build Static Portal Bundle

Export a self-contained static bundle (no backend required) for GitHub/GitLab/Cloudflare Pages or S3:

```bash
# Defaults to ./site
eidos portal build --out dist/portal
eidos portal build --out site/portal
```
