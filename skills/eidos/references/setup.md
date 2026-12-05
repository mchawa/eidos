# Eidos Self-Setup & Workspace Configuration (`references/setup.md`)

Use this guide when installing the `eidos` CLI from scratch, initializing a repository (single-repo or monorepo), configuring `eidos/eidos.yaml`, installing Agent Skills, or verifying workspace health.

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

## 2. Initialize the Repository

From the repository root (or a monorepo sub-project directory):

```bash
# Scaffold eidos/ skeleton, eidos/.gitignore, and eidos/system.adoc
eidos init --title "My System"
```

* **Monorepos with multiple `eidos/` directories**: Run `eidos init packages/api --title "API Service"` per sub-project, but install Agent Skills and `AGENTS.md` **once at the Git root** (`eidos plugin install` auto-targets the enclosing Git root and lists discovered sub-projects in `AGENTS.md`).
* **CI workflows**: Do not scaffold or modify CI pipeline files unless the user explicitly asks (see `eidos init --help`).

---

## 3. Configure Repository Settings (`eidos/eidos.yaml`, Optional)

Scaffold and inspect optional team defaults (path exclusions, drift ignores, default `plugin.targets`, semantic search, portal options):

```bash
eidos config init
eidos config schema
eidos config show --json
```

Key sections in `eidos/eidos.yaml` (`eidos config schema` shows every key and `EIDOS_*` env var):
* `workspace.exclude` / `workspace.tests.exclude`: Exclude generated/vendor code or test folders from AST indexing and coverage.
* `drift.ignore_paths`: Paths ignored by `eidos drift`.
* `plugin.targets`: Default install targets for `eidos plugin install` / `update`.
* `context.semantic.enabled`: Enable/disable local Harrier semantic retrieval.
* `context.cochange`: Tune or disable Git co-change coupling (`enabled`, `window_commits`, `max_files_per_commit`, `half_life_days`; override via `EIDOS_COCHANGE_ENABLED`).

---

## 4. Install Agent Skills & `AGENTS.md` Block

Install the unified `eidos` skill (`SKILL.md` + `references/`), root `skills-lock.json`, and canonical root `AGENTS.md` managed block for your team's coding harnesses (native targets: `antigravity`, `claude`, `cursor`, `aider`, `cline`, `kilocode`, `open-code`, `codex`, `copilot`, `amp`, `gemini-cli`, `zed`, `warp`, `windsurf`, `roo`, `goose`, `continue`, `kiro-cli`, `junie`, `trae`, `augment`, `devin`, `openhands`, `qwen-code`; or any other `skills.sh` slug via `npx-skills`/`npx`):

```bash
# List all 24 natively supported targets and package metadata
eidos plugin info

# Install skills + root AGENTS.md managed block + skills-lock.json
eidos plugin install antigravity

# Install for multiple harnesses at once (or omit targets when plugin.targets is set in eidos/eidos.yaml)
eidos plugin install claude cursor windsurf

# Keep installed skills in sync after upgrading eidos-ai
eidos plugin update claude cursor windsurf
eidos plugin version
eidos plugin validate

# Cleanly revert installed skill files and managed blocks if needed
eidos plugin uninstall antigravity
```

* **Version Control (`.gitignore`)**: Commit `eidos/` (note `eidos/.gitignore` auto-ignores `eidos/.cache/`), `AGENTS.md`, `skills-lock.json`, and installed `.agents/skills/` (plus any symlinked client skills directories) so teammates share the same skills and guardrails.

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

Run the health check suite until `eidos doctor --json` reports `"healthy": true`:

```bash
eidos doctor --json
eidos index sync --force
eidos validate eidos --json
eidos drift --uncommitted --json
```

* **Next step**: For greenfield spec scaffolding or 8-phase brownfield architecture extraction on an existing codebase, read [ops.md](ops.md) and [spec.md](spec.md).
