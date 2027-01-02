---
type: tech/component
id: CMP-REPO-INITIALIZER
title: RepositoryInitializer
container: CNT-EIDOS-CORE
status: active
source_path: src/eidos/core/lifecycle/initializer.py
---
# Component: RepositoryInitializer

## Responsibility
Bootstraps greenfield and brownfield repositories with an Eidos living specification directory skeleton (`eidos/`), self-contained `eidos/.gitignore`, root `system.md` descriptor, default singleton `security.md` (`tech/security`), and immediate schema validation.

## Key Responsibilities & Collaborators
- **Skeleton Provisioning**: Creates the complete 12-directory Eidos hierarchy (including `memory/` for team operational memories) with `.gitkeep` markers (screens reside client-scoped under `design/clients/<client>/screens/` rather than top-level `design/screens/`).
- **System Context, Default Security Scope & Cache Isolation (`INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON`)**: Renders `eidos/system.md` (`product/system`) when `--title` is provided (or a 0-byte placeholder otherwise), scaffolds `eidos/security.md` (`tech/security`, `status: draft`, elaborate 9-section template) by default both with and without `--title` (pre-validating in memory with `check_mermaid=False` before mutating disk so `validate_directory` executes a single QuickJS Mermaid pass with full atomic rollback on failure), writes `eidos/.gitignore` via `_ensure_eidos_gitignore` to exclude `.cache/`, and validates the initialized tree via `CMP-SPEC-VALIDATOR`.
- **Turnkey CI Workflow Scaffolding (`--ci`, `INV-INIT-CI-WORKFLOW-TEMPLATES`)**: Optionally scaffolds project-agnostic CI workflows when `ci` is `"github"` (`.github/workflows/eidos-drift.yml` with `fetch-depth: 0`) or `"gitlab"` (`.gitlab-ci.eidos.yml` includeable merge-request gate), preserving existing workflow files unless `force=True` and raising `ValueError` for unsupported providers.
- **Contained Atomic Writes (`safe_fs`, `INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL`)**: Routes all skeleton directory creation, `.gitkeep`, `eidos/.gitignore`, `system.md`, `security.md`, and CI workflow writes through `CMP-PROJECT-RESOLVER`'s `safe_fs` primitives (`safe_mkdir`, `safe_write_text`, `safe_write_bytes`), pre-validating every destination and refusing symlinked `project_dir`, `eidos/`, or target files before mutating disk.

## Public Surface
- `init_repository(project_dir: Path, title: str | None = None, eidos_dir_name: str = "eidos", force: bool = False, ci: str | None = None) -> tuple[bool, str, list[Path]]`

## Design Constraints & Operational Notes
- **Non-Destructive Re-Initialization (`INV-DELTA-BINDINGS-BOUNDARY-AND-SCHEMA-PARITY`, `INV-SECURITY-SPEC-SCHEMA-AND-SINGLETON`)**: Refuses to overwrite a non-empty `eidos/` directory unless `force=True` is passed, treats an `eidos/` directory containing only `.cache/` and `.gitignore` (such as a shared Git-root semantic model cache provisioned before root initialization) as uninitialized without requiring `--force`, preserves already authored `system.md` and `security.md` files when `--force` is invoked without `--title` (scaffolding `security.md` only if missing and tracking it for atomic rollback), and normalizes `project_dir` when it already ends with `eidos_dir_name` only when no polyglot project-root manifest (`pyproject.toml`, `setup.py`, `package.json`, `Cargo.toml`, `go.mod`, `pom.xml`, `build.gradle*`, `Gemfile`, `CMakeLists.txt`, `composer.json`, `mix.exs`, `*.csproj`/`*.fsproj`/`*.sln`, `.git`, `src`) is present, preventing nested `eidos/eidos/` directories without misclassifying polyglot roots named `eidos`.
