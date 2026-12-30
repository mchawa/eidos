"""Tests for Eidos PR verification gate, drift detection, and spec reconciliation."""

import copy
import os
from pathlib import Path
from typing import Any

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.vcs.drift import (
    classify_changed_files,
    detect_drift,
)

runner = CliRunner()

_LIVE_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIVE_EIDOS_DIR = (_LIVE_REPO_ROOT / "eidos").resolve()
_VALIDATOR_METHODS_TO_GUARD: tuple[str, ...] = (
    "validate_document",
    "_validate_directory_config_and_containment",
    "_load_and_validate_directory_docs",
    "_validate_directory_markdown_dialect",
    "_validate_directory_mermaid_blocks",
    "_validate_cross_references",
    "_validate_directory_import_boundaries",
)
_DEFAULT_VALIDATOR_ATTRS: frozenset[str] = frozenset(
    {"_schema_cache", "_schema_hash", "schema_hash", "entity_id_prefixes"}
)


def _live_eidos_fingerprint(eidos_dir: Path) -> tuple[tuple[str, int, int], ...] | None:
    """Return a fast (path, mtime_ns, size) stat fingerprint of live eidos/ specs and configs, excluding .cache."""
    entries: list[tuple[str, int, int]] = []
    try:
        for root, dirs, files in os.walk(eidos_dir):
            dirs[:] = sorted(d for d in dirs if d != ".cache")
            for fname in sorted(files):
                if fname.endswith((".md", ".yaml", ".yml", ".json")):
                    fpath = os.path.join(root, fname)
                    st = os.lstat(fpath)
                    entries.append((fpath, st.st_mtime_ns, st.st_size))
    except OSError:
        return None
    return tuple(entries)


@pytest.fixture(scope="module", autouse=True)
def _cache_live_repo_validation_report():
    """Cache SpecValidator.validate_directory for unmodified live repo eidos/ once per worker.

    Live-repo drift tests monkeypatch git diff inputs without modifying live eidos/ on disk.
    Any call targeting tmp_path, materialized git snapshots, symlinks, custom repo_config,
    boundaries_only=True, non-HEAD workspace, modified eidos/ files, or monkeypatched
    SpecValidator methods bypasses the cache cleanly.
    """
    from eidos.core.spec.validator import SpecValidator
    from eidos.core.workspace.config import load_repo_config_with_errors
    from eidos.core.workspace.project import WorkspaceContext

    live_eidos_raw = _LIVE_REPO_ROOT / "eidos"
    if not _LIVE_EIDOS_DIR.is_dir() or live_eidos_raw.is_symlink():
        yield
        return

    orig_validate_directory = SpecValidator.validate_directory
    orig_methods = {name: getattr(SpecValidator, name, None) for name in _VALIDATOR_METHODS_TO_GUARD}
    live_default_config, live_default_config_errors = load_repo_config_with_errors(
        eidos_dir=_LIVE_EIDOS_DIR,
        repo_root=_LIVE_REPO_ROOT,
    )
    live_default_config_errors_tuple = tuple(live_default_config_errors)
    live_eidos_norm = os.path.normpath(str(_LIVE_EIDOS_DIR))
    live_repo_norm = os.path.normpath(str(_LIVE_REPO_ROOT))
    cache: dict[tuple[bool, str, tuple[tuple[str, int, int], ...]], tuple[Any, str]] = {}

    def _is_unmodified_live_call(
        validator: SpecValidator,
        root_dir: Path,
        *,
        repo_config: Any,
        workspace: Any,
        boundaries_only: bool,
    ) -> bool:
        if (
            type(validator) is not SpecValidator
            or validator.schema_hash != validator._schema_hash
            or not set(validator.__dict__).issubset(_DEFAULT_VALIDATOR_ATTRS)
            or any(getattr(SpecValidator, name, None) is not orig_fn for name, orig_fn in orig_methods.items())
            or repo_config is not None
            or boundaries_only
        ):
            return False
        root_path = Path(root_dir)
        raw_root = root_path if root_path.is_absolute() else (Path.cwd() / root_path)
        try:
            if (
                raw_root.is_symlink()
                or os.path.normpath(str(raw_root)) != live_eidos_norm
                or raw_root.resolve() != _LIVE_EIDOS_DIR
            ):
                return False
        except OSError:
            return False
        if workspace is None:
            return True
        return isinstance(workspace, WorkspaceContext) and not (
            workspace.is_symlink_or_escape
            or workspace.containment_error
            or workspace.head_ref != "HEAD"
            or workspace.resolved_eidos_dir != _LIVE_EIDOS_DIR
            or workspace.resolved_repo_root != _LIVE_REPO_ROOT
            or os.path.normpath(str(workspace.raw_eidos_dir)) != live_eidos_norm
            or os.path.normpath(str(workspace.raw_repo_root)) != live_repo_norm
            or tuple(workspace.config_errors) != live_default_config_errors_tuple
            or workspace.repo_config != live_default_config
        )

    def _cached_validate_directory(
        self: SpecValidator,
        root_dir: Path,
        *,
        check_import_boundaries: bool = True,
        repo_config: Any = None,
        workspace: Any = None,
        boundaries_only: bool = False,
    ):
        if not _is_unmodified_live_call(
            self,
            root_dir,
            repo_config=repo_config,
            workspace=workspace,
            boundaries_only=boundaries_only,
        ):
            return orig_validate_directory(
                self,
                root_dir,
                check_import_boundaries=check_import_boundaries,
                repo_config=repo_config,
                workspace=workspace,
                boundaries_only=boundaries_only,
            )

        fp = _live_eidos_fingerprint(_LIVE_EIDOS_DIR)
        if fp is None:
            return orig_validate_directory(
                self,
                root_dir,
                check_import_boundaries=check_import_boundaries,
                repo_config=repo_config,
                workspace=workspace,
                boundaries_only=boundaries_only,
            )

        key = (bool(check_import_boundaries), self._schema_hash, fp)
        hit = cache.get(key)
        if hit is not None:
            cached_report, cached_schema_hash = hit
            self.schema_hash = cached_schema_hash
            return copy.deepcopy(cached_report)

        report = orig_validate_directory(
            self,
            root_dir,
            check_import_boundaries=check_import_boundaries,
            repo_config=repo_config,
            workspace=workspace,
            boundaries_only=boundaries_only,
        )
        cache[key] = (copy.deepcopy(report), self.schema_hash)
        return report

    SpecValidator.validate_directory = _cached_validate_directory  # type: ignore[method-assign]
    try:
        yield
    finally:
        SpecValidator.validate_directory = orig_validate_directory  # type: ignore[method-assign]


def _patch_versions(monkeypatch, fn):
    monkeypatch.setattr("eidos.vcs.drift._materialize_head_snapshot", lambda *args, **kwargs: None)
    monkeypatch.setattr("eidos.vcs.drift._get_file_versions", fn)
    monkeypatch.setattr(
        "eidos.vcs.drift._get_files_versions_batch",
        lambda repo_root, rel_paths, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: {
            p: fn(repo_root, p, base_ref=base_ref, head_ref=head_ref, uncommitted=uncommitted, merge_base=merge_base)
            for p in rel_paths
        },
    )


def _synthetic_substantive_versions(
    repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None
):
    disk_path = Path(repo_root) / rel_path
    new_txt = disk_path.read_text(encoding="utf-8") if disk_path.exists() else ""
    if rel_path.endswith(".css"):
        return (":root { --md-sys-color-primary: #000000; }\n", ":root { --md-sys-color-primary: #7c4dff; }\n")
    if rel_path.endswith(".json"):
        return (
            '{"color": {"primary": {"$value": "#000000"}}}',
            new_txt or '{"color": {"primary": {"$value": "#7c4dff"}}}',
        )
    if rel_path.endswith(".md"):
        if "/deltas/" in f"/{rel_path}":
            if not new_txt and "/deltas/archive/" not in f"/{rel_path}":
                arch_fallback = Path(repo_root) / rel_path.replace("/deltas/", "/deltas/archive/", 1)
                if arch_fallback.exists():
                    new_txt = arch_fallback.read_text(encoding="utf-8").replace(
                        "status: applied", "status: proposed", 1
                    )
            return (None, new_txt)
        return (new_txt, new_txt + "\nUpdated specification details.\n")
    return (
        "def run_cli() -> int:\n    return 0\n",
        "def run_cli(verbose: bool = False) -> int:\n    return 0\n",
    )


THEME = "src/eidos/portal/frontend/src/theme/theme.css"
_OLD_CSS = ":root {\n  --md-sys-color-primary: #6750a4;\n}\n.card {\n  padding: 8px;\n}\n"
_BODY_CSS = ":root {\n  --md-sys-color-primary: #6750a4;\n}\n.card {\n  padding: 12px;\n  gap: 4px;\n}\n"
_TOKEN_CSS = ":root {\n  --md-sys-color-primary: #7c4dff;\n}\n.card {\n  padding: 8px;\n}\n"


def _mock_versions(monkeypatch, new_css):
    def _ver_fn(repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None):
        if rel_path == THEME or rel_path.endswith(".css"):
            return (_OLD_CSS, new_css)
        return _synthetic_substantive_versions(
            repo_root, rel_path, base_ref=base_ref, head_ref=head_ref, uncommitted=uncommitted, merge_base=merge_base
        )

    _patch_versions(monkeypatch, _ver_fn)


def _mock_diff(monkeypatch, files):
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: list(files),
    )


def test_classify_changed_files():
    """Verify categorization of code, living specs, deltas, tests, and documentation."""
    files = [
        "src/eidos/cli/main.py",
        "packages/billing/src/index.ts",
        "eidos/architecture/containers/cli.md",
        "eidos/deltas/dlt-2026-001.md",
        "tests/test_drift.py",
        "docs/index.md",
        "pyproject.toml",
    ]
    classification = classify_changed_files(files)

    assert "src/eidos/cli/main.py" in classification.code_files
    assert "packages/billing/src/index.ts" in classification.code_files
    assert "eidos/architecture/containers/cli.md" in classification.spec_files
    assert "eidos/deltas/dlt-2026-001.md" in classification.delta_files
    assert "tests/test_drift.py" in classification.test_files
    assert "docs/index.md" in classification.doc_files
    assert "pyproject.toml" in classification.other_files
    assert classification.total_changed == 7


