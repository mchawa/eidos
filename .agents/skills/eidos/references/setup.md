# Eidos Self-Setup & Workspace Configuration (`references/setup.md`)

Use this guide when installing the `eidos` CLI from scratch, initializing a repository (single-repo or monorepo), configuring `eidos/eidos.yaml`, installing Agent Skills via `npx skills` / `uvx npx-skills`, or verifying workspace health.

---

## 1. Check or Install the `eidos` CLI

Verify whether `eidos` is already available on `PATH` (requires Python `>= 3.11` and `git`):

```bash
eidos --version
```

If missing, install `eidos-ai` from PyPI in an isolated tool environment (never add it to your application's runtime dependencies):

```bash
# Recommended: uv tool (global isolated CLI)
uv tool install eidos-ai

# Alternative: pipx
pipx install eidos-ai

# Optional: include local Harrier ONNX Hybrid RRF semantic search (requires Python 3.11–3.14)
uv tool install --python 3.14 "eidos-ai[semantic]"

# Ephemeral execution without global install
uvx --from eidos-ai eidos doctor --json
```

To upgrade an existing installation later:

```bash
uv tool upgrade eidos-ai
```

---

## 2. Initialize the Repository & Root `AGENTS.md`

From the repository root (or a monorepo sub-project directory):

```bash
# Scaffold eidos/ skeleton, eidos/.gitignore, eidos/system.adoc, and root AGENTS.md managed block
eidos init --title "My System"

# Opt out of root AGENTS.md / CLAUDE.md projection if desired
eidos init --title "My System" --no-agents-md
```

* **Monorepos with multiple `eidos/` directories**: Run `eidos init packages/api --title "API Service"` per sub-project; `eidos init` automatically projects and refreshes the single root `AGENTS.md` block at the enclosing Git root with all discovered sub-projects (and bridges root `CLAUDE.md` with `@AGENTS.md` when `CLAUDE.md` or `.claude/` exists).
* **Restoring `AGENTS.md`**: If the managed root `AGENTS.md` block is missing or wiped, run `eidos init --force` to restore it without touching user content outside Eidos's markers.
* **CI workflows**: Do not scaffold or modify CI pipeline files unless the user explicitly asks (see `eidos init --help`).

---

## 3. Configure Repository Settings (`eidos/eidos.yaml`, Optional)

Scaffold and inspect optional team defaults (path exclusions, drift ignores, semantic search, portal options):

```bash
eidos config init
eidos config schema
eidos config show --json
```

Key sections in `eidos/eidos.yaml` (`eidos config schema` shows every key and `EIDOS_*` env var):
* `workspace.exclude` / `workspace.tests.exclude`: Exclude generated/vendor code or test folders from AST indexing and coverage.
* `drift.ignore_paths`: Paths ignored by `eidos drift`.
* `doctor.updates_check`: Enable/disable PyPI CLI update checks in `eidos doctor`.
* `context.semantic.enabled`: Enable/disable local Harrier semantic retrieval.
* `context.cochange`: Tune or disable Git co-change coupling (`enabled`, `window_commits`, `max_files_per_commit`, `half_life_days`; override via `EIDOS_COCHANGE_ENABLED`).

---

## 4. Install & Verify Agent Skills (`npx skills` / `uvx npx-skills`)

Install and update the 5 Eidos Agent Skills (`eidos`, `eidos-spec`, `eidos-plan`, `eidos-ops`, `eidos-memory`) across your coding harnesses:

```bash
# Install or update the Eidos Agent Skills (Node.js)
npx skills add mchawa/eidos --all
npx skills update

# Node-free Python alternative via uvx
uvx npx-skills add mchawa/eidos --all
uvx npx-skills update
```

* **Version Control (`.gitignore`)**: Commit `eidos/` (note `eidos/.gitignore` auto-ignores `eidos/.cache/`), `AGENTS.md`, `skills-lock.json`, and installed `.agents/skills/` (plus any client skill links) so teammates share the exact pinned skills and guardrails.

---

## 5. Optional: Local Semantic Search

Only when `eidos-ai[semantic]` is installed and the user wants local Harrier ONNX Hybrid RRF retrieval:

```bash
eidos index semantic setup --model quantized
eidos index semantic sync
eidos index semantic status --json
```

---

## 6. Verify Setup & Next Step

Rebuild the index and run `eidos doctor --json` (which validates living specs, `AGENTS.md`, and bidirectional CLI/skill skew in one pass) until it reports `"healthy": true`; run `eidos drift --uncommitted --json` when checking edits. Note skill-skew exit semantics: `outdated`, `cli_too_old`, and `invalid` block (`exit 1`), while `up_to_date`, `newer`, and `not_installed` are non-blocking (`exit 0`).

```bash
eidos index sync --force
eidos doctor --json
# When verifying uncommitted spec/code edits:
eidos drift --uncommitted --json
```

* **Next step**: For greenfield spec scaffolding or 8-phase brownfield architecture extraction on an existing codebase, load the `eidos-ops` and `eidos-spec` skills.
