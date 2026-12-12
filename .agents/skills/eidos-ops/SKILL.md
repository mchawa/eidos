---
name: eidos-ops
description: "Repository bootstrap, brownfield extraction (eidos init, eidos spec discover), index maintenance (status, health, eval, semantic embeddings), and Living Web Portal (eidos portal serve/build). Load when bootstrapping or reverse-engineering a codebase into eidos/, tuning the index/semantic search, or serving/building the portal."
license: MIT
metadata:
  author: mchawa
  version: "5.0.0"
  min_cli_version: "0.41.0"
---
# Eidos Operations: Bootstrap, Brownfield Extraction, Index & Web Portal (`eidos-ops`)

This skill covers repository-level lifecycle operations in Eidos:
1. **Greenfield Repository Initialization (`eidos init`)**: Bootstrapping a new repository with the Eidos specification skeleton.
2. **Brownfield Codebase Extraction**: Reverse-engineering an existing codebase into accurate Arc42/C4 living specifications, domains, capabilities, and test-bound invariants.
3. **Knowledge Graph & Opt-In Semantic Index Operations (`eidos index`)**: Inspecting index telemetry, force-syncing the SQLite graph, and provisioning/syncing local Harrier ONNX semantic embeddings.
4. **Living Web Portal & Static Site Operations (`eidos portal serve`, `eidos portal build`)**: Launching the interactive architecture portal locally or exporting a static bundle for CI/CD hosting.

---

## 1. Greenfield Repository Bootstrapping (`eidos init`)

```bash
# 1. Scaffold 11-directory eidos/ skeleton, eidos/.gitignore, and root eidos/system.adoc
eidos init --title "My System"

# 2. Scaffold Arc42 Master Architecture, initial product domains, personas, and C4 containers
#    (load 'eidos-spec' or run 'eidos spec schema <type>' for YAML schemas)
eidos spec schema
eidos spec create architecture ARCH-MY-SYSTEM --title "My System Architecture"
eidos spec create domain DOM-CORE --title "Core Application Domain"
eidos spec create persona PER-DEVELOPER --title "Application Developer"
eidos spec create container CNT-APP-API --title "Core Application API"

# 3. Populate C4 Level 1 System Context (eidos/system.adoc) and Arc42 Master Architecture (eidos/architecture/system-architecture.adoc)

# 4. Synchronize the knowledge graph index and verify workspace health
eidos index sync --force
eidos validate eidos --json
eidos doctor --json
```

---

## 2. Brownfield Reverse-Engineering & Codebase Extraction

When introducing Eidos into an **existing codebase**, never invent speculative architecture. Systematically extract the **actual as-built architecture** across these 8 phases:

1. **Initialize & Map AST Codebase Topology**: Run `eidos init` if `eidos/` does not exist, then run `eidos spec discover --json` to deterministically enumerate polyglot manifests, API schemas, test roots, and unmapped source roots. Once initial `CNT-*` `source_path` bindings exist, run `eidos index sync --force` and use `eidos index repo-map --max-tokens 2000` and `eidos index find-symbol <Name> --json` instead of blind directory walks.
2. **Author C4 Level 1 & Arc42 Master Architecture**: Populate `eidos/system.adoc` (`SYS-*`) and `eidos/architecture/system-architecture.adoc` (`ARCH-*`, registering C4 Level 1 actors and external systems in `c4_context`).
3. **Extract C4 Level 2 Containers (`CNT-*`) & Level 3 Components (`CMP-*`)**:
   * Create a container in `eidos/architecture/containers/<slug>.adoc` for each deployable service, CLI binary, web app, worker, or library package.
   * Set `source_path` to the exact repo-relative source path(s) so `eidos drift`, `eidos context`, and `eidos index repo-map` map every source file accurately.
   * Run `eidos index repo-map --max-tokens 1500` and `eidos index find-symbol <ClassOrFunction> --json` to inspect major internal classes/modules, creating standalone `eidos/architecture/components/<slug>.adoc` specifications (`id: CMP-*`, `title`, `container: CNT-*`, `status`, `source_path` in YAML frontmatter; author `== Responsibility` and `== Public Surface` in the AsciiDoc body) via `eidos spec create component <CMP-ID> --title "..."`.
   * Record non-obvious as-built architectural trade-offs in `decisions:` (`DEC-*`).
4. **Extract Interface Contracts (`CTR-*`) & Import Boundaries**: Create contract specs in `eidos/architecture/contracts/<slug>.adoc` for REST/OpenAPI, gRPC/Protobuf, GraphQL, or CLI boundaries (`specification_file`), inspect `ast_http` / `ast_import` edges via `eidos index blast-radius <CNT-ID> --min-confidence derived --json`, link `provides:` / `consumes:` on `CNT-*`, and optionally set `import_boundaries` on `ARCH-*`.
5. **Extract Product Domains (`DOM-*`), Personas (`PER-*`) & Capabilities (`CAP-*`)**: Group business logic into bounded contexts (`eidos/domains/<slug>/domain.adoc`), create personas (`eidos/personas/<slug>.adoc`), and author capabilities (`eidos/domains/<slug>/capabilities/<cap>.adoc`) linking `business.personas`, `business.policies`, and `technical.containers` in frontmatter (Jobs-to-be-Done in body).
6. **Extract Design Systems & Client Flows (If Applicable)**: For web/mobile/desktop/TUI clients, scaffold `DS-*` (`tokens.json`), `UIC-*`, `CLT-*`, `SCR-*`, and `FLOW-*` under `eidos/design/`.
7. **Bind Automated Tests to Invariants (`INV-*`)**: Use `eidos index find-symbol "test_" --json` to locate tests in `tests/`, declare `INV-*` (`test_binding: "<test_file>::<test_func>"`) on owning capabilities, and mention each `INV-*` ID in the test docstring/comment.
8. **Synchronize, Inspect Graph & Verify Zero Drift**:
   ```bash
   eidos index sync --force
   eidos index status --json
   eidos index repo-map --max-tokens 1500
   eidos index search "core" --json
   eidos context -c CNT-APP-API --tier guardrails --json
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