def test_drift_detection_code_without_specs(monkeypatch, tmp_path):
    """Verify INV-DRIFT-DETECTION-ACCURACY: drift is detected when code changes without living spec updates."""
    import subprocess as sp

    from eidos.plugin.managed_block import render_managed_block
    from eidos.vcs.diff import get_git_diff_files

    # 1. Mock get_git_diff_files to simulate un-synchronized code edits
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/cli/main.py",
        ],
    )
    _patch_versions(monkeypatch, _synthetic_substantive_versions)

    result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert result.drift_detected is True
    assert result.is_clean is False
    assert result.workflow_mode == "direct"
    assert len(result.remediation_suggestions) > 0
    assert any("co-evolve bound DOM-*, PER-*, POL-*, and design/* specs" in r for r in result.remediation_suggestions)
    assert not hasattr(result, "summary_markdown")

    # 2. Executable code under docs/ (docs/helper.py, docs/widget.ts) -> code_files & drift,
    #    while static documentation/assets under docs/ stay in doc_files
    docs_cls = classify_changed_files(
        ["docs/helper.py", "docs/widget.ts", "docs/guide.md", "docs/site.yml", "AGENTS.md"]
    )
    assert "docs/helper.py" in docs_cls.code_files
    assert "docs/widget.ts" in docs_cls.code_files
    assert "docs/guide.md" in docs_cls.doc_files
    assert "docs/site.yml" in docs_cls.doc_files
    assert "AGENTS.md" in docs_cls.onboarding_files

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "docs/helper.py",
        ],
    )
    res_docs_code = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res_docs_code.drift_detected is True
    assert res_docs_code.is_clean is False
    assert "docs/helper.py" in res_docs_code.classification.code_files

    # 3. NUL-delimited `git status --porcelain=v1 -z` & `AGENTS.md` onboarding governance in a real tmp_path repo
    from eidos.core.lifecycle.initializer import init_repository

    monkeypatch.undo()
    repo = tmp_path / "gov_repo"
    init_repository(repo, title="gov-test")
    git_env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@eidos.dev",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@eidos.dev",
    }
    sp.run(["git", "init", "-b", "main"], cwd=repo, env=git_env, check=True, capture_output=True)
    (repo / "src" / "app").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app" / "old space.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    (repo / "eidos" / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (repo / "eidos" / "architecture" / "containers" / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n"
        "# App\n\n`greet`\n",
        encoding="utf-8",
    )
    managed_agents = render_managed_block("agents-md", "# Eidos Managed Onboarding\nAlways run `eidos drift`.\n")
    managed_claude = render_managed_block("claude-import", "@AGENTS.md\n")
    (repo / "AGENTS.md").write_text(managed_agents, encoding="utf-8")
    (repo / "CLAUDE.md").write_text(managed_claude, encoding="utf-8")
    for sdir in (".agents/skills/eidos", ".claude/skills/eidos"):
        (repo / sdir).mkdir(parents=True, exist_ok=True)
        (repo / sdir / "SKILL.md").write_text(
            "---\nname: eidos\ndescription: Core Eidos workflow.\n---\n# Eidos\n",
            encoding="utf-8",
        )
    (repo / "skills-lock.json").write_text(
        '{"version": 1, "skills": {"eidos": {"source": "mchawa/eidos", "sourceType": "github", "skillPath": "skills/eidos/SKILL.md", "computedHash": "abc"}}}\n',
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "init"], cwd=repo, env=git_env, check=True, capture_output=True)

    # Rename a tracked file with spaces + add an untracked file with spaces & quotes
    sp.run(
        ["git", "mv", "src/app/old space.py", "src/app/renamed space.py"],
        cwd=repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    (repo / "src" / "app" / "renamed space.py").write_text(
        "def greet() -> str:\n    return 'hi'\n\ndef extra_fn() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / 'my "quoted" mod.py').write_text(
        "def quoted_fn() -> int:\n    return 2\n", encoding="utf-8"
    )

    uncommitted_paths = get_git_diff_files(repo, uncommitted=True)
    assert "src/app/renamed space.py" in uncommitted_paths
    assert 'src/app/my "quoted" mod.py' in uncommitted_paths
    assert not any(p.startswith('"') for p in uncommitted_paths)
    space_cls = classify_changed_files(uncommitted_paths, repo_root=repo, eidos_dir=repo / "eidos")
    assert "src/app/renamed space.py" in space_cls.code_files
    assert 'src/app/my "quoted" mod.py' in space_cls.code_files
    assert space_cls.other_files == []

    res_space = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_space.drift_detected is True
    assert res_space.is_clean is False

    # Reset code edits and test AGENTS.md managed-block wipe + SKILL.md / CLAUDE.md checks
    sp.run(["git", "reset", "--hard", "HEAD"], cwd=repo, env=git_env, check=True, capture_output=True)
    (repo / "src" / "app" / 'my "quoted" mod.py').unlink(missing_ok=True)

    (repo / "AGENTS.md").write_text("project\n", encoding="utf-8")
    (repo / ".agents" / "skills" / "eidos" / "SKILL.md").write_text(
        "# Corrupted without frontmatter\n", encoding="utf-8"
    )
    (repo / "CLAUDE.md").write_text("# Wiped import\n", encoding="utf-8")

    res_ob_wipe = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_ob_wipe.drift_detected is True
    assert res_ob_wipe.is_clean is False
    assert "AGENTS.md" in res_ob_wipe.validation_report.schema_errors
    assert ".agents/skills/eidos/SKILL.md" in res_ob_wipe.validation_report.schema_errors
    assert "CLAUDE.md" in res_ob_wipe.validation_report.schema_errors
    assert any("AGENTS.md" in err for err in res_ob_wipe.validation_errors)

    # Also test malformed managed block markers & deleted SKILL.md while skills-lock.json tracks eidos
    (repo / "AGENTS.md").write_text("<!-- eidos:begin agents-md -->\nunclosed block\n", encoding="utf-8")
    (repo / "CLAUDE.md").write_text("<!-- eidos:begin claude-import -->\nunclosed claude block\n", encoding="utf-8")
    (repo / ".agents" / "skills" / "eidos" / "SKILL.md").unlink()
    res_ob_malformed = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_ob_malformed.drift_detected is True
    assert "AGENTS.md" in res_ob_malformed.validation_report.schema_errors
    assert "CLAUDE.md" in res_ob_malformed.validation_report.schema_errors
    assert ".agents/skills/eidos/SKILL.md" in res_ob_malformed.validation_report.schema_errors

    # Explicit opt-out marker `<!-- eidos:agents-md off -->` allows custom AGENTS.md without drift
    sp.run(["git", "checkout", "--", ".agents", "CLAUDE.md"], cwd=repo, env=git_env, check=True)
    # Removing a third-party or retired skill directory when skills-lock.json tracks eidos must not false-positive
    legacy_skill = repo / ".agents" / "skills" / "legacy-skill" / "SKILL.md"
    legacy_skill.parent.mkdir(parents=True, exist_ok=True)
    legacy_skill.write_text("---\nname: legacy-skill\ndescription: Old skill.\n---\n# Old\n", encoding="utf-8")
    sp.run(["git", "add", ".agents"], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "track third-party skill"], cwd=repo, env=git_env, check=True, capture_output=True)
    legacy_skill.unlink()
    res_legacy_removed = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert ".agents/skills/legacy-skill/SKILL.md" not in res_legacy_removed.validation_report.schema_errors

    # Deleting a tracked Eidos companion skill while skills-lock.json tracks it must be flagged
    comp_skill = repo / ".agents" / "skills" / "eidos-plan" / "SKILL.md"
    comp_skill.parent.mkdir(parents=True, exist_ok=True)
    comp_skill.write_text("---\nname: eidos-plan\ndescription: Planned mode.\n---\n# Plan\n", encoding="utf-8")
    (repo / "skills-lock.json").write_text(
        '{"version": 1, "skills": {"eidos": {"source": "mchawa/eidos"}, "eidos-plan": {"source": "mchawa/eidos"}}}\n',
        encoding="utf-8",
    )
    sp.run(["git", "add", ".agents", "skills-lock.json"], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "track companion skill"], cwd=repo, env=git_env, check=True, capture_output=True)
    comp_skill.unlink()
    res_comp_removed = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert ".agents/skills/eidos-plan/SKILL.md" in res_comp_removed.validation_report.schema_errors
    sp.run(["git", "checkout", "--", ".agents"], cwd=repo, env=git_env, check=True)

    (repo / "AGENTS.md").write_text("<!-- eidos:agents-md off -->\nCustom manual instructions.\n", encoding="utf-8")
    res_ob_optout = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_ob_optout.drift_detected is False
    assert res_ob_optout.is_clean is True


def test_pr_check_gate_pass_direct(monkeypatch):
    """Verify INV-DRIFT-DETECTION-ACCURACY: gate passes when code and living specs co-evolve together directly."""
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/cli/main.py",
            "eidos/architecture/containers/cli.md",
        ],
    )
    _patch_versions(monkeypatch, _synthetic_substantive_versions)

    result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert result.drift_detected is False
    assert result.is_clean is True
    assert result.workflow_mode == "direct"


def test_pr_check_gate_pass_planned(monkeypatch):
    """Verify gate recognizes planned mode when SpecDelta is present in diff."""
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/core/spec/parser.py",
            "eidos/deltas/dlt-2026-010.md",
        ],
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            (
                None,
                (Path.cwd() / "eidos/deltas/archive/dlt-2026-010.md")
                .read_text(encoding="utf-8")
                .replace("status: applied", "status: proposed", 1),
            )
            if "dlt-2026-010" in rel_path
            else (
                (Path.cwd() / rel_path).read_text(encoding="utf-8"),
                (Path.cwd() / rel_path).read_text(encoding="utf-8"),
            )
        ),
    )

    result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert result.drift_detected is False
    assert result.workflow_mode == "planned"


def test_cli_drift_and_reconcile_commands(monkeypatch, tmp_path):
    """Verify CLI drift, reconcile, and sync commands."""
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/cli/main.py",
            "eidos/architecture/containers/cli.md",
        ],
    )
    _patch_versions(monkeypatch, _synthetic_substantive_versions)

    # 1. drift passing
    res_drift = runner.invoke(app, ["drift"])
    assert res_drift.exit_code == 0
    assert "Verification Passed!" in res_drift.output

    # 1b. removed --markdown option rejected by CLI
    res_md = runner.invoke(app, ["drift", "--markdown", str(tmp_path / "drift_summary.md")])
    assert res_md.exit_code == 2

    # 2. drift json output
    res_json = runner.invoke(app, ["drift", "--json"])
    assert res_json.exit_code == 0
    assert '"is_clean": true' in res_json.output

    # 3. check-pr is removed from CLI
    res_removed = runner.invoke(app, ["check-pr"])
    assert res_removed.exit_code != 0

    # 4. reconcile and sync commands are removed from CLI
    res_rec = runner.invoke(app, ["reconcile"])
    assert res_rec.exit_code != 0

    res_sync = runner.invoke(app, ["sync"])
    assert res_sync.exit_code != 0


def test_no_circular_import():
    """Verify importing eidos.vcs does not cause circular import with eidos.core."""
    import importlib
    import sys

    # Save existing modules to restore after test
    saved_modules = {k: v for k, v in sys.modules.items() if k.startswith("eidos.") or k == "eidos"}

    try:
        # Evict modules to test clean import order
        for mod in list(sys.modules.keys()):
            if mod.startswith("eidos.") or mod == "eidos":
                del sys.modules[mod]

        vcs = importlib.import_module("eidos.vcs")
        assert hasattr(vcs, "detect_drift")
    finally:
        sys.modules.update(saved_modules)


def test_design_system_drift_detection(monkeypatch):
    """Verify frontend code or styling modifications require eidos/design/ living spec updates."""
    _patch_versions(monkeypatch, _synthetic_substantive_versions)
    # 1. Frontend CSS changed without eidos/design updates -> drift detected
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/portal/frontend/src/theme/theme.css",
        ],
    )
    result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert result.drift_detected is True
    assert any("Design System Drift Detected" in r for r in result.remediation_suggestions)

    # 2. Frontend CSS changed WITH tokens.json updated -> clean!
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/portal/frontend/src/theme/theme.css",
            "eidos/design/systems/core/tokens.json",
        ],
    )
    result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert result.drift_detected is False
    assert result.is_clean is True


def test_uncovered_delta_drift_detection(monkeypatch):
    """Verify that presence of an unrelated SpecDelta does not silence drift for uncovered components."""
    # dlt-2026-001 targets CLI, but portal frontend code was modified without portal/design spec updates
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "eidos/deltas/dlt-2026-001.md",
            "src/eidos/portal/frontend/src/theme/theme.css",
        ],
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            (
                None,
                (Path.cwd() / "eidos/deltas/archive/dlt-2026-001.md")
                .read_text(encoding="utf-8")
                .replace("status: applied", "status: proposed", 1),
            )
            if "dlt-2026-001" in rel_path
            else (_OLD_CSS, _TOKEN_CSS)
        ),
    )
    result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert result.drift_detected is True
    assert result.workflow_mode == "planned"
    assert any("Design System Drift Detected" in r for r in result.remediation_suggestions)


def test_structural_vs_body_only_drift_detection(monkeypatch):
    """Verify DLT-2026-028: body-only edits inside existing functions do not trigger drift, while structural API/signature changes do."""
    old_code = "def calculate_total(items: list[int]) -> int:\n    return sum(items)\n"
    body_only_new_code = (
        "def calculate_total(items: list[int]) -> int:\n"
        "    # Internal optimization without signature or symbol change\n"
        "    total = 0\n"
        "    for x in items:\n"
        "        total += x\n"
        "    return total\n"
    )
    structural_new_code = (
        "def calculate_total(items: list[int], tax_rate: float = 0.0) -> float:\n"
        "    return float(sum(items)) * (1.0 + tax_rate)\n"
    )

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/cli/main.py",
        ],
    )

    # 1. Body-only edit -> NO drift!
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            old_code,
            body_only_new_code,
        ),
    )
    res_body = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res_body.drift_detected is False
    assert res_body.is_clean is True
    assert "src/eidos/cli/main.py" in res_body.body_only_code_files

    # 2. Signature change (structural) without spec update -> DRIFT detected!
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            old_code,
            structural_new_code,
        ),
    )
    res_struct = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res_struct.drift_detected is True
    assert res_struct.is_clean is False


def test_scoped_1hop_neighborhood_drift_verification(monkeypatch):
    """Verify DLT-2026-028: touching an unrelated spec does not silence component drift, while a 1-hop linked spec satisfies it."""
    _patch_versions(monkeypatch, _synthetic_substantive_versions)
    # 1. CLI code changed + unrelated Portal container spec changed -> DRIFT detected!
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/cli/main.py",
            "eidos/architecture/containers/portal.md",
        ],
    )
    res_unrelated = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res_unrelated.drift_detected is True
    assert res_unrelated.is_clean is False

    # 2. CLI code changed + 1-hop neighbor contract (eidos/architecture/contracts/cli.md) changed -> CLEAN!
    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/eidos/cli/main.py",
            "eidos/architecture/contracts/cli.md",
        ],
    )
    res_1hop = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res_1hop.drift_detected is False
    assert res_1hop.is_clean is True


def test_system_spec_does_not_mask_component_drift(monkeypatch):
    """Verify DLT-2026-030: editing system-level specs cannot silence structural drift inside a mapped container."""
    _patch_versions(monkeypatch, _synthetic_substantive_versions)
    for system_spec in ("eidos/system.md", "eidos/architecture/system-architecture.md"):
        monkeypatch.setattr(
            "eidos.vcs.drift.get_git_diff_files",
            lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None, _s=system_spec: [
                "src/eidos/cli/main.py",
                _s,
            ],
        )
        result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
        assert result.drift_detected is True, system_spec
        assert result.is_clean is False


def test_body_only_css_tweak_has_no_design_drift(monkeypatch):
    """Verify DLT-2026-030: layout tweaks that do not touch design tokens produce zero drift."""
    _mock_diff(monkeypatch, [THEME])
    _mock_versions(monkeypatch, _BODY_CSS)
    result = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert result.drift_detected is False
    assert result.uncovered_design_files == []
    assert THEME in result.body_only_code_files


