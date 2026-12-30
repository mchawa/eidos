# Contributing to Eidos

We welcome contributions to Eidos! Whether fixing a bug, improving documentation, or adding a new capability, this guide will help you get started.

---

## Development Environment Setup

### 1. Clone the Repository

```bash
git clone https://github.com/mchawa/eidos.git
cd eidos
```

### 2. Install Dependencies & Editable CLI Tool

Using `uv`:

```bash
uv sync --all-extras --all-groups
uv tool install --force --editable .
```

---

## Running Quality Checks

### 1. Validate Living Specifications & Check Drift

Eidos uses itself to govern its own architecture! Before submitting any changes, ensure all specifications validate and there is zero unreconciled spec-to-code drift:

```bash
uv run eidos validate eidos
uv run eidos drift --uncommitted
```

### 2. Validate Agent Skill Conformance, Parity & Behavioral Evals

Run the fast offline conformance, parity, and behavioral eval contract checks (executed automatically in PR CI with zero LLM calls):

```bash
uv run pytest --no-cov tests/test_plugin.py -k "test_bundled_plugin_package_is_valid or test_bundled_skill_size_ceilings or test_bundled_skill_cli_parity or test_skills_and_installed_plugin_parity"
uv run pytest --no-cov tests/test_behavioral_evals.py
```

When editing `skills/*/SKILL.md`, run live Antigravity (`agy`) behavioral evals on demand across fast single-turn decision scenarios (`decision`), full isolated-sandbox coding tasks (`e2e`), or A/B regressions against `main`:

```bash
# List scenarios across all 5 skills
uv run python -m tests.skill_evals list

# Run Tier 1 fast decision evals or full dual-tier evals via agy headless mode
uv run python -m tests.skill_evals run --tier decision --agent agy
uv run python -m tests.skill_evals run --tier all --agent agy --compare-ref main --trials 3 --out .cache/skill_evals/report.json

# Re-grade a saved agy stream-json or plain-text transcript offline
uv run python -m tests.skill_evals grade --scenario e2e-plan-specdelta-lifecycle path/to/transcript.jsonl
```

### 3. Run the Test Suite

All tests run in parallel by default via `pytest-xdist` (`-n auto --dist worksteal` in `pyproject.toml`) and must satisfy `POL-STATEMENT-TEST-COVERAGE` (`>90%` statement coverage for every Python file under `src/eidos/`, with `fail_under = 90` enforced in `pyproject.toml`):

```bash
uv run pytest -v --cov=src/eidos --cov-report=term-missing --cov-report=json:coverage.json
```

To enforce **diff-line statement coverage (`>= 90%`)** on newly added or modified lines in your working tree (matching CI's PR check so untested new branches aren't masked by existing file-level coverage):

```bash
# Uncommitted working tree + untracked files vs HEAD
uv run python tests/check_diff_coverage.py

# Branch diff vs origin/main
uv run python tests/check_diff_coverage.py --base origin/main
```

To run serially (for example, when stepping through a single test with `--pdb` or `-s`), override with `-n 0`:

```bash
uv run pytest -n 0 -k test_name
```

### 4. Pre-commit Hooks (`prek`), Linting, Formatting & Type Checking

We use [prek](https://github.com/j178/prek) (`prek.toml`) to share file/symlink/BOM/line-ending hygiene, [Ruff](https://github.com/astral-sh/ruff), `uv-lock`, `uv-audit`, `commit-check` (Conventional Commit messages & branch names), `gitleaks`, `typos`, `shellcheck`, `actionlint`, and `zizmor` checks between local commits and CI, alongside [ty](https://github.com/astral-sh/ty) for static type checking:

```bash
# Install git hooks locally (one-time)
uv tool install prek
prek install

# Run all pre-commit hooks locally (matches the CI prek job)
prek run --all-files

# Or run Ruff and ty directly
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/
uv run ty check src/
```

---

## Building the Documentation

This documentation site is built with **Zensical** (`zensical.toml`):

### 1. Generate the Living Architecture Changelog

Generate `CHANGELOG.md` and `docs/changelog.md` from applied SpecDeltas and Git tags:

```bash
uv run eidos delta changelog
```

### 2. Local Live-Reload Server

```bash
uv run zensical serve
```

Open `http://localhost:8000` to preview changes in real time.

### 3. Strict Static Production Build

```bash
uv run zensical build --strict
```

---

## Commit Guidelines

We follow the Conventional Commits specification:

* `feat(...)`: A new feature or capability
* `fix(...)`: A bug fix
* `docs(...)`: Documentation changes
* `ci(...)`: CI/CD workflows and automation
* `refactor(...)`: Code changes that neither fix a bug nor add a feature
* `test(...)`: Adding or updating test suites

---

## Creating a Release

Releases are driven by annotated SemVer Git tags (`vX.Y.Z`) via `hatch-vcs` and [.github/workflows/release.yml](https://github.com/mchawa/eidos/blob/main/.github/workflows/release.yml) (PyPI Trusted Publishing must be configured for `release.yml` on environment `pypi`). Always push `main` **first** and push the tag **last** as a separate command so `origin/main` is updated before the release tag triggers. `release.yml` checks whether [.github/workflows/ci.yml](https://github.com/mchawa/eidos/blob/main/.github/workflows/ci.yml) already passed (or is actively running) on `main` for the exact tagged commit SHA—reusing that verification instead of re-running the full CI matrix—and falls back to running `ci.yml` via `workflow_call` only if no `main` CI run exists for that commit. Pre-release tags (e.g. `vX.Y.Z-rc.1`) publish to PyPI and create a prerelease GitHub Release while skipping production Pages and GHCR Dev Container Feature deploys; manual `workflow_dispatch` runs on `main` can opt into `deploy_pages` and/or `publish_devcontainer`:

```bash
# 1. Update version examples in docs/guides/agent-plugin.md and commit
git commit -m "chore(release): bump version to vX.Y.Z"

# 2. Push main first, then create and push the release tag last
git push origin main
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin vX.Y.Z
```
