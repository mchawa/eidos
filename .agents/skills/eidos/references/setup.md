# Eidos Self-Setup & Workspace Configuration (`references/setup.md`)

Use this guide when installing the `eidos` CLI from scratch, initializing a repository (single-repo or monorepo), configuring `eidos/eidos.yaml`, wiring AI agent plugins/hooks, or setting up CI and Dev Containers.

---

## 1. Check or Install the `eidos` CLI

Verify whether `eidos` is already available on `PATH` (requires Python `>= 3.11` and `git`):

```bash
eidos --version
```

If missing, install `eidos-ai` in an isolated tool environment (never add it to your application's runtime dependencies):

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

## 2. Initialize the Repository & Optional CI

From the repository root (or a monorepo sub-project directory):

```bash
# Scaffold eidos/ skeleton, eidos/.gitignore, and eidos/system.adoc
eidos init --title "My System"

# Optional: also scaffold a turnkey GitHub Actions or GitLab CI gate
eidos init --title "My System" --ci github   # or --ci gitlab
```

* **Monorepos with multiple `eidos/` directories**: Run `eidos init packages/api --title "API Service"` per sub-project, but install Agent Skills and `AGENTS.md` **once at the Git root** (`eidos plugin install` auto-targets the enclosing Git root and lists discovered sub-projects in `AGENTS.md`).

---

## 3. Configure Repository Settings (`eidos/eidos.yaml`, Optional)

Scaffold and inspect optional team defaults (path exclusions, drift ignores, default `plugin.targets`, hook defaults, semantic search mirror, portal options):

```bash
eidos config init
eidos config schema
eidos config show --json
```

Key sections in `eidos/eidos.yaml` (`eidos config schema` shows every key and `EIDOS_*` env var):
* `workspace.exclude` / `workspace.tests.exclude`: Exclude generated/vendor code or test folders from AST indexing and coverage.
* `drift.ignore_paths`: Paths ignored by `eidos drift`.
* `plugin.targets` & `plugin.hooks.install`: Default targets and opt-in Stop hook preference for `eidos plugin install` / `update`.
* `context.semantic.enabled`: Enable/disable local Harrier semantic retrieval.

---

## 4. Install Agent Skills, `AGENTS.md` Block & Opt-In Stop Hooks

Install the unified `eidos` skill (`SKILL.md` + `references/`) and canonical root `AGENTS.md` managed block for your team's coding harnesses (`antigravity`, `claude`, `cursor`, `aider`, `cline`, `kilocode`, `open-code`, `codex`, `copilot`, or `all`):

```bash
# Skills + root AGENTS.md managed block (hooks off by default)
eidos plugin install antigravity

# Multiple harnesses or all supported harnesses
eidos plugin install claude cursor copilot
eidos plugin install all

# Opt-in native Stop / PreToolUse drift hook (uses global 'eidos' or pinned '--launcher uvx')
eidos plugin install antigravity --hooks
eidos plugin install claude --hooks --launcher uvx

# Keep installed skills in sync after upgrading eidos-ai
eidos plugin update all
eidos plugin version
eidos plugin validate
```

* **Version Control (`.gitignore`)**: Commit `eidos/` (note `eidos/.gitignore` auto-ignores `eidos/.cache/`), `AGENTS.md`, and installed `.agents/skills/` (or `.claude/skills/`, `.aider/skills/`) plus `.eidos-manifest.json` so every teammate and CI runner shares the exact same skills and guardrails.

---

## 5. Optional: Dev Container Feature & Local Semantic Search

* **VS Code Dev Containers / Codespaces**: Add `ghcr.io/mchawa/eidos/eidos:1` to `.devcontainer/devcontainer.json` with `version` (`"latest"`), `semantic` (`false`/`true`), and `pythonVersion` (`"3.14"`).
* **Local Semantic Embeddings** (only when installed with `eidos-ai[semantic]`):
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