def test_graph_scoped_design_token_drift(monkeypatch):
    """Verify DLT-2026-030: token changes are satisfied only by the bound DS-*/CLT-* design subgraph."""
    _mock_versions(monkeypatch, _TOKEN_CSS)

    # 1. Token change without design spec updates -> design drift
    _mock_diff(monkeypatch, [THEME])
    res = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res.drift_detected is True
    assert THEME in res.uncovered_design_files

    # 2. Token change + bound DS-CORE token manifest -> clean
    _mock_diff(monkeypatch, [THEME, "eidos/design/systems/core/tokens.json"])
    res = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res.drift_detected is False
    assert res.uncovered_design_files == []

    # 3. Token change + UI component of the bound design system -> clean
    _mock_diff(monkeypatch, [THEME, "eidos/design/systems/core/components/portal-reader.md"])
    res = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res.uncovered_design_files == []

    # 4. Token change + design spec outside the bound subgraph -> still design drift
    _mock_diff(monkeypatch, [THEME, "eidos/design/flows/cli-serve-and-browse.md"])
    res = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert THEME in res.uncovered_design_files
    assert any("Design System Drift Detected" in r for r in res.remediation_suggestions)

    # 5. DEC-VCS-STRICT-UI-CONTRACT-DESIGN-DRIFT: UI contract change on a bound container (CNT-EIDOS-PORTAL)
    #    is NOT satisfied by editing only the technical container spec; requires a bound design subgraph spec update.
    ui_file = "src/eidos/portal/frontend/src/components/PortalReader.tsx"
    old_tsx = "export interface PortalReaderProps {\n  docId: string;\n}\nexport function PortalReader(p: PortalReaderProps) { return null; }\n"
    new_tsx = "export interface PortalReaderProps {\n  docId: string;\n  compactMode?: boolean;\n}\nexport function PortalReader(p: PortalReaderProps) { return null; }\n"

    def _ui_ver_fn(repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None):
        if rel_path == ui_file:
            return (old_tsx, new_tsx)
        return _synthetic_substantive_versions(
            repo_root, rel_path, base_ref=base_ref, head_ref=head_ref, uncommitted=uncommitted, merge_base=merge_base
        )

    _patch_versions(monkeypatch, _ui_ver_fn)
    _mock_diff(monkeypatch, [ui_file, "eidos/architecture/containers/portal.md"])
    res_ui_uncovered = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res_ui_uncovered.drift_detected is True
    assert ui_file in res_ui_uncovered.uncovered_design_files

    _mock_diff(
        monkeypatch,
        [
            ui_file,
            "eidos/architecture/containers/portal.md",
            "eidos/design/systems/core/components/portal-reader.md",
        ],
    )
    res_ui_covered = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res_ui_covered.uncovered_design_files == []
    assert res_ui_covered.drift_detected is False


def test_planned_mode_design_target_satisfies_design_drift(monkeypatch):
    """Verify DLT-2026-030: an active SpecDelta declaring the bound design system satisfies design drift."""
    _mock_versions(monkeypatch, _TOKEN_CSS)
    # dlt-2026-019 declares target_design_system: DS-CORE
    _mock_diff(monkeypatch, [THEME, "eidos/deltas/dlt-2026-019.md"])
    res = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res.workflow_mode == "planned"
    assert res.uncovered_design_files == []


def test_trivial_tokens_json_edit_does_not_cover_design_token_drift(monkeypatch):
    """DLT-2026-051: whitespace-only edit to tokens.json is non-substantive and does not satisfy design token drift."""
    tokens_path = "eidos/design/systems/core/tokens.json"
    tokens_old = '{\n  "color": {\n    "primary": { "$value": "#6750a4" }\n  }\n}\n'
    tokens_trivial = '{\n  "color": {\n    "primary": {   "$value":   "#6750a4"   }\n  }\n\n}\n'

    _mock_diff(monkeypatch, [THEME, tokens_path])
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            (tokens_old, tokens_trivial) if rel_path == tokens_path else (_OLD_CSS, _TOKEN_CSS)
        ),
    )
    res = detect_drift(repo_root=Path.cwd(), eidos_dir=Path("eidos"))
    assert res.drift_detected is True
    assert THEME in res.uncovered_design_files
    assert any(r["file"] == THEME and r["rule"] == "trivial_spec_diff" for r in res.trivially_covered_files)


# ---------------------------------------------------------------------------
# DLT-2026-039: diff-aware specification coverage for structural additions
# ---------------------------------------------------------------------------

_SPEC_REL = "eidos/architecture/containers/x.md"
_SPEC_BASE = """---
type: tech/container
id: CNT-X
title: X
container_type: service
runtime: Python
source_path: src/pkg
---
# X

Original prose.
"""
_CODE_OLD = "def existing():\n    return 1\n"
_CODE_WITH_CLASS = _CODE_OLD + "\n\nclass Foo:\n    def run(self):\n        return 1\n"


def _diff_aware_env(tmp_path, monkeypatch, changed, versions, spec_text=_SPEC_BASE, extra_files=None):
    """Tmp repo with one container (CNT-X owning src/pkg) and mocked git diff / file versions."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / _SPEC_REL).write_text(spec_text, encoding="utf-8")
    (tmp_path / "src" / "pkg" / "svc.py").write_text(_CODE_WITH_CLASS, encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: list(changed),
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: versions.get(
            rel_path, (None, None)
        ),
    )
    return eidos_dir


_TRIVIAL_EDITS = {
    "blank_lines": _SPEC_BASE + "\n\n   \n",
    "line_comment": _SPEC_BASE + "\n<!-- touched to appease drift -->\n",
    "block_comment": _SPEC_BASE + "\n<!--\nnote about Foo\n-->\n",
    "yaml_comment": _SPEC_BASE.replace("title: X\n", "title: X\n# touched\n"),
    "rewrap": _SPEC_BASE.replace("Original prose.", "Original\nprose."),
}


_NEW_MODULE = "def new_fn():\n    return 1\n"


_SPEC_WITH_LISTING = (
    _SPEC_BASE
    + """
```js
// configure the client
client.init();
```
"""
)


@pytest.mark.parametrize("edit", sorted(_TRIVIAL_EDITS))
def test_trivial_spec_edit_does_not_cover_structural_addition(tmp_path, monkeypatch, edit):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: whitespace/comment/re-wrap-only spec edits do not cover a new public symbol."""
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            _SPEC_REL: (_SPEC_BASE, _TRIVIAL_EDITS[edit]),
        },
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.drift_detected is True
    assert len(result.trivially_covered_files) == 1
    rec = result.trivially_covered_files[0]
    assert rec["file"] == "src/pkg/svc.py"
    assert rec["rule"] == "trivial_spec_diff"
    assert rec["additions"] == ["added class 'Foo'", "added method 'Foo.run'"]
    assert rec["spec_files"] == [_SPEC_REL]
    assert any("Trivial Spec Edit" in r for r in result.remediation_suggestions)


def test_substantive_spec_edit_covers_structural_addition(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: a real prose/frontmatter change covers a new public symbol in an existing file."""
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            _SPEC_REL: (_SPEC_BASE, _SPEC_BASE + "\nThe service now also exposes a runner.\n"),
        },
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.drift_detected is False
    assert result.trivially_covered_files == []


def test_sibling_source_path_relocation_not_flagged_stale(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: relocating a public symbol to a sibling source_path file of the same component does not trigger stale_removed_symbol, while relocating to a different component does."""
    from eidos.vcs.structural import _filter_sibling_relocated_symbols, _SymbolMapCache

    old_a = "def shared_fn() -> int:\n    return 1\n\ndef kept_fn() -> int:\n    return 2\n"
    new_a = "def kept_fn() -> int:\n    return 2\n"
    new_b = "def shared_fn() -> int:\n    return 1\n"
    smap = _SymbolMapCache(
        {
            "src/pkg/a.py": (old_a, new_a),
            "src/pkg/sub/b.py": (None, new_b),
        }
    )
    # 1. Same owning component (multi-directory sibling source_path) -> filtered out
    same_owner = _filter_sibling_relocated_symbols(
        ["shared_fn"],
        cf="src/pkg/a.py",
        cid="CMP-SVC",
        all_comp_mappings=[
            ("src/pkg/a.py", "CMP-SVC", "eidos/architecture/components/svc.md"),
            ("src/pkg/sub/b.py", "CMP-SVC", "eidos/architecture/components/svc.md"),
        ],
        smap=smap,
    )
    assert same_owner == []

    # 2. Different owning component -> preserved so stale_removed_symbol catches stale references on CMP-SVC
    diff_owner = _filter_sibling_relocated_symbols(
        ["shared_fn"],
        cf="src/pkg/a.py",
        cid="CMP-SVC",
        all_comp_mappings=[
            ("src/pkg/a.py", "CMP-SVC", "eidos/architecture/components/svc.md"),
            ("src/pkg/sub/b.py", "CMP-OTHER", "eidos/architecture/components/other.md"),
        ],
        smap=smap,
    )
    assert diff_owner == ["shared_fn"]


def test_new_spec_file_counts_as_substantive(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: a newly created 1-hop spec always covers the addition."""
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={"src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS), _SPEC_REL: (None, _SPEC_BASE)},
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.drift_detected is False
    assert result.trivially_covered_files == []


def test_new_unclaimed_file_requires_anchor(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: a new file only owned via source_path needs an anchored owner-spec edit."""
    new_rel = "src/pkg/new_mod.py"
    unrelated = _SPEC_BASE + "\nSome unrelated documentation sentence.\n"
    stem_only = _SPEC_BASE + "\nIntroduces the new_mod helpers.\n"  # bare stem: generic word, not an anchor
    mentions = _SPEC_BASE + "\nIntroduces `new_mod.py`.\n"
    names_symbol = _SPEC_BASE + "\nAdds `new_fn()` for callers.\n"
    declares = _SPEC_BASE.replace(
        "source_path: src/pkg\n",
        "source_path:\n  - src/pkg\n  - src/pkg/new_mod.py\n",
    )

    def run(sub, new_spec):
        root = tmp_path / sub
        root.mkdir()
        env = _diff_aware_env(
            root,
            monkeypatch,
            changed=[new_rel, _SPEC_REL],
            versions={new_rel: (None, _NEW_MODULE), _SPEC_REL: (_SPEC_BASE, new_spec)},
            extra_files={new_rel: _NEW_MODULE},
        )
        return detect_drift(repo_root=root, eidos_dir=env)

    rejected = run("unrelated", unrelated)
    assert rejected.drift_detected is True
    assert [r["rule"] for r in rejected.trivially_covered_files] == ["missing_anchor"]
    assert rejected.trivially_covered_files[0]["additions"] == [f"added file '{new_rel}'"]
    assert any("Missing Spec Anchor" in r for r in rejected.remediation_suggestions)

    stem = run("stem_only", stem_only)
    assert [r["rule"] for r in stem.trivially_covered_files] == ["missing_anchor"]
    assert run("mentions", mentions).drift_detected is False  # file name with extension in added prose
    assert run("names_symbol", names_symbol).drift_detected is False  # new public symbol named
    assert run("declares", declares).drift_detected is False  # ownership keys changed


def test_new_file_already_claimed_by_source_path_only_needs_substantive_edit(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: files matched by the owner's source_path at the base revision need no anchor."""
    new_rel = "src/pkg/new_mod.py"
    claimed_base = _SPEC_BASE.replace(
        "source_path: src/pkg\n",
        "source_path:\n  - src/pkg\n  - src/pkg/*.py\n",
    )
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=[new_rel, _SPEC_REL],
        versions={
            new_rel: (None, _NEW_MODULE),
            _SPEC_REL: (claimed_base, claimed_base + "\nUnrelated documentation sentence.\n"),
        },
        spec_text=claimed_base,
        extra_files={new_rel: _NEW_MODULE},
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.drift_detected is False


def test_non_additive_structural_changes_keep_existing_rule(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: signature changes require substantive spec diffs (whitespace/comments rejected)."""
    changed_sig = "def existing(x):\n    return x\n"
    # Trivial whitespace edit is rejected
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, changed_sig),
            _SPEC_REL: (_SPEC_BASE, _SPEC_BASE + "\n\n"),
        },
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.drift_detected is True
    assert [r["rule"] for r in result.trivially_covered_files] == ["trivial_spec_diff"]

    # Substantive edit is accepted
    eidos_dir_sub = _diff_aware_env(
        tmp_path / "sub",
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, changed_sig),
            _SPEC_REL: (_SPEC_BASE, _SPEC_BASE + "\nUpdated existing function signature.\n"),
        },
    )
    result_sub = detect_drift(repo_root=tmp_path / "sub", eidos_dir=eidos_dir_sub)
    assert result_sub.drift_detected is False
    assert result_sub.trivially_covered_files == []


def test_delta_declared_target_bypasses_diff_check(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: in Planned Mode a delta declaring the owner covers additions regardless of spec diffs."""
    delta_rel = "eidos/deltas/dlt-2026-900.md"
    delta = """---
type: delta/mutation
id: DLT-2026-900
title: Declares CNT-X
status: proposed
intent:
  kind: feature
  motivation: Add Foo
mutations:
  - operation: modify
    target: CNT-X
    details: Add Foo
---
# Delta
"""
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", delta_rel, _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            _SPEC_REL: (_SPEC_BASE, _SPEC_BASE + "\n<!-- only a comment -->\n"),
        },
        extra_files={delta_rel: delta},
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.workflow_mode == "planned"
    assert result.drift_detected is False
    assert result.trivially_covered_files == []


def test_cli_drift_json_reports_trivially_covered_files(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: 'eidos drift --json' exposes trivially_covered_files additively."""
    _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            _SPEC_REL: (_SPEC_BASE, _SPEC_BASE + "\n<!-- touched -->\n"),
        },
    )
    monkeypatch.chdir(tmp_path)
    res = runner.invoke(app, ["drift", "--json"])
    data = orjson.loads(res.output)
    assert data["drift_detected"] is True
    assert data["trivially_covered_files"][0]["file"] == "src/pkg/svc.py"
    assert data["trivially_covered_files"][0]["rule"] == "trivial_spec_diff"
    assert res.exit_code == 1


def test_code_sample_edit_inside_listing_block_is_substantive(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: '//' lines inside verbatim blocks (code samples) are content, not comments."""
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            _SPEC_REL: (_SPEC_WITH_LISTING, _SPEC_WITH_LISTING.replace("// configure the client", "// use Foo")),
        },
        spec_text=_SPEC_WITH_LISTING,
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.drift_detected is False
    assert result.trivially_covered_files == []


def test_comment_after_listing_block_is_still_trivial(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: comment stripping resumes after a verbatim block closes."""
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            _SPEC_REL: (_SPEC_WITH_LISTING, _SPEC_WITH_LISTING + "\n<!-- touched -->\n"),
        },
        spec_text=_SPEC_WITH_LISTING,
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert [r["rule"] for r in result.trivially_covered_files] == ["trivial_spec_diff"]


def test_frontmatter_block_scalar_hash_lines_are_content(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: frontmatter is compared as YAML data, so '#' inside block strings is content."""
    base = _SPEC_BASE.replace(
        "title: X\n",
        "title: X\ncomponents:\n  - id: CMP-X\n    title: X Comp\n    responsibility: |\n      # Overview\n      text\n",
    )
    edited = base.replace("      # Overview\n", "      # Overview of Foo\n")
    eidos_dir = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=["src/pkg/svc.py", _SPEC_REL],
        versions={"src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS), _SPEC_REL: (base, edited)},
        spec_text=base,
    )
    result = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert result.drift_detected is False


def test_moved_file_is_not_a_structural_addition(tmp_path, monkeypatch):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: a pure move/rename (paired by content, not VCS rename detection) keeps the
    classic coverage rule; symbols added during the move are still additions."""
    old_rel, new_rel = "src/pkg/svc.py", "src/pkg/service.py"
    trivial_spec = _SPEC_BASE + "\n<!-- moved -->\n"
    substantive_spec = _SPEC_BASE + "\nMoved service implementation.\n"

    def run(sub, moved_content, spec_text=substantive_spec):
        root = tmp_path / sub
        root.mkdir()
        env = _diff_aware_env(
            root,
            monkeypatch,
            changed=[old_rel, new_rel, _SPEC_REL],
            versions={
                old_rel: (_CODE_WITH_CLASS, None),
                new_rel: (None, moved_content),
                _SPEC_REL: (_SPEC_BASE, spec_text),
            },
            extra_files={new_rel: moved_content},
        )
        return detect_drift(repo_root=root, eidos_dir=env)

    # Identical content, and reformatted content with the same public surface: both pure moves covered by substantive spec (no anchor needed)
    assert run("identical", _CODE_WITH_CLASS).trivially_covered_files == []
    reformatted = _CODE_WITH_CLASS.replace("return 1", "return  1  # same") + "\n\ndef _private():\n    return 0\n"
    pure = run("reformatted", reformatted)
    assert pure.trivially_covered_files == []
    assert pure.drift_detected is False

    # Under DLT-2026-051, even pure moves require substantive spec edits (comment-only edits fail)
    assert (
        run("identical_trivial", _CODE_WITH_CLASS, spec_text=trivial_spec).trivially_covered_files[0]["rule"]
        == "trivial_spec_diff"
    )

    # A move that also adds a public symbol: with a trivial spec, both the deletion and addition are flagged
    grown = run("grown", _CODE_WITH_CLASS + "\n\ndef extra():\n    return 2\n", spec_text=trivial_spec)
    assert (new_rel, "trivial_spec_diff", ["added function 'extra'"]) in [
        (r["file"], r["rule"], r["additions"]) for r in grown.trivially_covered_files
    ]

    # Losing public symbols is not a move: the new path is a genuinely new file
    shrunk = run("shrunk", "def unrelated():\n    return 3\n", spec_text=trivial_spec)
    assert (new_rel, "trivial_spec_diff") in [(r["file"], r["rule"]) for r in shrunk.trivially_covered_files]


def test_unowned_code_triggers_drift_in_direct_and_planned_modes(tmp_path, monkeypatch):
    """INV-DRIFT-DETECTION-ACCURACY: unowned code triggers drift in direct and planned modes unless covered by system spec."""
    unowned_tool = "src/unowned/tool.py"
    persona_spec = "eidos/personas/product-lead.md"
    delta_rel = "eidos/deltas/dlt-2026-900.md"
    delta = """---
type: delta/mutation
id: DLT-2026-900
title: Unrelated Delta
status: proposed
intent:
  kind: feature
  motivation: Unrelated
mutations:
  - operation: modify
    target: CNT-X
    details: Modify X
---
# Delta
"""
    tool_code = "def unowned():\n    return 42\n"

    # 1. Direct Mode: unowned code with unrelated persona spec triggers drift
    root_direct = tmp_path / "direct"
    env_direct = _diff_aware_env(
        root_direct,
        monkeypatch,
        changed=[unowned_tool, persona_spec],
        versions={
            unowned_tool: (None, tool_code),
            persona_spec: ("old persona", "new persona"),
        },
        extra_files={unowned_tool: tool_code, persona_spec: "new persona"},
    )
    res_direct = detect_drift(repo_root=root_direct, eidos_dir=env_direct)
    assert res_direct.drift_detected is True
    assert unowned_tool in res_direct.unmapped_code_files

    # 2. Planned Mode: unowned code with unrelated delta triggers drift
    root_planned = tmp_path / "planned"
    env_planned = _diff_aware_env(
        root_planned,
        monkeypatch,
        changed=[unowned_tool, delta_rel],
        versions={
            unowned_tool: (None, tool_code),
            delta_rel: (None, delta),
        },
        extra_files={unowned_tool: tool_code, delta_rel: delta},
    )
    res_planned = detect_drift(repo_root=root_planned, eidos_dir=env_planned)
    assert res_planned.drift_detected is True
    assert unowned_tool in res_planned.unmapped_code_files

    # 3. System spec substantive edit covers unowned code
    root_system = tmp_path / "system"
    system_spec = "eidos/system.md"
    env_system = _diff_aware_env(
        root_system,
        monkeypatch,
        changed=[unowned_tool, system_spec],
        versions={
            unowned_tool: (None, tool_code),
            system_spec: ("old system", "new system architecture overview"),
        },
        extra_files={unowned_tool: tool_code, system_spec: "new system architecture overview"},
    )
    res_system = detect_drift(repo_root=root_system, eidos_dir=env_system)
    assert unowned_tool not in res_system.unmapped_code_files
    assert res_system.drift_detected is False


def test_global_policy_does_not_satisfy_1hop_drift(tmp_path, monkeypatch):
    """INV-DRIFT-DETECTION-ACCURACY: global policies (POL-*) do not satisfy 1-hop drift coverage for containers."""
    policy_spec = "eidos/policies/pol-001.md"
    root = tmp_path / "policy"
    env = _diff_aware_env(
        root,
        monkeypatch,
        changed=["src/pkg/svc.py", policy_spec],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            policy_spec: ("old policy", "new updated policy"),
        },
        extra_files={policy_spec: "new updated policy"},
    )
    res = detect_drift(repo_root=root, eidos_dir=env)
    assert res.drift_detected is True
    assert "CNT-X" in res.touched_components
    assert any("CNT-X" in rem for rem in res.remediation_suggestions)


def test_trivial_system_spec_edit_does_not_clear_unmapped_code_drift(tmp_path, monkeypatch):
    """DLT-2026-051: trivial whitespace/comment edit to eidos/system.md does not clear unmapped_code_files drift."""
    unowned_tool = "src/unowned/tool.py"
    system_spec = "eidos/system.md"
    sys_base = "---\ntype: system/context\nid: SYS-TEST\ntitle: Test System\n---\n# System\n\nExisting prose.\n"
    sys_trivial = sys_base + "\n<!-- trivial comment only -->\n   \n"
    tool_code = "def unowned():\n    return 42\n"

    env = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=[unowned_tool, system_spec],
        versions={
            unowned_tool: (None, tool_code),
            system_spec: (sys_base, sys_trivial),
        },
        extra_files={unowned_tool: tool_code, system_spec: sys_trivial},
    )
    res = detect_drift(repo_root=tmp_path, eidos_dir=env)
    assert res.drift_detected is True
    assert unowned_tool in res.unmapped_code_files
    assert any(r["file"] == unowned_tool and r["rule"] == "trivial_spec_diff" for r in res.trivially_covered_files)


def test_deleted_unmapped_file_covered_by_substantive_container_spec_update(tmp_path, monkeypatch):
    """DLT-2026-051: deleting a file and removing its ownership from a container spec is covered by the substantive container spec edit."""
    deleted_file = "src/legacy/old_mod.py"
    spec_old = _SPEC_BASE.replace(
        "source_path: src/pkg\n",
        "source_path:\n  - src/pkg\n  - src/legacy/old_mod.py\n",
    )
    spec_new = _SPEC_BASE + "\nRemoved legacy module old_mod.py.\n"

    env = _diff_aware_env(
        tmp_path,
        monkeypatch,
        changed=[deleted_file, _SPEC_REL],
        versions={
            deleted_file: ("def legacy():\n    return 0\n", None),
            _SPEC_REL: (spec_old, spec_new),
        },
        spec_text=spec_new,
    )
    res = detect_drift(repo_root=tmp_path, eidos_dir=env)
    assert res.unmapped_code_files == []
    assert res.drift_detected is False


def test_1hop_neighbor_requires_symbol_anchor_for_public_api_addition(tmp_path, monkeypatch):
    """Verify DLT-2026-055 & INV-DRIFT-DIFF-AWARE-COVERAGE: adding public boundary symbols to an existing file requires symbol anchoring when covered only by a 1-hop neighbor spec."""
    cap_rel = "eidos/domains/core/capabilities/cap-x.md"
    cap_base = """---
type: product/capability
id: CAP-X-001
title: X Capability
domain: DOM-X
status: active
business:
  jtbd: Execute X
technical:
  containers:
    - CNT-X
---
# X Capability

Original capability prose.
"""
    cap_unanchored = cap_base + "\nUnrelated capability prose update that never mentions the new class.\n"
    cap_anchored = cap_base + "\nExposes the new `Foo` class and `Foo.run` method.\n"

    # 1. Unanchored 1-hop capability edit -> rejected with missing_anchor
    root_unanchored = tmp_path / "unanchored"
    env_unanchored = _diff_aware_env(
        root_unanchored,
        monkeypatch,
        changed=["src/pkg/svc.py", cap_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            cap_rel: (cap_base, cap_unanchored),
        },
        extra_files={cap_rel: cap_unanchored},
    )
    res_unanchored = detect_drift(repo_root=root_unanchored, eidos_dir=env_unanchored)
    assert res_unanchored.drift_detected is True
    assert [r["rule"] for r in res_unanchored.trivially_covered_files] == ["missing_anchor"]

    # 2. Anchored 1-hop capability edit naming Foo -> clean
    root_anchored = tmp_path / "anchored"
    env_anchored = _diff_aware_env(
        root_anchored,
        monkeypatch,
        changed=["src/pkg/svc.py", cap_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            cap_rel: (cap_base, cap_anchored),
        },
        extra_files={cap_rel: cap_anchored},
    )
    res_anchored = detect_drift(repo_root=root_anchored, eidos_dir=env_anchored)
    assert res_anchored.drift_detected is False
    assert res_anchored.trivially_covered_files == []


def test_dlt_2026_074_design_subgraph_inheritance_and_cross_client_flows():
    """Verify DLT-2026-074: _collect_design_subgraph traverses extends, design_system, and client flows."""
    from eidos.vcs.structural import _collect_design_subgraph

    entities = [
        {
            "id": "CLT-WEB",
            "type": "design/client",
            "file_path": "eidos/design/clients/web/client.md",
            "flows": ["FLOW-HANDOFF"],
        },
        {
            "id": "CLT-MOBILE",
            "type": "design/client",
            "file_path": "eidos/design/clients/mobile/client.md",
            "design_system": "DS-BRAND",
            "flows": ["FLOW-HANDOFF"],
        },
        {
            "id": "DS-BRAND",
            "type": "design/system",
            "file_path": "eidos/design/systems/brand/system.md",
            "extends": "DS-FOUNDATION",
        },
        {
            "id": "DS-FOUNDATION",
            "type": "design/system",
            "file_path": "eidos/design/systems/foundation/system.md",
            "tokens": {"manifest": "tokens.json"},
        },
        {
            "id": "UIC-BTN",
            "type": "design/ui-component",
            "file_path": "eidos/design/systems/foundation/components/btn.md",
            "design_system": "DS-FOUNDATION",
        },
        {
            "id": "FLOW-HANDOFF",
            "type": "design/flow",
            "file_path": "eidos/design/flows/handoff.md",
            "flow_type": "cross_client",
        },
    ]

    paths, sub_ids = _collect_design_subgraph(entities, {"CLT-WEB", "CLT-MOBILE"})
    assert {"CLT-WEB", "CLT-MOBILE", "DS-BRAND", "DS-FOUNDATION", "UIC-BTN", "FLOW-HANDOFF"}.issubset(sub_ids)
    assert "eidos/design/systems/foundation/tokens.json" in paths
    assert "eidos/design/flows/handoff.md" in paths


def test_dlt_2026_081_boundary_aware_symbol_anchoring(tmp_path, monkeypatch):
    """Verify DLT-2026-081: module-internal helper functions are covered by substantive 1-hop spec updates without forcing helper names into prose, while boundary exports require anchoring."""
    cap_rel = "eidos/domains/core/capabilities/cap-x.md"
    cap_base = """---
type: product/capability
id: CAP-X
title: X Capability
domain: DOM-CORE
status: active
business:
  jtbd: Execute X
technical:
  containers:
    - CNT-X
---
# X Capability

Original capability prose.
"""
    cap_substantive = cap_base + "\nEnhances payload checksum validation during execution.\n"

    # 1. Module-internal helper function in src/pkg/svc.py (no __all__, not __init__.py)
    # covered by a substantive 1-hop capability update without pasting helper_checksum_fn into prose -> clean!
    code_with_internal_helper = _CODE_OLD + "\ndef helper_checksum_fn(data):\n    return len(data)\n"
    root_internal = tmp_path / "internal_helper"
    env_internal = _diff_aware_env(
        root_internal,
        monkeypatch,
        changed=["src/pkg/svc.py", cap_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, code_with_internal_helper),
            cap_rel: (cap_base, cap_substantive),
        },
        extra_files={cap_rel: cap_substantive},
    )
    res_internal = detect_drift(repo_root=root_internal, eidos_dir=env_internal)
    assert res_internal.drift_detected is False
    assert res_internal.trivially_covered_files == []

    # 2. Boundary export via __all__ in src/pkg/svc.py covered only by unanchored 1-hop capability update -> missing_anchor!
    code_with_dunder_all = (
        '__all__ = ["existing", "exported_boundary_fn"]\n'
        + _CODE_OLD
        + "\ndef exported_boundary_fn(data):\n    return data\n"
    )
    root_boundary = tmp_path / "boundary_unanchored"
    env_boundary = _diff_aware_env(
        root_boundary,
        monkeypatch,
        changed=["src/pkg/svc.py", cap_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, code_with_dunder_all),
            cap_rel: (cap_base, cap_substantive),
        },
        extra_files={cap_rel: cap_substantive},
    )
    res_boundary = detect_drift(repo_root=root_boundary, eidos_dir=env_boundary)
    assert res_boundary.drift_detected is True
    assert [r["rule"] for r in res_boundary.trivially_covered_files] == ["missing_anchor"]

    # 3. Boundary export via __all__ anchored in 1-hop capability update -> clean!
    cap_anchored = cap_base + "\nExposes `exported_boundary_fn` for external callers.\n"
    root_boundary_ok = tmp_path / "boundary_anchored"
    env_boundary_ok = _diff_aware_env(
        root_boundary_ok,
        monkeypatch,
        changed=["src/pkg/svc.py", cap_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, code_with_dunder_all),
            cap_rel: (cap_base, cap_anchored),
        },
        extra_files={cap_rel: cap_anchored},
    )
    res_boundary_ok = detect_drift(repo_root=root_boundary_ok, eidos_dir=env_boundary_ok)
    assert res_boundary_ok.drift_detected is False
    assert res_boundary_ok.trivially_covered_files == []


def test_group_c1_inline_component_1hop_and_promoted_component_parent_container(tmp_path: Path, monkeypatch) -> None:
    """Verify C1: 1-hop neighborhood includes capabilities/contracts bound to matching CMP-* and parent CNT-* of CMP-*."""  # eidos:fixture
    cnt_rel = "eidos/architecture/containers/api.md"
    cnt_spec = """---
type: tech/container
id: CNT-API
title: API Container
container_type: service
runtime: Python 3.12
source_path: src/api
---
# API Container

Original container prose.
"""
    cmp_pay_rel = "eidos/architecture/components/pay.md"
    cmp_pay_spec = """---
type: tech/component
id: CMP-INLINE-PAY
title: Inline Payments
container: CNT-API
source_path: src/api/pay.py
---
# Inline Payments
"""
    dom_rel = "eidos/domains/core/domain.md"
    dom_spec = """---
type: product/domain
id: DOM-CORE
title: Core Domain
status: active
---
# Core Domain
"""
    cap_inline_rel = "eidos/domains/core/capabilities/cap-pay.md"
    cap_inline_old = """---
type: product/capability
id: CAP-PAY
title: Payment Capability
domain: DOM-CORE
status: active
business:
  personas: []
  jtbd: Process payments
technical:
  components:
    - CMP-INLINE-PAY
---
# Payment Capability

Original payment prose.
"""
    cap_inline_new = cap_inline_old + "\nUpdated payment retry handling in pay.py.\n"

    # 1. File owned by CMP-INLINE-PAY covered by 1-hop CAP-PAY bound to CMP-INLINE-PAY -> clean!
    ws1 = tmp_path / "c1_inline"
    env1 = _diff_aware_env(
        ws1,
        monkeypatch,
        changed=["src/api/pay.py", cap_inline_rel],
        versions={
            "src/api/pay.py": (
                "def pay(a: int) -> int:\n    return a\n",
                "def pay(a: int, b: int) -> int:\n    return a + b\n",
            ),
            cap_inline_rel: (cap_inline_old, cap_inline_new),
        },
        spec_text=cnt_spec,
        extra_files={
            cnt_rel: cnt_spec,
            cmp_pay_rel: cmp_pay_spec,
            dom_rel: dom_spec,
            cap_inline_rel: cap_inline_new,
            "src/api/pay.py": "def pay(a: int, b: int) -> int:\n    return a + b\n",
        },
    )
    res1 = detect_drift(repo_root=ws1, eidos_dir=env1)
    assert res1.drift_detected is False

    # 2. File owned by CMP-PROMOTED-AUTH (source_path: src/api/auth/**) covered by parent CNT-API or CAP bound to CNT-API -> clean!
    cmp_auth_rel = "eidos/architecture/components/auth.md"
    cmp_auth_spec = """---
type: tech/component
id: CMP-PROMOTED-AUTH
title: Promoted Auth
container: CNT-API
source_path: src/api/auth/**
---
# Promoted Auth
"""
    cap_cnt_rel = "eidos/domains/core/capabilities/cap-api.md"
    cap_cnt_old = """---
type: product/capability
id: CAP-API
title: API Capability
domain: DOM-CORE
status: active
business:
  personas: []
  jtbd: Serve API
technical:
  containers:
    - CNT-API
---
# API Capability

Original API capability prose.
"""
    cap_cnt_new = cap_cnt_old + "\nUpdated login token validation in login.py.\n"

    ws2 = tmp_path / "c1_promoted_parent"
    env2 = _diff_aware_env(
        ws2,
        monkeypatch,
        changed=["src/api/auth/login.py", cap_cnt_rel],
        versions={
            "src/api/auth/login.py": (
                "def login(u: str) -> bool:\n    return True\n",
                "def login(u: str, mfa: str) -> bool:\n    return True\n",
            ),
            cap_cnt_rel: (cap_cnt_old, cap_cnt_new),
        },
        spec_text=cnt_spec,
        extra_files={
            cnt_rel: cnt_spec,
            cmp_pay_rel: cmp_pay_spec,
            cmp_auth_rel: cmp_auth_spec,
            dom_rel: dom_spec,
            cap_cnt_rel: cap_cnt_new,
            "src/api/pay.py": "def pay(a: int) -> int:\n    return a\n",
            "src/api/auth/login.py": "def login(u: str, mfa: str) -> bool:\n    return True\n",
        },
    )
    res2 = detect_drift(repo_root=ws2, eidos_dir=env2)
    assert res2.drift_detected is False


def test_dlt_2026_113_body_only_attribution_strict_mode_and_stale_removed_symbols(tmp_path: Path, monkeypatch) -> None:
    """Verify DLT-2026-113-HARDEN-SPEC-B4EE:
    1. touched_components, structural_code_files, and body_only_code_files on body-only edits.
    2. detect_drift(..., strict=True) and `eidos drift --strict --json` gating on body-only edits.
    3. stale_removed_symbol rejection when a deleted public symbol remains referenced in the owning spec.
    """  # eidos:fixture
    import subprocess

    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.vcs.drift import detect_drift

    repo = tmp_path / "harden_drift_repo"
    init_repository(repo, title="harden-drift")
    eidos_dir = repo / "eidos"

    src_dir = repo / "src" / "app"
    src_dir.mkdir(parents=True, exist_ok=True)
    svc_file = src_dir / "service.py"
    svc_file.write_text(
        "def keep_public(x: int) -> int:\n"
        "    return x + 1\n\n"
        "def legacy_helper(y: str) -> str:\n"
        "    return y.strip()\n",
        encoding="utf-8",
    )

    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    cnt_dir.mkdir(parents=True, exist_ok=True)
    cmp_dir.mkdir(parents=True, exist_ok=True)

    (cnt_dir / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n"
        "# Container: App\n",
        encoding="utf-8",
    )
    cmp_file = cmp_dir / "service.md"
    cmp_file.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-SERVICE\n"
        "title: Service Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app/service.py\n"
        "---\n"
        "# Component: Service\n\n"
        "## Public Surface\n"
        "* `keep_public(x: int) -> int`\n"
        "* `legacy_helper(y: str) -> str`\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@eidos.dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial baseline"], cwd=repo, check=True, capture_output=True)

    # 1. Body-only edit populates touched_components and body_only_code_files, and is clean in default mode
    svc_file.write_text(
        "def keep_public(x: int) -> int:\n"
        "    return x + 42\n\n"
        "def legacy_helper(y: str) -> str:\n"
        "    return y.strip()\n",
        encoding="utf-8",
    )
    res_default = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir, strict=False)
    assert res_default.is_clean is True
    assert res_default.classification.code_files == ["src/app/service.py"]
    assert res_default.structural_code_files == []
    assert res_default.body_only_code_files == ["src/app/service.py"]
    assert "CMP-SERVICE" in res_default.touched_components

    # 2. Strict mode flags uncovered body-only edit as drift (both Python API and CLI --strict --json)
    res_strict = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir, strict=True)
    assert res_strict.is_clean is False
    assert res_strict.drift_detected is True
    assert any("--strict" in step for step in res_strict.remediation_suggestions)

    runner = CliRunner()
    with monkeypatch.context() as m:
        m.chdir(repo)
        cli_res = runner.invoke(app, ["drift", "--uncommitted", "--strict", "--json"])
        cli_rich = runner.invoke(app, ["drift", "--uncommitted", "--strict"])
    assert cli_res.exit_code == 1
    assert cli_rich.exit_code == 1
    assert "0 structural, 1 body-only" in cli_rich.stdout
    payload = orjson.loads(cli_res.stdout)
    assert payload["is_clean"] is False
    assert payload["structural_code_files"] == []
    assert payload["body_only_code_files"] == ["src/app/service.py"]
    assert "CMP-SERVICE" in payload["touched_components"]

    # 3. Renaming/removing a public symbol while leaving it in the owning spec fails with stale_removed_symbol
    svc_file.write_text(
        "def keep_public(x: int) -> int:\n"
        "    return x + 1\n\n"
        "def replacement_helper(y: str) -> str:\n"
        "    return y.strip()\n",
        encoding="utf-8",
    )
    cmp_file.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-SERVICE\n"
        "title: Service Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app/service.py\n"
        "---\n"
        "# Component: Service\n\n"
        "Updated prose in owning spec without removing deleted symbol.\n\n"
        "## Public Surface\n"
        "* `keep_public(x: int) -> int`\n"
        "* `replacement_helper(y: str) -> str`\n"
        "* `legacy_helper(y: str) -> str`\n",
        encoding="utf-8",
    )
    res_stale = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert res_stale.is_clean is False
    assert any(
        tc.get("file") == "src/app/service.py"
        and tc.get("rule") == "stale_removed_symbol"
        and tc.get("additions") == ["removed 'legacy_helper'"]
        for tc in res_stale.trivially_covered_files
    )

    # Removing the deleted symbol from the owning spec resolves both drift and SpecValidator Public Surface check
    cmp_file.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-SERVICE\n"
        "title: Service Component\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/app/service.py\n"
        "---\n"
        "# Component: Service\n\n"
        "## Public Surface\n"
        "* `keep_public(x: int) -> int`\n"
        "* `replacement_helper(y: str) -> str`\n",
        encoding="utf-8",
    )
    res_cleaned = detect_drift(repo, uncommitted=True, eidos_dir=eidos_dir)
    assert res_cleaned.is_clean is True


def test_ts_and_js_exported_variable_public_surface_drift(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "ts_js_drift"
    init_repository(repo, title="ts-js-drift")
    src = repo / "src"
    src.mkdir()
    for ext, name in (("ts", "DATA"), ("tsx", "VIEW"), ("js", "JS_DATA"), ("jsx", "JSX_VIEW")):
        (src / f"app.{ext}").write_text(f"export const {name} = 1;\n", encoding="utf-8")
    containers = repo / "eidos/architecture/containers"
    components = repo / "eidos/architecture/components"
    containers.mkdir(parents=True, exist_ok=True)
    components.mkdir(parents=True, exist_ok=True)
    (containers / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: TypeScript / JavaScript\nsource_path: src\n---\n# App\n",
        encoding="utf-8",
    )
    spec = components / "app.md"
    spec.write_text(
        "---\ntype: tech/component\nid: CMP-APP\ntitle: App\ncontainer: CNT-APP\n"
        "status: active\nsource_path: src\n---\n# App\n\n## Public Surface\n* `DATA`\n* `VIEW`\n* `JS_DATA`\n* `JSX_VIEW`\n",
        encoding="utf-8",
    )
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "dev@eidos.dev"],
        ["config", "user.name", "Dev"],
        ["add", "."],
        ["commit", "-qm", "baseline"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    spec.write_text(spec.read_text(encoding="utf-8") + "\nMore detail.\n", encoding="utf-8")
    with monkeypatch.context() as m:
        m.chdir(repo)
        result = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert result.exit_code == 0, result.stdout
        assert orjson.loads(result.stdout)["is_clean"]
        spec.write_text(spec.read_text(encoding="utf-8") + "* `MISSING_DATA`\n", encoding="utf-8")
        result = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert result.exit_code != 0
        assert "MISSING_DATA" in result.stdout


def test_php_public_surface_validation_declaration_drift_and_disabled_test_rejection(tmp_path: Path) -> None:
    """Verify INV-PHP-VALIDATION-AND-DRIFT-TRACEABILITY: PHP namespace-qualified Public Surface collision detection, declaration-level drift, and disabled/ambiguous PHPUnit/Pest test rejection."""
    import os
    import subprocess as sp

    from eidos.core.spec.validator import SpecValidator
    from eidos.vcs.drift import detect_drift

    repo = tmp_path / "php_drift"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cap_dir = eidos_dir / "domains" / "billing" / "capabilities"
    src_dir = repo / "src" / "Billing"
    tests_dir = repo / "tests"
    for d in (cnt_dir, cap_dir, src_dir, tests_dir):
        d.mkdir(parents=True)

    inv_ok = "INV" + "-PHP-TRACE-OK"
    inv_skip = "INV" + "-PHP-TRACE-SKIP"

    (eidos_dir / "domains" / "billing" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\nclassification: core\n---\n# Billing\n",
        encoding="utf-8",
    )
    (src_dir / "Service.php").write_text(
        "<?php\n"
        "namespace Alpha { class Worker { public function run(): int { return 1; } } }\n"
        "namespace Beta { class Worker { public function run(): int { return 2; } } }\n",
        encoding="utf-8",
    )
    (tests_dir / "BillingTest.php").write_text(
        "<?php\n"
        "namespace Tests\\Billing;\n"
        "class BillingTest {\n"
        "    public function testActive(): void {\n"
        f"        // {inv_ok}\n"
        "    }\n"
        "    public function testSkipped(): void {\n"
        f"        // {inv_skip}\n"
        "        $this->markTestSkipped('disabled');\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    cnt_spec = cnt_dir / "billing.md"
    cnt_spec.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: PHP 8.4\n"
        "source_path: src/Billing\n"
        "---\n"
        "# Billing\n\n"
        "## Public Surface\n"
        "* `Worker::run()`\n",
        encoding="utf-8",
    )
    cap_spec = cap_dir / "invoicing.md"
    cap_spec.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-INVOICING\n"
        "title: Invoicing\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-BILLING\n"
        "  invariants:\n"
        f"    - id: {inv_ok}\n"
        "      rule: Active PHPUnit test satisfies invariant.\n"
        "      test_binding: tests/BillingTest.php::Tests\\Billing\\BillingTest::testActive\n"
        f"    - id: {inv_skip}\n"
        "      rule: Unconditionally skipped PHPUnit test must not satisfy invariant.\n"
        "      test_binding: tests/BillingTest.php::Tests\\Billing\\BillingTest::testSkipped\n"
        "---\n# Invoicing\n",
        encoding="utf-8",
    )

    # 1. Ambiguous short PHP Public Surface (`Worker::run`) and disabled PHPUnit test MUST fail SpecValidator
    vreport = SpecValidator().validate_directory(eidos_dir)
    assert any("Worker::run" in msg and "ambiguous" in msg for msg in vreport.broken_references)
    assert any(inv_skip in msg for msg in vreport.broken_references)
    assert not any(inv_ok in msg for msg in vreport.broken_references)

    # 2. Disambiguate Public Surface with namespace-qualified declarations and remove disabled invariant -> clean
    cnt_spec.write_text(
        cnt_spec.read_text(encoding="utf-8").replace(
            "`Worker::run()`", "`Alpha\\Worker::run()`, `Beta\\Worker::run()`"
        ),
        encoding="utf-8",
    )
    cap_spec.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-INVOICING\n"
        "title: Invoicing\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-BILLING\n"
        "  invariants:\n"
        f"    - id: {inv_ok}\n"
        "      rule: Active PHPUnit test satisfies invariant.\n"
        "      test_binding: tests/BillingTest.php::Tests\\Billing\\BillingTest::testActive\n"
        "---\n# Invoicing\n",
        encoding="utf-8",
    )
    vreport_clean = SpecValidator().validate_directory(eidos_dir)
    assert vreport_clean.is_clean, (vreport_clean.schema_errors, vreport_clean.broken_references)

    # 3. Git drift: body-only PHP edit is non-structural; public signature change triggers structural drift
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@e.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@e.com",
    }
    sp.run(["git", "init", "-b", "main"], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "baseline"], cwd=repo, env=git_env, check=True, capture_output=True)

    # Body-only edit -> clean
    (src_dir / "Service.php").write_text(
        "<?php\n"
        "namespace Alpha { class Worker { public function run(): int { return 42; } } }\n"
        "namespace Beta { class Worker { public function run(): int { return 2; } } }\n",
        encoding="utf-8",
    )
    body_drift = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert body_drift.is_clean is True, body_drift.validation_errors
    assert "src/Billing/Service.php" in body_drift.body_only_code_files

    # Public signature edit -> structural drift detected
    (src_dir / "Service.php").write_text(
        "<?php\n"
        "namespace Alpha { class Worker { public function run(int $x): int { return $x; } } }\n"
        "namespace Beta { class Worker { public function run(): int { return 2; } } }\n",
        encoding="utf-8",
    )
    sig_drift = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert sig_drift.drift_detected is True
    assert "src/Billing/Service.php" in sig_drift.structural_code_files

    # 4. Phantom `final` / `protected` PHP Public Surface declarations MUST NOT be silently ignored
    cnt_spec.write_text(
        cnt_spec.read_text(encoding="utf-8")
        + "* `final class Alpha\\MissingClass`\n* `protected function Alpha\\Worker::missingMethod()`\n",
        encoding="utf-8",
    )
    vreport_phantom = SpecValidator().validate_directory(eidos_dir)
    assert any("Alpha\\MissingClass" in msg for msg in vreport_phantom.broken_references)
    assert any("Alpha\\Worker::missingMethod" in msg for msg in vreport_phantom.broken_references)

    # 5. Mixed-language container (PHP + TS) validates unambiguous PHP Class::method alongside TS symbols
    (src_dir / "widget.ts").write_text("export function renderWidget(): string { return 'ok'; }\n", encoding="utf-8")
    (src_dir / "Service.php").write_text(
        "<?php\nnamespace Alpha { class Invoice { public function charge(): int { return 1; } } }\n",
        encoding="utf-8",
    )
    cnt_spec.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: PHP 8.4\n"
        "source_path: src/Billing\n"
        "---\n"
        "# Billing\n\n"
        "## Public Surface\n"
        "* `Invoice::charge()`, `renderWidget()`\n",
        encoding="utf-8",
    )
    vreport_mixed = SpecValidator().validate_directory(eidos_dir)
    assert vreport_mixed.is_clean, (vreport_mixed.schema_errors, vreport_mixed.broken_references)

    # 6. `stale_removed_symbol` catches deleted PHP Class::method left behind in the spec
    (src_dir / "widget.ts").unlink()
    (src_dir / "Service.php").write_text(
        "<?php\nnamespace Alpha { class Invoice { public function charge(): int { return 1; } } }\n",
        encoding="utf-8",
    )
    cnt_spec.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: PHP 8.4\n"
        "source_path: src/Billing\n"
        "---\n"
        "# Billing\n\n"
        "Documents `Alpha\\Invoice::charge()`.\n",
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "php invoice baseline"], cwd=repo, env=git_env, check=True, capture_output=True)

    (src_dir / "Service.php").write_text(
        "<?php\nnamespace Alpha { class Invoice { public function refund(): int { return 0; } } }\n",
        encoding="utf-8",
    )
    cnt_spec.write_text(
        cnt_spec.read_text(encoding="utf-8") + "\nAdded `Alpha\\Invoice::refund()`.\n",
        encoding="utf-8",
    )
    stale_drift = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert stale_drift.drift_detected is True
    assert any(
        r.get("file") == "src/Billing/Service.php" and r.get("rule") == "stale_removed_symbol"
        for r in stale_drift.trivially_covered_files
    )

    # 7. Enabled PHP test missing the bound INV-* token fails SpecValidator, and raw-string invariant verifier
    #    enforces enabled-only PHP matching for both file-level test_binding and suite-wide scan
    from eidos.vcs.invariants import _verify_single_invariant

    inv_missing_tok = "INV" + "-PHP-MISSING-TOK"
    cap_spec.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-INVOICING\n"
        "title: Invoicing\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-BILLING\n"
        "  invariants:\n"
        f"    - id: {inv_missing_tok}\n"
        "      rule: Bound PHP test must contain the invariant token.\n"
        "      test_binding: tests/BillingTest.php::Tests\\Billing\\BillingTest::testActive\n"
        "---\n# Invoicing\n",
        encoding="utf-8",
    )
    vreport_missing_tok = SpecValidator().validate_directory(eidos_dir)
    assert any(inv_missing_tok in msg for msg in vreport_missing_tok.broken_references)

    raw_php_test = (tests_dir / "BillingTest.php").read_text(encoding="utf-8")
    raw_map = {"tests/BillingTest.php": raw_php_test}
    assert _verify_single_invariant(inv_ok, "tests/BillingTest.php", repo, raw_map, {}) == ["tests/BillingTest.php"]
    assert _verify_single_invariant(inv_skip, "tests/BillingTest.php", repo, raw_map, {}) == []
    assert _verify_single_invariant(inv_ok, None, repo, raw_map, {}) == ["tests/BillingTest.php"]
    assert _verify_single_invariant(inv_skip, None, repo, raw_map, {}) == []


def test_drift_report_helpers_and_cli_rich_output(tmp_path):
    """Cover vcs/report.py remediation/summary helpers and cli/drift_commands.py Rich terminal branches."""  # eidos:fixture
    import subprocess
    from types import SimpleNamespace

    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.vcs.report import generate_remediation_prompt

    # 1. vcs/report.py: generate_remediation_prompt for code drift vs non-code schema/invariant/orphan drift
    res_code = SimpleNamespace(
        code_files=["src/app.py"],
        validation_passed=True,
        validation_errors=[],
        uncovered_invariants=[],
        orphan_invariants=[],
        remediation_suggestions=["Update CNT-APP"],
    )
    prompt_code = generate_remediation_prompt(res_code)
    assert "Modified Source Code Files" in prompt_code and "Update CNT-APP" in prompt_code

    res_schema_only = SimpleNamespace(
        code_files=[],
        classification=SimpleNamespace(code_files=[]),
        validation_passed=False,
        validation_errors=["bad schema"],
        uncovered_invariants=[
            SimpleNamespace(
                invariant_id="INV-BRK-1",
                spec_path="eidos/policies/pol.md",
                test_binding="tests/t.py::test_1",
            )
        ],
        orphan_invariants=[("INV-ORPHAN-1", "tests/t.py:1")],
        remediation_suggestions=["Fix schema"],
    )
    prompt_schema = generate_remediation_prompt(res_schema_only)
    assert "Non-Code Drift / Governance Verification Failures" in prompt_schema
    assert "Validation error: bad schema" in prompt_schema
    assert "Broken invariant binding: `INV-BRK-1`" in prompt_schema
    assert "Orphan invariant reference: `INV-ORPHAN-1`" in prompt_schema

    # 2. cli/drift_commands.py: invoke `eidos drift --uncommitted --path <eidos_dir>` without --json on a drifting repo
    repo = tmp_path / "drift_cli_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    svc_dir = repo / "src" / "svc"
    tests_dir = repo / "tests"
    for d in (cnt_dir, svc_dir, tests_dir):
        d.mkdir(parents=True)
    (cnt_dir / "cnt.md").write_text(
        "---\ntype: tech/container\nid: CNT-CLI\ntitle: CLI\ncontainer_type: service\nruntime: Python\nsource_path: src/svc\n---\n# CLI\n",
        encoding="utf-8",
    )
    code_f = svc_dir / "mod.py"
    code_f.write_text("def a():\n    return 1\n", encoding="utf-8")
    (tests_dir / "test_mod.py").write_text(
        "def test_orphan():\n    # INV-ORPHAN-999\n    assert True\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    # Introduce uncommitted structural code addition + invalid spec so Rich output renders drift + validation errors
    code_f.write_text("def a():\n    return 1\n\ndef b():\n    return 2\n", encoding="utf-8")
    (cnt_dir / "broken.md").write_text("---\ntype: tech/container\nid: INVALID_ID\n---\n# Broken\n", encoding="utf-8")

    runner = CliRunner()
    res_cli = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert res_cli.exit_code == 1
    assert "DRIFT DETECTED" in res_cli.output
    assert "Specification Schema Errors" in res_cli.output

    # 3. vcs/diff.py: collect_polyglot_test_files, _resolve_base_and_merge_base fallback scan & shallow error, get_git_diff_files errors
    import pytest

    import eidos.vcs.drift as drift_mod
    from eidos.vcs.diff import (
        GitResolutionError,
        _resolve_base_and_merge_base,
        collect_polyglot_test_files,
        get_git_diff_files,
    )
    from eidos.vcs.invariants import (
        _verify_single_invariant,
        detect_orphan_invariants,
        extract_invariants_and_verify,
        get_living_specs_catalog,
    )

    assert collect_polyglot_test_files(tmp_path / "does_not_exist_dir") == {}
    poly_tests = collect_polyglot_test_files(repo)
    assert "tests/test_mod.py" in poly_tests

    with pytest.raises(GitResolutionError, match="Cannot resolve base Git reference"):
        get_git_diff_files(repo, base_ref="nonexistent-base-ref")
    with pytest.raises(GitResolutionError, match="Cannot resolve head Git reference"):
        get_git_diff_files(repo, base_ref="main", head_ref="nonexistent-head-ref")
    assert isinstance(get_git_diff_files(repo, merge_base="HEAD"), list)

    # _resolve_base_and_merge_base fallback scan when first candidate has no merge-base and .git/shallow exists
    (repo / ".git" / "shallow").write_text("deadbeef\n", encoding="utf-8")
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(drift_mod, "_resolve_base_ref", lambda _r, _b=None: None, raising=False)
            mp.setattr(
                drift_mod,
                "_resolve_merge_base",
                lambda _r, _b, _h="HEAD", fail_loudly=False: None,
                raising=False,
            )
            with pytest.raises(GitResolutionError, match="shallow clone"):
                _resolve_base_and_merge_base(repo, base_ref=None, head_ref="HEAD")
            mp.setattr(drift_mod, "_resolve_base_ref", lambda _r, _b=None: "origin/main", raising=False)
            with pytest.raises(GitResolutionError, match="shallow clone"):
                _resolve_base_and_merge_base(repo, base_ref=None, head_ref="HEAD")
    finally:
        (repo / ".git" / "shallow").unlink(missing_ok=True)

    # 4. vcs/invariants.py: uncached string path in _verify_single_invariant & detect_orphan_invariants
    (cnt_dir / "broken.md").unlink()
    pol_p = eidos_dir / "policies" / "pol_inv.md"
    pol_p.parent.mkdir(parents=True, exist_ok=True)
    pol_p.write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-INV-1\n"
        "title: Inv Pol\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-UNCACHED-1\n"
        "    rule: Qualified func match\n"
        "    test_binding: tests/test_mod.py::test_orphan\n"
        "  - id: INV-UNCACHED-FILE\n"
        "    rule: File-level match\n"
        "    test_binding: tests/test_mod.py\n"
        "  - id: INV-UNCACHED-MISS\n"
        "    rule: Missing func\n"
        "    test_binding: tests/test_mod.py::test_missing_fn\n"
        "---\n"
        "# Inv Pol\n",
        encoding="utf-8",
    )
    (tests_dir / "test_mod.py").write_text(
        "def test_orphan():\n    # INV-UNCACHED-1\n    # INV-UNCACHED-FILE\n    assert True\n",
        encoding="utf-8",
    )
    traces = extract_invariants_and_verify(eidos_dir, repo)
    by_id = {t.invariant_id: t for t in traces}
    assert by_id["INV-UNCACHED-1"].has_test_coverage is True
    assert by_id["INV-UNCACHED-FILE"].has_test_coverage is True
    assert by_id["INV-UNCACHED-MISS"].has_test_coverage is False

    # Call _verify_single_invariant with uncached string dict (uses_cached_entries=False) and missing entry on disk
    str_map: dict[str, object] = {"tests/other.py": "def test_other(): pass\n"}
    matched_disk_str = _verify_single_invariant(
        iid="INV-UNCACHED-1",
        tb="tests/test_mod.py::test_orphan",
        repo_root=repo,
        all_tests_content=str_map,
        inv_to_test_funcs={},
        ast_idx=None,
    )
    assert "tests/test_mod.py::test_orphan" in matched_disk_str
    matched_file_str = _verify_single_invariant(
        iid="INV-UNCACHED-FILE",
        tb="tests/test_mod.py",
        repo_root=repo,
        all_tests_content=str_map,
        inv_to_test_funcs={},
        ast_idx=None,
    )
    assert "tests/test_mod.py" in matched_file_str
    matched_no_tb = _verify_single_invariant(
        iid="INV-UNCACHED-1",
        tb=None,
        repo_root=repo,
        all_tests_content=str_map,
        inv_to_test_funcs={},
        ast_idx=None,
    )
    assert "tests/test_mod.py" in matched_no_tb

    # Also test _verify_single_invariant with empty dict (uses_cached_entries=True, loads from disk)
    assert "tests/test_mod.py::test_orphan" in _verify_single_invariant(
        iid="INV-UNCACHED-1",
        tb="tests/test_mod.py::test_orphan",
        repo_root=repo,
        all_tests_content={},
        inv_to_test_funcs={},
        ast_idx=None,
    )

    # Call detect_orphan_invariants on a file that mixes # eidos:fixture and a non-fixture function with an orphan
    mixed_orphans = detect_orphan_invariants(
        repo,
        {"INV-UNCACHED-1", "INV-UNCACHED-FILE", "INV-UNCACHED-MISS"},
        all_tests_content={
            "tests/test_mixed.py": (
                "def test_fixture_fn():\n"
                '    """Fixture docstring."""  # eidos:fixture\n'
                "    x = 'INV-SYNTHETIC-111'\n"
                "\n"
                "def test_real_orphan_fn():\n"
                "    # INV-REAL-ORPHAN-222\n"
                "    assert True\n"
            )
        },
    )
    orphan_ids = {oid for oid, _ in mixed_orphans}
    assert "INV-SYNTHETIC-111" not in orphan_ids
    assert "INV-REAL-ORPHAN-222" in orphan_ids
    assert get_living_specs_catalog(tmp_path / "missing_eidos") == {
        "capabilities": [],
        "components": [],
        "contracts": [],
        "policies": [],
    }

    # Exercise _get_file_versions with uncommitted=False (lines 764-778) and _resolve_merge_base fail_loudly (94-97)
    from eidos.vcs.diff import GitResolutionError, _get_file_versions, _resolve_merge_base

    old_v, new_v = _get_file_versions(repo, "src/svc/mod.py", base_ref="main", head_ref="HEAD", uncommitted=False)
    assert old_v is not None and new_v is not None
    old_miss, new_miss = _get_file_versions(
        repo, "src/svc/nonexistent.py", base_ref="main", head_ref="HEAD", uncommitted=False
    )
    assert old_miss is None and new_miss is None
    assert _get_file_versions(repo, "src/svc/mod.py", base_ref=None, head_ref="HEAD", uncommitted=False)[0] is not None
    no_git_dir = tmp_path / "no_git_dir"
    no_git_dir.mkdir(exist_ok=True)
    assert _get_file_versions(no_git_dir, "src/svc/mod.py", base_ref=None, head_ref="HEAD", uncommitted=False) == (
        None,
        None,
    )
    assert _resolve_merge_base(repo, "nonexistent-branch-xyz", "HEAD", fail_loudly=False) is None
    with pytest.raises(GitResolutionError, match="Cannot find merge base"):
        _resolve_merge_base(repo, "nonexistent-branch-xyz", "HEAD", fail_loudly=True)
    with pytest.raises(GitResolutionError, match="Failed to execute git diff"):
        get_git_diff_files(repo, base_ref="main", merge_base="invalid-merge-base-999")


def test_drift_cross_layer_review_advisory(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-DRIFT-CROSS-LAYER-REVIEW: 1-hop cross-layer ripple nudges in detect_drift and eidos drift."""
    import subprocess

    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.vcs.cross_layer import _detect_spec_trigger
    from eidos.vcs.drift import detect_drift

    repo = tmp_path / "cross_layer_repo"
    init_repository(repo, title="cross-layer-test")
    eidos_dir = repo / "eidos"

    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    ctr_dir = eidos_dir / "architecture" / "contracts"
    dom_dir = eidos_dir / "domains" / "security"
    cap_dir = dom_dir / "capabilities"
    for d in (cnt_dir, cmp_dir, ctr_dir, cap_dir, repo / "src" / "auth", repo / "src" / "ci"):
        d.mkdir(parents=True, exist_ok=True)

    (dom_dir / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-SECURITY\ntitle: Security Domain\nstatus: active\nclassification: core\n---\n# Security Domain\n",
        encoding="utf-8",
    )
    cnt_auth = cnt_dir / "auth.md"
    cnt_auth.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-AUTH\n"
        "title: Auth Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Go 1.23\n"
        "source_path: src/auth\n"
        "contracts:\n"
        "  provides:\n"
        "    - CTR-SSO\n"
        "---\n# Container: Auth\n",
        encoding="utf-8",
    )
    cnt_ci = cnt_dir / "ci.md"
    cnt_ci.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CI\n"
        "title: CI Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/ci\n"
        "contracts:\n"
        "  consumes:\n"
        "    - CTR-SSO\n"
        "---\n# Container: CI\n",
        encoding="utf-8",
    )
    ctr_sso = ctr_dir / "sso.md"
    ctr_sso.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-SSO\n"
        "title: SSO Contract\n"
        "status: active\n"
        "version: '1.0.0'\n"
        "container: CNT-AUTH\n"
        "protocol: rest_http\n"
        "---\n# Contract: SSO\n",
        encoding="utf-8",
    )
    cmp_vault = cmp_dir / "vault.md"
    vault_base = (
        "---\n"
        "type: tech/component\n"
        "id: CMP-VAULT\n"
        "title: Vault Integration\n"
        "status: active\n"
        "version: '1.0.0'\n"
        "container: CNT-AUTH\n"
        "decisions:\n"
        "  - id: DEC-VAULT-OIDC\n"
        "    title: OIDC Token Binding\n"
        "    decision: Issue short-lived OIDC tokens.\n"
        "    rationale: Avoid static credentials.\n"
        "---\n# Component: Vault Integration\n\nInitial prose.\n"
    )
    cmp_vault.write_text(vault_base, encoding="utf-8")
    (cmp_dir / "unrelated.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-UNRELATED\n"
        "title: Unrelated Helper\n"
        "status: active\n"
        "container: CNT-AUTH\n"
        "---\n# Component: Unrelated Helper\n\nNo shared contract or decision citation.\n",
        encoding="utf-8",
    )
    (cmp_dir / "keycloak.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-KEYCLOAK\n"
        "title: Keycloak Workforce\n"
        "status: active\n"
        "container: CNT-CI\n"
        "---\n# Component: Keycloak Workforce\n\nAligns token claims with DEC-VAULT-OIDC.\n",
        encoding="utf-8",
    )
    (cmp_dir / "deprecated.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DEPRECATED\n"
        "title: Retired Legacy Auth\n"
        "status: deprecated\n"
        "container: CNT-AUTH\n"
        "---\n# Component: Retired Legacy Auth\n\nMentions DEC-VAULT-OIDC historically.\n",
        encoding="utf-8",
    )
    (cap_dir / "sso.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-SSO\n"
        "title: Single Sign-On\n"
        "domain: DOM-SECURITY\n"
        "status: active\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-AUTH\n"
        "  components:\n"
        "    - CMP-VAULT\n"
        "  contracts:\n"
        "    - CTR-SSO\n"
        "---\n# Capability: Single Sign-On\n",
        encoding="utf-8",
    )

    def _git(*args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
        return proc.stdout.strip()

    _git("init", "-b", "main")
    _git("config", "user.email", "dev@eidos.dev")
    _git("config", "user.name", "Dev")
    _git("add", ".")
    _git("commit", "-m", "chore: initial living specs")
    base_sha = _git("rev-parse", "HEAD")

    # 1. Prose-only edit produces no cross_layer_review nudges
    cmp_vault.write_text(vault_base + "\nClarified non-semantic prose.\n", encoding="utf-8")
    res_prose = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_prose.is_clean is True, (
        res_prose.validation_errors,
        res_prose.uncovered_invariants,
        res_prose.orphan_invariants,
    )
    assert res_prose.cross_layer_review == []

    # 2. Brand-new spec with a decision produces no cross_layer_review nudges
    cmp_vault.write_text(vault_base, encoding="utf-8")
    cmp_new = cmp_dir / "brand_new.md"
    cmp_new.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BRAND-NEW\n"
        "title: Brand New\n"
        "status: active\n"
        "container: CNT-AUTH\n"
        "decisions:\n"
        "  - id: DEC-BRAND-NEW\n"
        "    title: Initial\n"
        "    decision: Start fresh.\n"
        "    rationale: New component.\n"
        "---\n# Brand New\n",
        encoding="utf-8",
    )
    res_new = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_new.is_clean is True
    assert res_new.cross_layer_review == []
    cmp_new.unlink()

    # 3. Malformed YAML on modified spec does NOT emit a false "removed" trigger
    assert _detect_spec_trigger("eidos/architecture/components/vault.md", vault_base, "---\n: [broken\n---\n") is None

    # 4. Semantic DEC-* modification + version bump on CMP-VAULT surfaces priority-ranked 1-hop neighbors
    vault_v2 = vault_base.replace("version: '1.0.0'", "version: '1.1.0'").replace(
        "Issue short-lived OIDC tokens.",
        "Issue short-lived OIDC tokens bound to job SHA.",
    )
    cmp_vault.write_text(vault_v2, encoding="utf-8")
    res_mod = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_mod.is_clean is True
    assert res_mod.drift_detected is False

    by_id = {item["target_id"]: item for item in res_mod.cross_layer_review}
    assert by_id["CMP-KEYCLOAK"]["relationship"] == "direct_reference"
    assert "DEC-VAULT-OIDC" in by_id["CMP-KEYCLOAK"]["reason"]
    assert by_id["CTR-SSO"]["relationship"] == "contract_neighbor"
    assert by_id["CNT-CI"]["relationship"] == "shared_contract_sibling"
    assert by_id["CNT-AUTH"]["relationship"] == "owning_container"
    assert by_id["CAP-SSO"]["relationship"] == "bound_capability"
    # Priority ordering: direct_reference comes before contract_neighbor, shared_contract_sibling, owning_container, bound_capability
    ordered_ids = [item["target_id"] for item in res_mod.cross_layer_review]
    assert ordered_ids.index("CMP-KEYCLOAK") < ordered_ids.index("CTR-SSO") < ordered_ids.index("CNT-CI")
    assert ordered_ids.index("CNT-CI") < ordered_ids.index("CNT-AUTH") < ordered_ids.index("CAP-SSO")
    # Self, unrelated same-container sibling, and deprecated targets are excluded
    assert "CMP-VAULT" not in by_id
    assert "CMP-UNRELATED" not in by_id
    assert "CMP-DEPRECATED" not in by_id
    # Trigger metadata records exact changes
    trig_changes = by_id["CMP-KEYCLOAK"]["triggers"][0]["changes"]
    assert "version:1.0.0->1.1.0" in trig_changes
    assert "decision_modified:DEC-VAULT-OIDC" in trig_changes

    # 5. CLI --json, Rich output, and --fail-on-warnings remain strictly non-blocking (exit code 0)
    runner = CliRunner()
    monkeypatch.chdir(repo)
    cli_json = runner.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--json"])
    assert cli_json.exit_code == 0, cli_json.stdout
    payload = orjson.loads(cli_json.stdout)
    assert payload["is_clean"] is True
    assert any(x["target_id"] == "CMP-KEYCLOAK" for x in payload["cross_layer_review"])

    cli_rich = runner.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings"])
    assert cli_rich.exit_code == 0, cli_rich.stdout
    norm_rich = " ".join(cli_rich.stdout.split())
    assert "Cross-Layer Specs to Review (Advisory):" in norm_rich
    assert "CMP-KEYCLOAK" in norm_rich
    assert "CTR-SSO" in norm_rich

    # 6. Also editing CTR-SSO excludes CTR-SSO from targets and triggers CTR-* -> CNT-* neighbor nudges
    ctr_sso.write_text(
        ctr_sso.read_text(encoding="utf-8").replace("version: '1.0.0'", "version: '2.0.0'"), encoding="utf-8"
    )
    res_both = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    both_ids = {item["target_id"]: item for item in res_both.cross_layer_review}
    assert "CTR-SSO" not in both_ids
    assert both_ids["CNT-AUTH"]["relationship"] == "contract_neighbor"
    assert both_ids["CNT-CI"]["relationship"] == "contract_neighbor"
    assert {"CMP-VAULT", "CTR-SSO"} == {t["entity_id"] for t in both_ids["CNT-AUTH"]["triggers"]}
    _git("checkout", "--", "eidos/architecture/contracts/sso.md")

    # 7. Commit-range (--base/--head) snapshot run remaps all paths without leaking tmp snapshot dirs
    _git("add", ".")
    _git("commit", "-m", "feat: update CMP-VAULT OIDC decision")
    head_sha = _git("rev-parse", "HEAD")
    res_range = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=base_sha, head_ref=head_sha)
    assert res_range.is_clean is True
    assert any(x["target_id"] == "CMP-KEYCLOAK" for x in res_range.cross_layer_review)
    for item in res_range.cross_layer_review:
        assert item["target_path"].startswith("eidos/")
        for trig in item["triggers"]:
            assert trig["spec_path"].startswith("eidos/")

    # 8. Pure git mv rename produces zero false "removed" triggers
    _git("mv", "eidos/architecture/components/vault.md", "eidos/architecture/components/vault_renamed.md")
    res_mv = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_mv.cross_layer_review == []
    _git("reset", "--hard", "HEAD")

    # 9. Deleting CMP-VAULT uses fallback_owner_ref to nudge former CNT-AUTH + specs citing removed DEC-VAULT-OIDC
    cmp_vault.unlink()
    res_del = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    del_by_id = {item["target_id"]: item for item in res_del.cross_layer_review}
    assert "CNT-AUTH" in del_by_id
    assert "CMP-KEYCLOAK" in del_by_id
    assert "status:active->removed" in del_by_id["CNT-AUTH"]["triggers"][0]["changes"]
    assert "decision_removed:DEC-VAULT-OIDC" in del_by_id["CMP-KEYCLOAK"]["triggers"][0]["changes"]
    _git("checkout", "--", "eidos/architecture/components/vault.md")

    # 9b. Status change, direct entity-ID prose reference (without hijacking CAP-SSO bound_capability),
    # decision_added/decision_removed, container reparenting, rename+edit, in-place id change,
    # deleted CTR-* fallback, and excluded target types (delta/mutation, agent/memory, product/exploration)
    dlt_dir = eidos_dir / "deltas"
    mem_dir = eidos_dir / "memory"
    exp_dir = eidos_dir / "explorations"
    for d in (dlt_dir, mem_dir, exp_dir):
        d.mkdir(parents=True, exist_ok=True)
    (cmp_dir / "prose_ref.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-PROSE-REF\n"
        "title: Prose Referencer\n"
        "status: active\n"
        "container: CNT-CI\n"
        "---\n# Component: Prose Referencer\n\nCoordinates directly with CMP-VAULT for token exchange.\n",
        encoding="utf-8",
    )
    (mem_dir / "mem-vault-note-1234.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-VAULT-NOTE-1234\n"
        "title: Vault Note\n"
        "status: active\n"
        "kind: gotcha\n"
        "summary: Mentions DEC-VAULT-OIDC and CMP-VAULT.\n"
        "---\n# Memory: Vault Note\n\nMentions DEC-VAULT-OIDC and CMP-VAULT.\n",
        encoding="utf-8",
    )
    (exp_dir / "exp-vault-1234.md").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-VAULT-1234\n"
        "title: Vault Spike\n"
        "status: active\n"
        "---\n# Exploration: Vault Spike\n\nExplores DEC-VAULT-OIDC and CMP-VAULT.\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: add prose ref and excluded target types")

    # Status change + decision_added + decision_removed + container reparenting (CNT-AUTH -> CNT-CI)
    cmp_vault.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-VAULT\n"
        "title: Vault Integration\n"
        "status: draft\n"
        "version: '1.1.0'\n"
        "container: CNT-CI\n"
        "decisions:\n"
        "  - id: DEC-VAULT-ROTATION\n"
        "    title: Key Rotation\n"
        "    decision: Rotate keys daily.\n"
        "    rationale: Limit blast radius.\n"
        "---\n# Component: Vault Integration\n\nReparented to CNT-CI.\n",
        encoding="utf-8",
    )
    res_reparent = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    rep_ids = {item["target_id"]: item for item in res_reparent.cross_layer_review}
    # CMP-PROSE-REF matches via prose CMP-VAULT (direct_reference), while CAP-SSO remains bound_capability
    assert rep_ids["CMP-PROSE-REF"]["relationship"] == "direct_reference"
    assert "CMP-VAULT" in rep_ids["CMP-PROSE-REF"]["reason"]
    assert rep_ids["CAP-SSO"]["relationship"] == "bound_capability"
    # Both old owning container (via fallback_owner_ref) and new owning container are nudged
    assert "CNT-AUTH" in rep_ids
    assert "CNT-CI" in rep_ids
    rep_changes = rep_ids["CMP-PROSE-REF"]["triggers"][0]["changes"]
    assert "status:active->draft" in rep_changes
    assert "decision_added:DEC-VAULT-ROTATION" in rep_changes
    assert "decision_removed:DEC-VAULT-OIDC" in rep_changes
    assert "container:CNT-AUTH->CNT-CI" in rep_changes
    # Excluded target types never appear
    assert "MEM-VAULT-NOTE-1234" not in rep_ids
    assert "EXP-VAULT-1234" not in rep_ids
    _git("checkout", "--", "eidos/architecture/components/vault.md")

    # Rename WITH semantic edit pairs by identity and triggers without false "removed"
    _git("mv", "eidos/architecture/components/vault.md", "eidos/architecture/components/vault_v2.md")
    vault_moved = cmp_dir / "vault_v2.md"
    vault_moved.write_text(
        vault_moved.read_text(encoding="utf-8").replace("version: '1.1.0'", "version: '1.2.0'"),
        encoding="utf-8",
    )
    res_mv_edit = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    mv_ids = {item["target_id"]: item for item in res_mv_edit.cross_layer_review}
    assert mv_ids["CMP-PROSE-REF"]["relationship"] == "direct_reference"
    assert mv_ids["CMP-PROSE-REF"]["triggers"][0]["changes"] == ["version:1.1.0->1.2.0"]
    assert mv_ids["CMP-PROSE-REF"]["triggers"][0]["spec_path"] == "eidos/architecture/components/vault_v2.md"
    _git("reset", "--hard", "HEAD")

    # In-place id rename treats previous entity ID (CMP-VAULT) as removed so prose referencers are nudged
    cmp_vault.write_text(
        cmp_vault.read_text(encoding="utf-8").replace("id: CMP-VAULT", "id: CMP-SECRETS"),
        encoding="utf-8",
    )
    res_id_swap = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    swap_ids = {item["target_id"]: item for item in res_id_swap.cross_layer_review}
    assert swap_ids["CMP-PROSE-REF"]["relationship"] == "direct_reference"
    assert swap_ids["CMP-PROSE-REF"]["triggers"][0]["entity_id"] == "CMP-VAULT"
    assert "status:active->removed" in swap_ids["CMP-PROSE-REF"]["triggers"][0]["changes"]
    _git("checkout", "--", "eidos/architecture/components/vault.md")

    # Deleting CTR-SSO uses fallback_owner_ref to nudge former owning CNT-AUTH and consuming CNT-CI
    ctr_sso.unlink()
    res_del_ctr = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    del_ctr_ids = {item["target_id"]: item for item in res_del_ctr.cross_layer_review}
    assert del_ctr_ids["CNT-AUTH"]["relationship"] == "contract_neighbor"
    assert del_ctr_ids["CNT-CI"]["relationship"] == "contract_neighbor"
    _git("checkout", "--", "eidos/architecture/contracts/sso.md")

    # 10. Removing a contract binding on CNT-CI uses fallback_contract_refs to still nudge CTR-SSO and CNT-AUTH
    cnt_ci.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CI\n"
        "title: CI Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/ci\n"
        "---\n# Container: CI\n",
        encoding="utf-8",
    )
    res_unbind = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    unbind_ids = {item["target_id"]: item for item in res_unbind.cross_layer_review}
    assert unbind_ids["CTR-SSO"]["relationship"] == "contract_neighbor"
    assert unbind_ids["CNT-AUTH"]["relationship"] == "shared_contract_sibling"
    assert "contracts_changed" in unbind_ids["CTR-SSO"]["triggers"][0]["changes"]

    # 11. Monorepo multi-project JSON aggregation prefixes paths, globally sorts by priority, and stays non-blocking under --fail-on-warnings
    mono = tmp_path / "mono_cross_layer"
    mono.mkdir()

    def _git_mono(*args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=mono, check=True, capture_output=True, text=True)
        return proc.stdout.strip()

    for pkg_name, pid in (("pkg_a", "A"), ("pkg_b", "B")):
        pkg_root = mono / "packages" / pkg_name
        init_repository(pkg_root, title=f"pkg-{pid.lower()}")
        ed = pkg_root / "eidos"
        (pkg_root / "src" / "core").mkdir(parents=True, exist_ok=True)
        (ed / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
        (ed / "architecture" / "components").mkdir(parents=True, exist_ok=True)
        (ed / "architecture" / "containers" / "core.md").write_text(
            f"---\ntype: tech/container\nid: CNT-{pid}-CORE\ntitle: Core {pid}\nstatus: active\n"
            f"container_type: service\nruntime: Python 3.12\nsource_path: src/core\n---\n# Core {pid}\n",
            encoding="utf-8",
        )
        (ed / "architecture" / "components" / "svc.md").write_text(
            f"---\ntype: tech/component\nid: CMP-{pid}-SVC\ntitle: Svc {pid}\nstatus: active\n"
            f"version: '1.0.0'\ncontainer: CNT-{pid}-CORE\n---\n# Svc {pid}\n",
            encoding="utf-8",
        )
    # Add a direct_reference target in pkg_b (rank 0) which must sort ahead of pkg_a's owning_container (rank 3)
    (mono / "packages" / "pkg_b" / "eidos" / "architecture" / "components" / "ref.md").write_text(
        "---\ntype: tech/component\nid: CMP-B-REF\ntitle: Ref B\nstatus: active\n"
        "container: CNT-B-CORE\n---\n# Ref B\n\nCalls CMP-B-SVC directly.\n",
        encoding="utf-8",
    )

    _git_mono("init", "-b", "main")
    _git_mono("config", "user.email", "dev@eidos.dev")
    _git_mono("config", "user.name", "Dev")
    _git_mono("add", ".")
    _git_mono("commit", "-m", "chore: initial monorepo")

    for pkg_name in ("pkg_a", "pkg_b"):
        svc_p = mono / "packages" / pkg_name / "eidos" / "architecture" / "components" / "svc.md"
        svc_p.write_text(
            svc_p.read_text(encoding="utf-8").replace("version: '1.0.0'", "version: '1.1.0'"), encoding="utf-8"
        )

    monkeypatch.chdir(mono)
    mono_res = runner.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--json"])
    assert mono_res.exit_code == 0, mono_res.stdout
    mono_payload = orjson.loads(mono_res.stdout)
    assert mono_payload["is_clean"] is True
    mono_order = [item["target_id"] for item in mono_payload["cross_layer_review"]]
    assert mono_order[0] == "CMP-B-REF"
    assert mono_order.index("CMP-B-REF") < mono_order.index("CNT-A-CORE")
    mono_clr = {item["target_id"]: item for item in mono_payload["cross_layer_review"]}
    assert mono_clr["CNT-A-CORE"]["project_root"] == "packages/pkg_a"
    assert mono_clr["CNT-A-CORE"]["target_path"] == "packages/pkg_a/eidos/architecture/containers/core.md"
    assert mono_clr["CNT-A-CORE"]["triggers"][0]["spec_path"] == "packages/pkg_a/eidos/architecture/components/svc.md"
    assert mono_clr["CNT-B-CORE"]["project_root"] == "packages/pkg_b"
    assert mono_clr["CNT-B-CORE"]["target_path"] == "packages/pkg_b/eidos/architecture/containers/core.md"
