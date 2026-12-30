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


def test_polyglot_test_file_classification():
    """Verify Initiative D: classify_changed_files recognizes polyglot test files."""
    poly_files = [
        "src/app.ts",
        "packages/auth/src/index.test.ts",
        "packages/auth/src/session.spec.ts",
        "packages/ui/button.test.tsx",
        "packages/ui/card.spec.jsx",
        "pkg/server/server_test.go",
        "crates/core/src/parser_test.rs",
        "tests/integration.rs",
        "src/test/java/UserServiceTest.java",
        "src/test/kotlin/OrderServiceSpec.kt",
        "src/test/kotlin/PaymentServiceTest.kt",
        "tests/test_something.py",
        "src/utils/test_helper.py",
    ]
    classification = classify_changed_files(poly_files)
    assert "src/app.ts" in classification.code_files
    assert "src/utils/test_helper.py" in classification.code_files
    assert len(classification.test_files) == 11
    assert "packages/auth/src/index.test.ts" in classification.test_files
    assert "packages/ui/button.test.tsx" in classification.test_files
    assert "pkg/server/server_test.go" in classification.test_files
    assert "crates/core/src/parser_test.rs" in classification.test_files
    assert "tests/integration.rs" in classification.test_files
    assert "src/test/java/UserServiceTest.java" in classification.test_files
    assert "src/test/kotlin/OrderServiceSpec.kt" in classification.test_files
    assert "tests/test_something.py" in classification.test_files


def test_polyglot_invariant_test_scanning(tmp_path):
    """Verify Initiative D: extract_invariants_and_verify accurately traces invariants across polyglot test suites."""  # eidos:fixture
    from eidos.vcs.drift import extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "polyglot"
    cap_dir.mkdir(parents=True)

    # Capability declaring invariants verified across languages
    (cap_dir / "cap-polyglot.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-POLY-001\n"
        "title: Polyglot Test Coverage\n"
        "domain: DOM-TEST\n"
        "status: active\n"
        "business:\n"
        "  personas: []\n"
        "  jtbd: Verify polyglot suites\n"
        "technical:\n"
        "  containers: []\n"
        "  invariants:\n"
        "    - id: INV-TS-UNIT\n"
        "      rule: TS unit tests\n"
        "    - id: INV-GO-HANDLER\n"
        "      rule: Go handler tests\n"
        "    - id: INV-RS-INTEGRATION\n"
        "      rule: Rust integration tests\n"
        "    - id: INV-JAVA-SERVICE\n"
        "      rule: Java service tests\n"
        "    - id: INV-KT-SPEC\n"
        "      rule: Kotlin spec tests\n"
        "    - id: INV-UNCOVERED\n"
        "      rule: Should be uncovered\n"
        "---\n"
        "# Cap\n"
    )

    # Create polyglot test suite in tmp_path
    ts_file = tmp_path / "packages" / "client" / "src" / "client.test.ts"
    ts_file.parent.mkdir(parents=True)
    ts_file.write_text("// Test implementation verifying INV-TS-UNIT\n")

    go_file = tmp_path / "cmd" / "server" / "handler_test.go"
    go_file.parent.mkdir(parents=True)
    go_file.write_text("// Test verifying INV-GO-HANDLER\n")

    rs_file = tmp_path / "tests" / "integration.rs"
    rs_file.parent.mkdir(parents=True)
    rs_file.write_text("// Test verifying INV-RS-INTEGRATION\n")

    java_file = tmp_path / "src" / "test" / "java" / "OrderServiceTest.java"
    java_file.parent.mkdir(parents=True)
    java_file.write_text("// Test verifying INV-JAVA-SERVICE\n")

    kt_file = tmp_path / "src" / "test" / "kotlin" / "OrderSpec.kt"
    kt_file.parent.mkdir(parents=True)
    kt_file.write_text("// Test verifying INV-KT-SPEC\n")

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {inv.invariant_id: inv for inv in invariants}

    assert inv_map["INV-TS-UNIT"].has_test_coverage
    assert "packages/client/src/client.test.ts" in inv_map["INV-TS-UNIT"].matching_tests

    assert inv_map["INV-GO-HANDLER"].has_test_coverage
    assert "cmd/server/handler_test.go" in inv_map["INV-GO-HANDLER"].matching_tests

    assert inv_map["INV-RS-INTEGRATION"].has_test_coverage
    assert "tests/integration.rs" in inv_map["INV-RS-INTEGRATION"].matching_tests

    assert inv_map["INV-JAVA-SERVICE"].has_test_coverage
    assert "src/test/java/OrderServiceTest.java" in inv_map["INV-JAVA-SERVICE"].matching_tests

    assert inv_map["INV-KT-SPEC"].has_test_coverage
    assert "src/test/kotlin/OrderSpec.kt" in inv_map["INV-KT-SPEC"].matching_tests

    assert not inv_map["INV-UNCOVERED"].has_test_coverage
    assert len(inv_map["INV-UNCOVERED"].matching_tests) == 0


def test_is_polyglot_test_file_ancestor_robustness():
    """Verify is_polyglot_test_file does not falsely classify code files when ancestor path has 'test'."""
    from pathlib import Path

    from eidos.core.workspace.project import is_polyglot_test_file

    repo = Path("/home/testuser/work/test-project")
    code_file = repo / "src" / "app.py"
    ts_code = repo / "src" / "index.ts"
    go_code = repo / "cmd" / "server.go"
    rs_code = repo / "crates" / "core" / "src" / "lib.rs"
    java_code = repo / "src" / "main" / "java" / "App.java"

    # Should all be recognized as non-tests
    assert not is_polyglot_test_file(code_file, repo_root=repo)
    assert not is_polyglot_test_file(ts_code, repo_root=repo)
    assert not is_polyglot_test_file(go_code, repo_root=repo)
    assert not is_polyglot_test_file(rs_code, repo_root=repo)
    assert not is_polyglot_test_file(java_code, repo_root=repo)

    # Real tests inside the repo should be recognized
    assert is_polyglot_test_file(repo / "tests" / "test_app.py", repo_root=repo)
    assert is_polyglot_test_file(repo / "tests" / "integration.rs", repo_root=repo)
    assert is_polyglot_test_file(repo / "cmd" / "server_test.go", repo_root=repo)
    assert is_polyglot_test_file(repo / "src" / "app.spec.ts", repo_root=repo)


def test_extract_invariants_none_frontmatter(tmp_path):
    """Verify extract_invariants_and_verify does not crash on None or empty technical frontmatter."""
    from eidos.vcs.drift import extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "sub"
    pol_dir = eidos_dir / "policies"
    cap_dir.mkdir(parents=True)
    pol_dir.mkdir(parents=True)

    # Capability with empty technical section
    (cap_dir / "cap-empty.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-EMPTY-001\n"
        "title: Empty Tech\n"
        "domain: DOM-TEST\n"
        "status: active\n"
        "business:\n"
        "  personas: []\n"
        "  jtbd: Test\n"
        "technical:\n"
        "---\n"
        "# Cap\n"
    )

    # Policy with empty technical section
    (pol_dir / "pol-empty.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-EMPTY-001\n"
        "title: Empty Policy\n"
        "category: testing\n"
        "rule: Rule\n"
        "technical:\n"
        "---\n"
        "# Policy\n"
    )

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    assert isinstance(invariants, list)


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


def test_is_polyglot_test_file_string_and_ancestor_test():
    """Verify is_polyglot_test_file handles str inputs and ignores ancestor /test/ directory components."""
    from pathlib import Path

    from eidos.core.workspace.project import is_polyglot_test_file

    # String input support
    assert is_polyglot_test_file("tests/test_auth.py")
    assert is_polyglot_test_file("src/client.test.ts")
    assert not is_polyglot_test_file("src/client.ts")

    # Ancestor user directory named 'test' should not make code files tests
    assert not is_polyglot_test_file(Path("/home/test/myproject/src/main.py"))
    assert not is_polyglot_test_file(Path("/home/test/myproject/src/index.ts"))


def test_classify_changed_files_repo_named_eidos(tmp_path):
    """Verify repo root named eidos does not falsely classify package.json or setup.py as living specs."""
    from eidos.vcs.drift import classify_changed_files

    repo_dir = tmp_path / "eidos"
    repo_dir.mkdir()

    # Files at root of repo
    pkg_json = repo_dir / "package.json"
    code_file = repo_dir / "src" / "index.js"
    real_spec = repo_dir / "eidos" / "system.md"

    classified = classify_changed_files(
        [str(pkg_json), str(code_file), str(real_spec)],
        repo_root=repo_dir,
    )

    assert str(pkg_json) in classified.other_files
    assert str(pkg_json) not in classified.spec_files
    assert str(code_file) in classified.code_files
    assert str(real_spec) in classified.spec_files


def test_classify_changed_files_ancestor_path_named_docs(tmp_path):
    """Verify paths containing 'docs' above the repo root do not classify code files as doc files."""
    from eidos.vcs.drift import classify_changed_files

    repo_dir = tmp_path / "docs" / "myproject"
    repo_dir.mkdir(parents=True)
    code_file = repo_dir / "src" / "app.py"

    classified = classify_changed_files([str(code_file)], repo_root=repo_dir)
    assert str(code_file) in classified.code_files
    assert str(code_file) not in classified.doc_files


def test_classify_changed_files_custom_eidos_dir(tmp_path):
    """Verify classify_changed_files correctly classifies spec and delta files under a custom eidos_dir."""
    from eidos.vcs.drift import classify_changed_files

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True)
    custom_specs = repo_dir / "specs"
    custom_specs.mkdir()
    (custom_specs / "deltas").mkdir()

    spec_file = custom_specs / "system.md"
    spec_file.write_text("# System\n", encoding="utf-8")
    delta_file = custom_specs / "deltas" / "dlt-2026-001.md"
    delta_file.write_text("# Delta\n", encoding="utf-8")
    code_file = repo_dir / "src" / "main.py"
    code_file.parent.mkdir(parents=True)
    code_file.write_text("print('hi')\n", encoding="utf-8")

    files = [str(spec_file), str(delta_file), str(code_file)]
    classified = classify_changed_files(files, repo_root=repo_dir, eidos_dir=custom_specs)

    assert str(spec_file) in classified.spec_files
    assert str(delta_file) in classified.delta_files
    assert str(code_file) in classified.code_files


def test_is_generated_or_vendored_scalar_string_and_path_input(tmp_path):
    """Verify is_generated_or_vendored accepts scalar str and Path inputs without splitting into characters."""
    import subprocess

    from eidos.core.workspace.project import is_generated_or_vendored

    # 1. If repo has no .git, returns empty set cleanly
    non_git = tmp_path / "non_git"
    non_git.mkdir()
    assert is_generated_or_vendored(non_git, "src/some_file.py") == set()
    assert is_generated_or_vendored(non_git, Path("src/some_file.py")) == set()

    # 2. Real git repo with .gitattributes marking *.gen.py as linguist-generated
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    (repo / ".gitattributes").write_text("*.gen.py linguist-generated=true\n", encoding="utf-8")

    assert is_generated_or_vendored(repo, "src/foo.gen.py") == {"src/foo.gen.py"}
    assert is_generated_or_vendored(repo, Path("src/foo.gen.py")) == {"src/foo.gen.py"}
    assert is_generated_or_vendored(repo, "src/normal.py") == set()


def test_classify_changed_files_batches_is_generated_or_vendored(tmp_path, monkeypatch):
    """Verify classify_changed_files batches is_generated_or_vendored into a single invocation."""
    from eidos.vcs.drift import classify_changed_files

    calls = []

    def mock_is_generated_or_vendored(repo_root, rel_paths):
        calls.append((repo_root, list(rel_paths)))
        # Mark generated.py as vendored
        return {p for p in rel_paths if "generated.py" in p}

    monkeypatch.setattr("eidos.vcs.diff.is_generated_or_vendored", mock_is_generated_or_vendored)

    files = [
        "src/app.py",
        "src/utils.py",
        "src/generated.py",
        "tests/test_app.py",
        "eidos/system.md",
    ]
    classification = classify_changed_files(files, repo_root=tmp_path)

    # Must be called exactly once with all candidate code and test paths batched together
    assert len(calls) == 1
    assert calls[0][0] == tmp_path.resolve()
    assert set(calls[0][1]) == {"src/app.py", "src/utils.py", "src/generated.py", "tests/test_app.py"}

    # Non-generated code files kept in code_files, generated file excluded
    assert "src/app.py" in classification.code_files
    assert "src/utils.py" in classification.code_files
    assert "src/generated.py" not in classification.code_files
    assert "src/generated.py" in classification.other_files


def test_resolve_base_ref_single_pass(tmp_path, monkeypatch):
    """Verify _resolve_base_ref resolves the candidate Git ref and detect_drift invokes it at most once across multiple files."""
    import subprocess

    from eidos.vcs.drift import _resolve_base_ref

    orig_run = subprocess.run

    # 1. Explicit base ref that verifies successfully
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, cwd=None, capture_output=False, check=False: type(
            "SubprocessResult", (), {"returncode": 0 if cmd[-1] in ("origin/main", "feat/my-branch") else 1}
        )(),
    )

    res = _resolve_base_ref(tmp_path, "feat/my-branch")
    assert res == "feat/my-branch"

    # 2. None supplied -> falls back to candidate list
    res_default = _resolve_base_ref(tmp_path, None)
    assert res_default == "origin/main"

    # 3. Real git repo with multiple modified code and spec files: detect_drift calls _resolve_base_ref at most once
    monkeypatch.setattr("subprocess.run", orig_run)
    repo = tmp_path / "git_repo"
    repo.mkdir()

    def git(*args):
        orig_run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "eidos" / "architecture" / "containers").mkdir(parents=True)
    (repo / "src" / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    (repo / "src" / "pkg" / "b.py").write_text("def b():\n    return 1\n", encoding="utf-8")
    (repo / "eidos" / "architecture" / "containers" / "x.md").write_text(_SPEC_BASE, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c1")

    git("checkout", "-qb", "feat")
    (repo / "src" / "pkg" / "a.py").write_text("def a(x: int):\n    return x\n", encoding="utf-8")
    (repo / "src" / "pkg" / "b.py").write_text("def b(y: int):\n    return y\n", encoding="utf-8")
    (repo / "eidos" / "architecture" / "containers" / "x.md").write_text(
        _SPEC_BASE + "\nUpdated signatures for a and b.\n", encoding="utf-8"
    )
    git("add", "-A")
    git("commit", "-qm", "c2")

    resolve_calls: list[str | None] = []
    orig_resolve_base = _resolve_base_ref

    def spy_resolve_base(r, b=None):
        resolve_calls.append(b)
        return orig_resolve_base(r, b)

    monkeypatch.setattr("eidos.vcs.diff._resolve_base_ref", spy_resolve_base)
    drift_res = detect_drift(repo_root=repo, eidos_dir=repo / "eidos")
    assert len(resolve_calls) == 1
    assert drift_res.drift_detected is False


def test_git_resolution_error_on_invalid_explicit_base(tmp_path):
    """DLT-2026-053: Fail closed when an explicitly provided base ref cannot be resolved."""
    import pytest

    from eidos.vcs.drift import GitResolutionError, detect_drift, get_git_diff_files

    with pytest.raises(GitResolutionError, match="Cannot resolve base Git reference 'non-existent-ref'"):
        get_git_diff_files(tmp_path, base_ref="non-existent-ref")

    with pytest.raises(GitResolutionError, match="Cannot resolve base Git reference 'non-existent-ref'"):
        detect_drift(repo_root=tmp_path, base_ref="non-existent-ref")


def test_git_resolution_error_on_orphan_base_without_merge_base(tmp_path):
    """DLT-2026-053: Fail closed when an explicit base_ref is a valid branch but shares no common ancestor with HEAD."""
    import subprocess

    from eidos.vcs.drift import GitResolutionError, detect_drift, get_git_diff_files

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "main commit")

    git("checkout", "--orphan", "orphan-branch")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "orphan commit")

    with pytest.raises(GitResolutionError, match="Cannot find merge base between 'main' and 'HEAD'"):
        get_git_diff_files(tmp_path, base_ref="main")

    with pytest.raises(GitResolutionError, match="Cannot find merge base between 'main' and 'HEAD'"):
        detect_drift(repo_root=tmp_path, base_ref="main")


def test_cli_drift_exits_nonzero_on_git_resolution_error():
    """DLT-2026-053: eidos drift --base <bad_ref> surfaces Git Resolution Error and exits 1."""
    res = runner.invoke(app, ["drift", "--base", "invalid-branch-xyz"])
    assert res.exit_code == 1
    assert "Git Resolution Error:" in res.output
    assert "invalid-branch-xyz" in res.output


def test_preserve_valid_empty_three_dot_diff(tmp_path):
    """DLT-2026-053: Zero changes between merge-base and head returns [] without falling back to 2-dot diff."""
    import subprocess

    from eidos.vcs.drift import get_git_diff_files

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "initial on main")

    # Create feature branch pointing to exact same commit
    git("checkout", "-qb", "feat-empty")

    # On main, commit a new change to make main tip advance past feature branch
    git("checkout", "-q", "main")
    (tmp_path / "other.py").write_text("print('other')\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "advance main")

    git("checkout", "-q", "feat-empty")
    # 3-dot diff (merge-base between main and feat-empty is commit 1; feat-empty has 0 changes since commit 1)
    diff_files = get_git_diff_files(tmp_path, base_ref="main", head_ref="HEAD")
    assert diff_files == []


def test_merge_base_file_content_comparison(tmp_path):
    """DLT-2026-053: _get_file_versions retrieves old_content from merge-base SHA, not base branch tip."""
    import subprocess

    from eidos.vcs.drift import _get_file_versions

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("v1_base\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c1: base v1")

    # Branch feature from c1
    git("checkout", "-qb", "feat-branch")
    (tmp_path / "app.py").write_text("v2_feature\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c2: feature v2")

    # Advance main with c3
    git("checkout", "-q", "main")
    (tmp_path / "app.py").write_text("v3_main_tip\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c3: main tip v3")

    # Inspect from feature branch
    git("checkout", "-q", "feat-branch")
    old_c, new_c = _get_file_versions(tmp_path, "app.py", base_ref="main", head_ref="HEAD")
    assert old_c == "v1_base\n"
    assert new_c == "v2_feature\n"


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


def test_strict_static_invariant_binding_and_orphans(tmp_path):
    """Verify DLT-2026-027: strict file::func existence, exact word-boundary matching, decorator/comment binding, and orphan detection."""  # eidos:fixture
    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "auth"
    cap_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)

    (cap_dir / "cap-auth.md").write_text(
        """---
type: product/capability
id: CAP-AUTH-001
title: Auth Capability
domain: DOM-AUTH
status: active
business:
  personas: []
  jtbd: Authenticate users
technical:
  containers: []
  invariants:
    - id: INV-AUTH-OK
      rule: Must verify auth token
      test_binding: tests/test_auth.py::test_valid_token
    - id: INV-AUTH-MISSING-FUNC
      rule: Points to non-existent function
      test_binding: tests/test_auth.py::test_does_not_exist
    - id: INV-AUTH-UNTAGGED-FUNC
      rule: Points to existing function that lacks invariant tag
      test_binding: tests/test_auth.py::test_untagged_helper
    - id: INV-AUTH-1
      rule: Must not false-match INV-AUTH-10
      test_binding: tests/test_auth.py::test_prefix_collision
---
# Auth Capability
""",
        encoding="utf-8",
    )

    (tests_dir / "test_auth.py").write_text(
        """# Preceding comment binding INV-AUTH-OK
def test_valid_token():
    assert True


def test_untagged_helper():
    assert True


def test_prefix_collision():
    # Mentions INV-AUTH-10 and an orphan INV-ORPHAN-999 only
    assert True
""",
        encoding="utf-8",
    )

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {inv.invariant_id: inv for inv in invariants}

    # 1. Preceding comment above bound function satisfies file::func binding
    assert inv_map["INV-AUTH-OK"].has_test_coverage is True
    assert "tests/test_auth.py::test_valid_token" in inv_map["INV-AUTH-OK"].matching_tests

    # 2. Missing function fails even though tests/test_auth.py exists
    assert inv_map["INV-AUTH-MISSING-FUNC"].has_test_coverage is False

    # 3. Existing function without INV-* tag fails
    assert inv_map["INV-AUTH-UNTAGGED-FUNC"].has_test_coverage is False

    # 4. Exact word-boundary regex prevents INV-AUTH-1 from matching INV-AUTH-10
    assert inv_map["INV-AUTH-1"].has_test_coverage is False

    # 5. Orphan invariant detection catches INV-AUTH-10 and INV-ORPHAN-999
    orphans = detect_orphan_invariants(tmp_path, set(inv_map.keys()))
    orphan_ids = {oid for oid, _ in orphans}
    assert "INV-AUTH-10" in orphan_ids
    assert "INV-ORPHAN-999" in orphan_ids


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


def test_component_invariants_are_verified(tmp_path):
    """Verify DLT-2026-031: tech/component and inline container component invariants are statically verified."""  # eidos:fixture
    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    eidos_dir = tmp_path / "eidos"
    comps_dir = eidos_dir / "architecture" / "components"
    cnts_dir = eidos_dir / "architecture" / "containers"
    comps_dir.mkdir(parents=True)
    cnts_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    (comps_dir / "billing.md").write_text(
        """---
type: tech/component
id: CMP-BILLING
title: Billing
container: CNT-APP
source_path: src/billing
invariants:
  - id: INV-CMP-BILLING-OK
    rule: Covered component invariant
    test_binding: tests/test_billing.py::test_billing_ok
  - id: INV-CMP-BILLING-BROKEN
    rule: Broken binding
    test_binding: tests/test_billing.py::test_missing
---
# Billing
""",
        encoding="utf-8",
    )
    (cnts_dir / "app.md").write_text(
        """---
type: tech/container
id: CNT-APP
title: App
source_path: src
---
# App
""",
        encoding="utf-8",
    )
    (comps_dir / "inline.md").write_text(
        """---
type: tech/component
id: CMP-INLINE
title: Inline
container: CNT-APP
source_path: src/inline.py
invariants:
  - id: INV-CMP-INLINE-OK
    rule: Component invariant
    test_binding: tests/test_billing.py::test_inline_ok
---
# Inline
""",
        encoding="utf-8",
    )
    (tests_dir / "test_billing.py").write_text(
        "# INV-CMP-BILLING-OK\ndef test_billing_ok():\n    assert True\n\n\n"
        "# INV-CMP-INLINE-OK\ndef test_inline_ok():\n    assert True\n",
        encoding="utf-8",
    )

    invariants = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {inv.invariant_id: inv for inv in invariants}
    assert inv_map["INV-CMP-BILLING-OK"].has_test_coverage is True
    assert inv_map["INV-CMP-BILLING-OK"].spec_id == "CMP-BILLING"
    assert inv_map["INV-CMP-BILLING-BROKEN"].has_test_coverage is False
    assert inv_map["INV-CMP-INLINE-OK"].has_test_coverage is True
    assert inv_map["INV-CMP-INLINE-OK"].spec_id == "CMP-INLINE"

    # Component invariants referenced by tests are no longer reported as orphans
    orphans = {oid for oid, _ in detect_orphan_invariants(tmp_path, set(inv_map))}
    assert "INV-CMP-BILLING-OK" not in orphans
    assert "INV-CMP-INLINE-OK" not in orphans


def test_exact_delta_target_matching_rejects_substring_and_slug_collisions(tmp_path, monkeypatch):
    """Verify A2: delta targets match full entity IDs only (no slug shortening or substring false positives)."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    deltas_dir = eidos_dir / "deltas"
    cnts_dir.mkdir(parents=True)
    deltas_dir.mkdir(parents=True)
    src_dir = tmp_path / "src" / "core"
    src_dir.mkdir(parents=True)
    (src_dir / "engine.py").write_text("def run_engine(x: int) -> int:\n    return x\n", encoding="utf-8")

    (cnts_dir / "core.md").write_text(
        """---
type: tech/container
id: CNT-EIDOS-CORE
title: Core Engine
source_path: src/core
---
# Core Engine
""",
        encoding="utf-8",
    )
    # Delta targets CMP-SCORE-ENGINE (contains 'core' as substring) and CNT-API (prefix of CNT-API-GATEWAY)
    (deltas_dir / "dlt-2026-099.md").write_text(
        """---
type: delta/mutation
id: DLT-2026-099
title: Unrelated Score Engine Delta
status: in_review
intent:
  kind: feature
  motivation: Modify score engine only.
mutations:
  - operation: modify
    target: CMP-SCORE-ENGINE
    details: Update score engine
---
# Unrelated Delta
""",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/core/engine.py",
            "eidos/deltas/dlt-2026-099.md",
        ],
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            (None, (tmp_path / rel_path).read_text(encoding="utf-8"))
            if "dlt-2026-099" in rel_path
            else (
                "def run_engine() -> int:\n    return 0\n",
                "def run_engine(x: int) -> int:\n    return x\n",
            )
        ),
    )

    res = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    # CNT-EIDOS-CORE must NOT match CMP-SCORE-ENGINE via 'core' slug/substring -> drift detected!
    assert res.drift_detected is True
    assert any("CNT-EIDOS-CORE" in r for r in res.remediation_suggestions)


def test_rejected_and_preexisting_applied_deltas_do_not_activate_planned_mode(tmp_path, monkeypatch):
    """Verify rejected deltas and edits to already-applied deltas do not switch detect_drift into Planned Mode."""
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    deltas_dir = eidos_dir / "deltas"
    cnts_dir.mkdir(parents=True)
    deltas_dir.mkdir(parents=True)
    src_dir = tmp_path / "src" / "core"
    src_dir.mkdir(parents=True)
    (src_dir / "engine.py").write_text("def run_engine(x: int) -> int:\n    return x\n", encoding="utf-8")

    (cnts_dir / "core.md").write_text(
        """---
type: tech/container
id: CNT-EIDOS-CORE
title: Core Engine
source_path: src/core
components: []
---
# Core Engine
""",
        encoding="utf-8",
    )
    rejected_delta = """---
type: delta/mutation
id: DLT-2026-101
title: Rejected Core Delta
status: rejected
intent:
  kind: enabler
  motivation: Rejected change.
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
    details: Touch core
---
# Rejected Delta
"""
    (deltas_dir / "dlt-2026-101.md").write_text(rejected_delta, encoding="utf-8")

    applied_old = """---
type: delta/mutation
id: DLT-2026-102
title: Old Applied Delta
status: applied
intent:
  kind: enabler
  motivation: Previously applied.
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
    details: Touch core
---
# Old Applied
"""
    applied_new = applied_old + "\n<!-- Minor typo fix in historical delta -->\n"
    (deltas_dir / "dlt-2026-102.md").write_text(applied_new, encoding="utf-8")

    monkeypatch.setattr(
        "eidos.vcs.drift.get_git_diff_files",
        lambda repo_root, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: [
            "src/core/engine.py",
            "eidos/deltas/dlt-2026-101.md",
            "eidos/deltas/dlt-2026-102.md",
        ],
    )
    _patch_versions(
        monkeypatch,
        lambda repo_root, rel_path, base_ref=None, head_ref="HEAD", uncommitted=False, merge_base=None: (
            (applied_old, applied_new)
            if "dlt-2026-102" in rel_path
            else (None, rejected_delta)
            if "dlt-2026-101" in rel_path
            else ("def run_engine() -> int:\n    return 0\n", "def run_engine(x: int) -> int:\n    return x\n")
        ),
    )

    res = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir)
    assert res.workflow_mode == "direct"
    assert res.drift_detected is True


def test_path_in_requires_separator_boundary_and_no_slug_fallback(tmp_path):
    """Verify _path_in rejects non-boundary suffix collisions and map_code_to_components does not fallback to slug matching."""
    from eidos.vcs.drift import _path_in, map_code_to_components

    assert _path_in("eidos/architecture/containers/other-core.md", {"core.md"}) is False
    assert _path_in("eidos/architecture/containers/core.md", {"architecture/containers/core.md"}) is True

    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    cnts_dir.mkdir(parents=True)
    (cnts_dir / "core.md").write_text(
        """---
type: tech/container
id: CNT-EIDOS-CORE
title: Core Engine
source_path: src/core
components: []
---
# Core Engine
""",
        encoding="utf-8",
    )

    mappings = map_code_to_components(eidos_dir, ["src/unrelated/core.py"], repo_root=tmp_path)
    assert mappings == []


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


_NEW_MODULE = "def new_fn():\n    return 1\n"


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


_SPEC_WITH_LISTING = (
    _SPEC_BASE
    + """
```js
// configure the client
client.init();
```
"""
)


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


def test_git_diff_lists_both_sides_of_renames(tmp_path):
    """INV-DRIFT-DIFF-AWARE-COVERAGE: the changed-file list keeps the deleted source of a rename so eidos can pair
    moves by content itself."""
    import subprocess

    from eidos.vcs.drift import get_git_diff_files

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "a.py").write_text(_CODE_WITH_CLASS, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("mv", "a.py", "b.py")
    assert {"a.py", "b.py"} <= set(get_git_diff_files(tmp_path, uncommitted=True))
    git("commit", "-qm", "rename")
    assert {"a.py", "b.py"} <= set(get_git_diff_files(tmp_path, base_ref="HEAD~1"))


def test_test_binding_cache_warm_drift_and_invalidation(tmp_path, monkeypatch):
    """INV-AGENT-GRAPH-INDEX-FRESHNESS & INV-DRIFT-DETECTION-ACCURACY: extract_invariants_and_verify and
    detect_orphan_invariants reuse test_binding_cache with zero ASTIndexer calls on warm runs, and invalidate
    on test file modification (including # eidos:fixture files) or deletion."""  # eidos:fixture
    import os
    import sqlite3

    from eidos.core.index.ast.indexer import get_ast_indexer
    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    ast_indexer_cls = type(get_ast_indexer())
    eidos_dir = tmp_path / "eidos"
    cap_dir = eidos_dir / "domains" / "core" / "capabilities"
    cap_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)

    cap_file = cap_dir / "cap.md"
    cap_file.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CACHE-001\n"
        "title: Cache Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "version: 1.0.0\n"
        "business:\n"
        "  jtbd: Verify cached invariant bindings.\n"
        "technical:\n"
        "  invariants:\n"
        "    - id: INV-CACHE-BOUND\n"
        "      rule: Must be bound to a specific function.\n"
        "      test_binding: tests/test_alpha.py::test_bound_fn\n"
        "    - id: INV-CACHE-FILE\n"
        "      rule: Must be bound at file level.\n"
        "      test_binding: tests/test_beta.py\n"
        "---\n"
        "# Capability\n",
        encoding="utf-8",
    )

    test_alpha = tests_dir / "test_alpha.py"
    test_alpha.write_text(
        "def test_bound_fn():\n    # INV-CACHE-BOUND\n    assert True\n",
        encoding="utf-8",
    )

    test_beta = tests_dir / "test_beta.py"
    test_beta.write_text(
        "# Module-level reference to INV-CACHE-FILE\n"
        "def test_fixture_opt_out():\n"
        "    # eidos:fixture\n"
        "    fake = 'INV-SYNTHETIC-IGNORED'\n"
        "    assert fake\n\n"
        "def test_real_orphan():\n"
        "    # INV-ORPHAN-ONE\n"
        "    assert True\n",
        encoding="utf-8",
    )

    # Cold run populates test_binding_cache
    cold_invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    cold_map = {i.invariant_id: i.has_test_coverage for i in cold_invs}
    assert cold_map == {"INV-CACHE-BOUND": True, "INV-CACHE-FILE": True}
    cold_orphans = detect_orphan_invariants(tmp_path, set(cold_map.keys()), eidos_dir=eidos_dir)
    assert cold_orphans == [("INV-ORPHAN-ONE", "tests/test_beta.py::test_real_orphan")]

    # 1. Warm run executes zero ASTIndexer.list_test_functions / extract_test_bindings calls
    ast_calls: list[str] = []
    orig_list_funcs = ast_indexer_cls.list_test_functions
    orig_extract_bindings = ast_indexer_cls.extract_test_bindings

    def _spy_list_funcs(self, file_path, content):
        ast_calls.append(f"list:{file_path}")
        return orig_list_funcs(self, file_path, content)

    def _spy_extract_bindings(self, file_path, content):
        ast_calls.append(f"bind:{file_path}")
        return orig_extract_bindings(self, file_path, content)

    monkeypatch.setattr(ast_indexer_cls, "list_test_functions", _spy_list_funcs)
    monkeypatch.setattr(ast_indexer_cls, "extract_test_bindings", _spy_extract_bindings)

    warm_invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    warm_orphans = detect_orphan_invariants(tmp_path, {i.invariant_id for i in warm_invs}, eidos_dir=eidos_dir)
    assert ast_calls == []
    assert [(i.invariant_id, i.has_test_coverage, i.matching_tests) for i in warm_invs] == [
        (i.invariant_id, i.has_test_coverage, i.matching_tests) for i in cold_invs
    ]
    assert warm_orphans == cold_orphans

    # 2. Modify fixture-bearing test_beta.py: only test_beta.py is re-parsed and results match cold run
    test_beta.write_text(
        "# Module-level reference to INV-CACHE-FILE\n"
        "def test_fixture_opt_out():\n"
        "    # eidos:fixture\n"
        "    fake = 'INV-SYNTHETIC-IGNORED'\n"
        "    assert fake\n\n"
        "def test_real_orphan():\n"
        "    # INV-ORPHAN-TWO\n"
        "    assert True\n",
        encoding="utf-8",
    )
    st = test_beta.stat()
    os.utime(test_beta, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    updated_orphans = detect_orphan_invariants(tmp_path, set(cold_map.keys()), eidos_dir=eidos_dir)
    assert ast_calls == ["list:tests/test_beta.py"]
    assert updated_orphans == [("INV-ORPHAN-TWO", "tests/test_beta.py::test_real_orphan")]

    # 3. Delete test_alpha.py: row is pruned from test_binding_cache and INV-CACHE-BOUND becomes uncovered
    ast_calls.clear()
    test_alpha.unlink()
    after_del_invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    assert ast_calls == []
    after_del_map = {i.invariant_id: i.has_test_coverage for i in after_del_invs}
    assert after_del_map == {"INV-CACHE-BOUND": False, "INV-CACHE-FILE": True}

    import contextlib

    db_path = eidos_dir / ".cache" / "index.db"
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        cached_test_files = {r[0] for r in conn.execute("SELECT file_path FROM test_binding_cache;")}
    assert cached_test_files == {"tests/test_beta.py"}


def test_multiple_test_classes_with_same_method_name_do_not_overwrite(tmp_path):
    """Verify two test classes defining the same method name do not overwrite each other and qualified bindings stay class-specific."""
    # eidos:fixture
    eidos_dir = tmp_path / "eidos"
    caps_dir = eidos_dir / "domains" / "core" / "capabilities"
    caps_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    (caps_dir / "cap.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CLASS-COLLISION\n"
        "title: Class Method Collision\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  invariants:\n"
        "    - id: INV-CLASS-FIRST\n"
        "      rule: First test class method must not be overwritten by second class\n"
        "      test_binding: tests/test_classes.py::test_shared_name\n"
        "    - id: INV-CLASS-QUALIFIED\n"
        "      rule: Qualified Class::method binding must resolve accurately\n"
        "      test_binding: tests/test_classes.py::TestSecondSuite::test_shared_name\n"
        "    - id: INV-CLASS-WRONG-SUITE\n"
        "      rule: Binding to TestFirstSuite must not be satisfied by token only in TestSecondSuite\n"
        "      test_binding: tests/test_classes.py::TestFirstSuite::test_shared_name\n"
        "---\n# Cap\n",
        encoding="utf-8",
    )

    (tests_dir / "test_classes.py").write_text(
        "class TestFirstSuite:\n"
        "    def test_shared_name(self):\n"
        '        """Verifies INV-CLASS-FIRST."""\n'
        "        assert True\n\n"
        "class TestSecondSuite:\n"
        "    def test_shared_name(self):\n"
        '        """Verifies INV-CLASS-QUALIFIED and INV-CLASS-WRONG-SUITE."""\n'
        "        assert True\n",
        encoding="utf-8",
    )

    from eidos.vcs.drift import detect_orphan_invariants, extract_invariants_and_verify

    invs = extract_invariants_and_verify(eidos_dir, tmp_path)
    inv_map = {i.invariant_id: i for i in invs}
    assert inv_map["INV-CLASS-FIRST"].has_test_coverage is True
    assert inv_map["INV-CLASS-QUALIFIED"].has_test_coverage is True
    assert inv_map["INV-CLASS-WRONG-SUITE"].has_test_coverage is False

    # Also verify uncached all_tests_content path and underscore-containing orphan invariant detection
    raw_content = {"tests/test_classes.py": (tests_dir / "test_classes.py").read_text(encoding="utf-8")}
    orphans = detect_orphan_invariants(
        tmp_path, {"INV-CLASS-FIRST", "INV-CLASS-QUALIFIED"}, all_tests_content=raw_content
    )
    assert orphans == [("INV-CLASS-WRONG-SUITE", "tests/test_classes.py::TestSecondSuite::test_shared_name")]


def test_nested_docs_subpackage_treated_as_code(tmp_path):
    """INV-DRIFT-DETECTION-ACCURACY: root-anchored docs/ exempts docs, but nested src/pkg/docs is code."""
    changed = [
        "docs/guide.md",
        "docs/sub/readme.md",
        "src/pkg/docs/renderer.py",
        "src/docs/builder.py",
    ]
    res = classify_changed_files(changed, repo_root=tmp_path)
    assert set(res.doc_files) == {"docs/guide.md", "docs/sub/readme.md"}
    assert set(res.code_files) == {"src/pkg/docs/renderer.py", "src/docs/builder.py"}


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


def test_src_test_helpers_and_package_path_test_classification(tmp_path, monkeypatch):
    """DLT-2026-051: src/app/test_helpers.py and <package_path>/test_helpers.py are production code, while nested tests/ is test."""
    from eidos.core.workspace.project import is_polyglot_test_file
    from eidos.vcs.drift import classify_changed_files

    assert is_polyglot_test_file("src/app/test_helpers.py", repo_root=tmp_path) is False
    assert (
        is_polyglot_test_file("backend/app/test_helpers.py", repo_root=tmp_path, package_paths=["backend/app"]) is False
    )
    assert is_polyglot_test_file("src/pkg/tests/test_unit.py", repo_root=tmp_path) is True

    # Calling with relative path when CWD is <repo>/tests must not prepend tests/
    tests_cwd = tmp_path / "tests"
    tests_cwd.mkdir(parents=True)
    monkeypatch.chdir(tests_cwd)
    assert is_polyglot_test_file("src/app/test_helpers.py", repo_root=tmp_path) is False

    classified = classify_changed_files(
        ["src/app/test_helpers.py", "src/pkg/tests/test_unit.py"],
        repo_root=tmp_path,
    )
    assert "src/app/test_helpers.py" in classified.code_files
    assert "src/pkg/tests/test_unit.py" in classified.test_files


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


def test_dlt_2026_068_unquoted_git_paths_container_invariants_and_reconcile(tmp_path):
    """Verify DLT-2026-068: unquoted git paths and top-level tech/container invariants."""  # eidos:fixture
    import subprocess

    from eidos.core.workspace.project import get_tracked_files
    from eidos.vcs.diff import get_git_diff_files
    from eidos.vcs.drift import extract_invariants_and_verify

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # 1. File with spaces and non-ASCII characters must not be returned quoted/octal-escaped
    src_dir = tmp_path / "src" / "pkg"
    src_dir.mkdir(parents=True)
    unicode_rel = "src/pkg/my café.py"
    (tmp_path / unicode_rel).write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "initial")

    tracked = get_tracked_files(tmp_path)
    assert tracked is not None
    assert unicode_rel in tracked

    (tmp_path / unicode_rel).write_text("def greet(name: str):\n    return name\n", encoding="utf-8")
    diff_files = get_git_diff_files(tmp_path, uncommitted=True)
    assert unicode_rel in diff_files

    # 2. Top-level tech/container invariants and components invariants
    eidos_dir = tmp_path / "eidos"
    cnts_dir = eidos_dir / "architecture" / "containers"
    caps_dir = eidos_dir / "domains" / "core" / "capabilities"
    cnts_dir.mkdir(parents=True)
    caps_dir.mkdir(parents=True)
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    (cnts_dir / "pkg.md").write_text(
        """---
type: tech/container
id: CNT-PKG
title: Pkg Container
container_type: library
runtime: Python
source_path: src/pkg
invariants:
  - id: INV-CNT-TOP-LEVEL
    rule: Container-level invariant
    test_binding: tests/test_pkg.py::test_cnt_top
---
# Pkg Container
""",
        encoding="utf-8",
    )
    cmps_dir = eidos_dir / "architecture" / "components"
    cmps_dir.mkdir(parents=True, exist_ok=True)
    (cmps_dir / "c4-internal.md").write_text(
        """---
type: tech/component
id: CMP-C4-INTERNAL
title: C4 Internal
container: CNT-PKG
source_path: src/pkg/internal.py
invariants:
  - id: INV-CMP-C4-INTERNAL
    rule: C4 internal component invariant
    test_binding: tests/test_pkg.py::test_c4_internal
---
# C4 Internal
""",
        encoding="utf-8",
    )
    (caps_dir / "cap-pkg.md").write_text(
        """---
type: product/capability
id: CAP-PKG-001
title: Pkg Capability
domain: DOM-CORE
status: active
business:
  jtbd: Run Pkg
technical:
  containers:
    - CNT-PKG
---
# Pkg Capability
""",
        encoding="utf-8",
    )
    (tests_dir / "test_pkg.py").write_text(
        "# INV-CNT-TOP-LEVEL\ndef test_cnt_top():\n    assert True\n\n\n"
        "# INV-CMP-C4-INTERNAL\ndef test_c4_internal():\n    assert True\n",
        encoding="utf-8",
    )

    invs = {inv.invariant_id: inv for inv in extract_invariants_and_verify(eidos_dir, tmp_path)}
    assert invs["INV-CNT-TOP-LEVEL"].has_test_coverage is True
    assert invs["INV-CNT-TOP-LEVEL"].spec_id == "CNT-PKG"
    assert invs["INV-CMP-C4-INTERNAL"].has_test_coverage is True
    assert invs["INV-CMP-C4-INTERNAL"].spec_id == "CMP-C4-INTERNAL"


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


def test_nested_spec_subpackage_treated_as_code(tmp_path):
    """Verify nested src/.../spec/*.py and src/.../testing/*.py subpackages are classified as code_files while root spec/, testing/, and nested tests/ are test_files."""
    from eidos.core.workspace.project import is_polyglot_test_file

    assert is_polyglot_test_file("src/pkg/spec/validator.py", repo_root=tmp_path) is False
    assert is_polyglot_test_file("src/pkg/specs/models.py", repo_root=tmp_path) is False
    assert is_polyglot_test_file("src/pkg/testing/helpers.py", repo_root=tmp_path) is False
    assert is_polyglot_test_file("spec/auth_helper.py", repo_root=tmp_path) is True
    assert is_polyglot_test_file("testing/python/approx.py", repo_root=tmp_path) is True
    assert is_polyglot_test_file("src/pkg/tests/test_validator.py", repo_root=tmp_path) is True

    classified = classify_changed_files(
        [
            "src/pkg/spec/validator.py",
            "src/pkg/specs/models.py",
            "src/pkg/testing/helpers.py",
            "spec/auth_helper.py",
            "testing/python/approx.py",
            "src/pkg/tests/test_validator.py",
        ],
        repo_root=tmp_path,
    )
    assert set(classified.code_files) == {
        "src/pkg/spec/validator.py",
        "src/pkg/specs/models.py",
        "src/pkg/testing/helpers.py",
    }
    assert set(classified.test_files) == {
        "spec/auth_helper.py",
        "testing/python/approx.py",
        "src/pkg/tests/test_validator.py",
    }


def test_deep_review_subsystem_4_shallow_clone_deleted_spec_and_json_cli(tmp_path):
    """Verify shallow clone auto-discovery fails closed, deleted specs are not substantive updates,
    and SpecValidator rejects frontmatter-less .md files."""
    import subprocess

    import pytest

    from eidos.core.spec.validator import SpecValidator
    from eidos.vcs.diff import GitResolutionError, _resolve_base_and_merge_base
    from eidos.vcs.structural import _SpecDiffInspector

    # 1. Deleted spec (new is None) is NOT treated as a substantive spec update
    inspector = _SpecDiffInspector(
        tmp_path,
        base_ref=None,
        head_ref="HEAD",
        uncommitted=True,
    )
    inspector._versions["eidos/architecture/containers/cnt-x.md"] = (
        "---\nid: CNT-X\n---\n# Old\n",
        None,
    )
    assert inspector.is_substantive("eidos/architecture/containers/cnt-x.md") is False

    # 2. Shallow clone (.git/shallow exists) fails closed when base_ref is not resolvable during auto-discovery
    repo = tmp_path / "shallow_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    (repo / ".git" / "shallow").write_text("deadbeef\n", encoding="utf-8")
    with pytest.raises(GitResolutionError, match="shallow"):
        _resolve_base_and_merge_base(repo, base_ref=None, head_ref="HEAD")

    # 3. SpecValidator surfaces non-exempt .md missing YAML frontmatter
    dom_dir = tmp_path / "eidos" / "domains"
    dom_dir.mkdir(parents=True, exist_ok=True)
    (dom_dir / "dom-test.md").write_text("# Missing Frontmatter\nBody only.\n", encoding="utf-8")
    val_rep = SpecValidator().validate_directory(tmp_path / "eidos")
    assert not val_rep.is_clean
    assert any("frontmatter delimiter ('---')" in msg for msgs in val_rep.schema_errors.values() for msg in msgs)


def test_real_git_structural_and_design_drift_and_cache_mtime_hit(tmp_path):
    """End-to-end Git test (zero diff/version mocks) for structural drift, comment-only vs substantive spec edit,
    design token drift, HEAD==main fallback to HEAD~1, invalid head_ref, and test_binding_cache SHA-256 hit."""  # eidos:fixture
    import os
    import sqlite3
    import subprocess
    import time

    import pytest

    import eidos.core.index.graph.graph_index as gi
    from eidos.vcs.diff import GitResolutionError
    from eidos.vcs.drift import detect_drift
    from eidos.vcs.invariants import _load_or_update_test_binding_cache

    repo = tmp_path / "real_git_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    ds_dir = eidos_dir / "design" / "systems" / "core"
    clt_dir = eidos_dir / "design" / "clients" / "web"
    pol_dir = eidos_dir / "policies"
    svc_dir = repo / "src" / "svc"
    tests_dir = repo / "tests"
    for d in (cnt_dir, ds_dir, clt_dir, pol_dir, svc_dir, tests_dir):
        d.mkdir(parents=True)

    cnt_file = cnt_dir / "cnt-svc.md"
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Order Service\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/svc\n"
        "---\n"
        "# Order Service\n\n"
        "Baseline architecture.\n",
        encoding="utf-8",
    )
    tokens_file = ds_dir / "tokens.json"
    tokens_file.write_text(
        '{"color": {"primary": {"$value": "#0055ff", "$type": "color"}}}',
        encoding="utf-8",
    )
    (ds_dir / "system.md").write_text(
        "---\n"
        "type: design/system\n"
        "id: DS-CORE\n"
        "title: Core Tokens\n"
        "status: active\n"
        "tokens:\n"
        "  spec_format: w3c_design_tokens\n"
        "  manifest: tokens.json\n"
        "---\n"
        "# Core Tokens\n",
        encoding="utf-8",
    )
    (clt_dir / "client.md").write_text(
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "platform: web-spa\n"
        "container: CNT-SVC\n"
        "design_system: DS-CORE\n"
        "---\n"
        "# Web Client\n",
        encoding="utf-8",
    )
    (pol_dir / "pol.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-SVC-001\n"
        "title: Service Policy\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"
        "    rule: Service handler must be tested.\n"
        "    test_binding: tests/test_svc.py::test_inv_svc\n"
        "---\n"
        "# Service Policy\n",
        encoding="utf-8",
    )
    handler_py = svc_dir / "handler.py"
    handler_py.write_text("def health() -> bool:\n    return True\n", encoding="utf-8")
    theme_css = svc_dir / "theme.css"
    theme_css.write_text(":root { --color-primary: #0055ff; }\n", encoding="utf-8")
    test_file = tests_dir / "test_svc.py"
    test_file.write_text("def test_inv_svc():\n    # INV-SVC-001\n    assert True\n", encoding="utf-8")

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial baseline"], cwd=repo, check=True, capture_output=True)

    try:
        # 1. Structural addition in code + comment-only edit in cnt-svc.md -> drift detected!
        handler_py.write_text(
            "def health() -> bool:\n    return True\n\ndef process_order(order_id: str) -> dict:\n    return {'id': order_id}\n",
            encoding="utf-8",
        )
        cnt_file.write_text(
            cnt_file.read_text(encoding="utf-8") + "<!-- trivial comment only -->\n",
            encoding="utf-8",
        )
        rep1 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep1.drift_detected is True
        assert len(rep1.trivially_covered_files) >= 1
        assert "CNT-SVC" in rep1.touched_components

        # 2. Substantive update to cnt-svc.md -> structural drift resolved!
        cnt_file.write_text(
            cnt_file.read_text(encoding="utf-8") + "\nAdded process_order endpoint handler.\n",
            encoding="utf-8",
        )
        rep2 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep2.drift_detected is False

        # 3. Modify CSS token in src/svc/theme.css without updating tokens.json -> design drift detected!
        theme_css.write_text(":root { --color-primary: #ff0055; }\n", encoding="utf-8")
        rep3 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep3.drift_detected is True
        assert len(rep3.uncovered_design_files) >= 1

        # 4. Update tokens.json -> design drift resolved!
        tokens_file.write_text(
            '{"color": {"primary": {"$value": "#ff0055", "$type": "color"}}}',
            encoding="utf-8",
        )
        rep4 = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
        assert rep4.drift_detected is False

        # 5. Commit on main so HEAD == main, then run detect_drift(uncommitted=False) to exercise HEAD~1 fallback
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "feat: add process_order and update tokens"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        rep_committed = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=False)
        assert rep_committed.drift_detected is False
        assert "src/svc/handler.py" in rep_committed.classification.code_files

        # 6. Invalid head_ref raises GitResolutionError
        with pytest.raises(GitResolutionError, match="Cannot resolve head Git reference"):
            detect_drift(repo_root=repo, eidos_dir=eidos_dir, head_ref="nonexistent-head-999", uncommitted=False)

        # 7. test_binding_cache SHA-256 hit when mtime_ns changes but content is identical
        _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
        db_path = eidos_dir / ".cache" / "index.db"
        bump_ns = time.time_ns() + 5_000_000_000
        os.utime(test_file, ns=(bump_ns, bump_ns))
        cached = _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
        assert "tests/test_svc.py" in cached
        import contextlib

        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            cached_mtime = conn.execute(
                "SELECT mtime_ns FROM test_binding_cache WHERE file_path = 'tests/test_svc.py';"
            ).fetchone()
            assert cached_mtime is not None and cached_mtime[0] == test_file.stat().st_mtime_ns
    finally:
        if gi._INDEX_INSTANCE is not None:
            gi._INDEX_INSTANCE.close()
            gi._INDEX_INSTANCE = None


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
    orig_base_fn = getattr(drift_mod, "_resolve_base_ref", None)
    orig_mb_fn = getattr(drift_mod, "_resolve_merge_base", None)
    (repo / ".git" / "shallow").write_text("deadbeef\n", encoding="utf-8")
    try:
        drift_mod._resolve_base_ref = lambda _r, _b=None: None  # type: ignore[attr-defined]
        drift_mod._resolve_merge_base = lambda _r, _b, _h="HEAD", fail_loudly=False: None  # type: ignore[attr-defined]
        with pytest.raises(GitResolutionError, match="shallow clone"):
            _resolve_base_and_merge_base(repo, base_ref=None, head_ref="HEAD")
        drift_mod._resolve_base_ref = lambda _r, _b=None: "origin/main"  # type: ignore[attr-defined]
        with pytest.raises(GitResolutionError, match="shallow clone"):
            _resolve_base_and_merge_base(repo, base_ref=None, head_ref="HEAD")
    finally:
        if orig_base_fn is not None:
            drift_mod._resolve_base_ref = orig_base_fn  # type: ignore[attr-defined]
        else:
            delattr(drift_mod, "_resolve_base_ref")
        if orig_mb_fn is not None:
            drift_mod._resolve_merge_base = orig_mb_fn  # type: ignore[attr-defined]
        else:
            delattr(drift_mod, "_resolve_merge_base")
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


def test_dlt_2026_085_planned_mode_scope_from_mutations_targets_and_diff_helpers(tmp_path: Path, monkeypatch) -> None:
    """DLT-2026-085 (# eidos:fixture): Verify detect_drift derives Planned Mode scope strictly from
    mutations[].target (ignoring legacy affects/blast_radius) and cover vcs/diff.py helpers."""
    import subprocess

    from eidos.core.workspace.project import get_tracked_files
    from eidos.vcs.diff import (
        GitResolutionError,
        _has_structural_ast_change,
        collect_polyglot_test_files,
        get_git_diff_files,
    )

    # 1. DLT-2026-085: Active delta mutating CNT-OTHER does not authorize edits to src/pkg/svc.py (owned by CNT-X),
    #    even if legacy affects/blast_radius lists CNT-X.
    dlt_rel = "eidos/deltas/dlt-2026-085-test.md"
    dlt_unscoped = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-085\n"
        "title: Unscoped Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: refactor\n"
        "  motivation: Test scope\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-OTHER\n"
        "affects:\n"
        "  containers:\n"
        "    - CNT-X\n"
        "blast_radius:\n"
        "  impacted_containers:\n"
        "    - CNT-X\n"
        "---\n"
        "# Unscoped\n\nAdds `Foo` handler.\n"
    )
    root_unscoped = tmp_path / "unscoped_delta"
    env_unscoped = _diff_aware_env(
        root_unscoped,
        monkeypatch,
        changed=["src/pkg/svc.py", dlt_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            dlt_rel: (None, dlt_unscoped),
        },
        extra_files={dlt_rel: dlt_unscoped},
    )
    res_unscoped = detect_drift(repo_root=root_unscoped, eidos_dir=env_unscoped)
    assert res_unscoped.drift_detected is True
    assert any("src/pkg/svc.py" in s and "CNT-X" in s for s in res_unscoped.remediation_suggestions)

    # When mutations[].target targets CNT-X, Planned Mode authorizes src/pkg/svc.py
    dlt_scoped = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-085\n"
        "title: Scoped Delta\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: refactor\n"
        "  motivation: Test scope\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-X\n"
        "---\n"
        "# Scoped\n\nAdds `Foo` handler.\n"
    )
    root_scoped = tmp_path / "scoped_delta"
    env_scoped = _diff_aware_env(
        root_scoped,
        monkeypatch,
        changed=["src/pkg/svc.py", dlt_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            dlt_rel: (None, dlt_scoped),
        },
        extra_files={dlt_rel: dlt_scoped},
    )
    res_scoped = detect_drift(repo_root=root_scoped, eidos_dir=env_scoped)
    assert res_scoped.drift_detected is False
    assert not any("src/pkg/svc.py" in s for s in res_scoped.remediation_suggestions)

    # 2. Cover vcs/diff.py helpers: _has_structural_ast_change, collect_polyglot_test_files (non-git + missing), get_git_diff_files
    assert _has_structural_ast_change("def a(): return 1\n", "def a(x): return x\n", "src/a.py") is True
    assert _has_structural_ast_change("def a(): return 1\n", "def a(): return 2\n", "src/a.py") is False
    assert collect_polyglot_test_files(tmp_path / "nonexistent_dir") == {}

    nongit_dir = tmp_path / "nongit_ws"
    (nongit_dir / "tests").mkdir(parents=True)
    (nongit_dir / "tests" / "test_sample.py").write_text("def test_one(): pass\n", encoding="utf-8")
    collected_nongit = collect_polyglot_test_files(nongit_dir)
    assert "tests/test_sample.py" in collected_nongit

    # Real git repo diff with merge_base, invalid base_ref raising GitResolutionError, and get_tracked_files
    git_ws = tmp_path / "git_diff_ws"
    git_ws.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@eidos.dev"], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=git_ws, check=True, capture_output=True)
    (git_ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c1"], cwd=git_ws, check=True, capture_output=True)
    c1_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=git_ws, check=True, capture_output=True, text=True
    ).stdout.strip()
    (git_ws / "b.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=git_ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c2"], cwd=git_ws, check=True, capture_output=True)

    assert get_git_diff_files(git_ws, base_ref=c1_sha, head_ref="HEAD", merge_base=c1_sha) == ["b.py"]
    assert get_git_diff_files(git_ws, base_ref=c1_sha, head_ref="HEAD", merge_base="") == ["b.py"]
    assert set(get_tracked_files(git_ws, include_untracked=False)) == {"a.py", "b.py"}
    with pytest.raises(GitResolutionError):
        get_git_diff_files(
            git_ws, base_ref="bad_nonexistent_ref_xyz", head_ref="HEAD", merge_base="bad_nonexistent_ref_xyz"
        )


def test_origin_main_head_fallback_remediation_prompt_and_line_level_fixture(tmp_path):
    """Verify Bugs 2, 13, 14: origin/main==HEAD advances to HEAD~1, generate_remediation_prompt includes validation/invariant
    errors alongside code_files, and line-level # eidos:fixture skips only that line."""  # eidos:fixture
    import subprocess

    from eidos.core.spec.validator import ValidationReport
    from eidos.vcs.diff import ChangedFilesClassification, _resolve_base_and_merge_base, get_git_diff_files
    from eidos.vcs.drift import DriftCheckResult, InvariantTrace, detect_orphan_invariants, generate_remediation_prompt

    # 1. Bug 2: When both origin/main and main point to HEAD, _resolve_base_and_merge_base advances to HEAD~1
    repo = tmp_path / "origin_main_repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    (repo / "first.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c1"], cwd=repo, check=True, capture_output=True)
    (repo / "second.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c2"], cwd=repo, check=True, capture_output=True)
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", head_sha],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    resolved_base, _resolved_mb, fell_back = _resolve_base_and_merge_base(repo, None, "HEAD")
    assert fell_back is False
    assert resolved_base == "HEAD~1"
    assert get_git_diff_files(repo, uncommitted=False) == ["second.py"]

    # 2. Bug 13: generate_remediation_prompt renders validation_errors, uncovered_invariants, and orphan_invariants even when code_files is non-empty
    val_rep = ValidationReport(
        schema_errors={"eidos/policies/bad.md": ["Missing required 'rule'"]},
        broken_references=["CMP-GHOST referenced in CNT-CORE"],
    )
    drift_res = DriftCheckResult(
        is_clean=False,
        drift_detected=True,
        workflow_mode="direct",
        classification=ChangedFilesClassification(code_files=["src/app.py"]),
        validation_report=val_rep,
        touched_components=["CNT-CORE"],
        invariants=[
            InvariantTrace(
                invariant_id="INV-UNCOVERED-001",
                rule="Must be covered.",
                spec_path="eidos/policies/pol.md",
                spec_id="POL-001",
                test_binding="tests/test_app.py::test_missing",
                has_test_coverage=False,
                matching_tests=[],
            )
        ],
        orphan_invariants=[("INV-ORPHAN-999", "tests/test_app.py::test_orphan")],
    )
    prompt = generate_remediation_prompt(drift_res)
    assert "Modified Source Code Files (causing drift):" in prompt
    assert "src/app.py" in prompt
    assert "Governance & Verification Failures:" in prompt
    assert "Missing required 'rule'" in prompt
    assert "CMP-GHOST referenced in CNT-CORE" in prompt
    assert "Broken invariant binding: `INV-UNCOVERED-001`" in prompt
    assert "Orphan invariant reference: `INV-ORPHAN-999`" in prompt

    # 3. Bug 14: Line-level # eidos:fixture inside a test function suppresses only that line, not the whole function
    fixture_ws = tmp_path / "line_fixture_ws"
    (fixture_ws / "eidos").mkdir(parents=True)
    (fixture_ws / "tests").mkdir(parents=True)
    test_content = (
        "def test_mixed_lines():\n"
        "    synthetic = 'INV-LINE-IGNORED-001'  # " + "eidos:fixture\n"
        "    real_orphan = 'INV-LINE-ORPHAN-002'\n"
        "    assert synthetic and real_orphan\n"
    )
    (fixture_ws / "tests" / "test_line_fixture.py").write_text(test_content, encoding="utf-8")

    # Both uncached (all_tests_content provided) and cached (all_tests_content=None) must match
    uncached_orphans = detect_orphan_invariants(
        fixture_ws, set(), all_tests_content={"tests/test_line_fixture.py": test_content}
    )
    cached_orphans = detect_orphan_invariants(fixture_ws, set(), eidos_dir=fixture_ws / "eidos")
    assert uncached_orphans == [("INV-LINE-ORPHAN-002", "tests/test_line_fixture.py::test_mixed_lines")]
    assert cached_orphans == [("INV-LINE-ORPHAN-002", "tests/test_line_fixture.py::test_mixed_lines")]


def test_class_qualified_test_binding_rejects_wrong_class_fallback(tmp_path: Path) -> None:
    """Verify B2: class-qualified test_binding (tests/test_cls.py::WrongClass::test_foo) is rejected when only
    RightClass::test_foo exists, while RightClass::test_foo and unqualified test_foo both match."""  # eidos:fixture
    from eidos.vcs.invariants import _verify_single_invariant, extract_invariants_and_verify

    repo = tmp_path / "cls_binding_repo"
    eidos_dir = repo / "eidos"
    pol_dir = eidos_dir / "policies"
    tests_dir = repo / "tests"
    pol_dir.mkdir(parents=True)
    tests_dir.mkdir(parents=True)

    test_code = (
        "class RightClass:\n"
        "    def test_foo(self):\n"
        "        # INV-CLS-RIGHT\n"
        "        # INV-CLS-WRONG\n"
        "        # INV-CLS-UNQUAL\n"
        "        assert True\n"
    )
    (tests_dir / "test_cls.py").write_text(test_code, encoding="utf-8")

    (pol_dir / "pol-cls.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-CLS-001\n"
        "title: Class Binding Policy\n"
        "category: quality\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-CLS-RIGHT\n"
        "    rule: Matches RightClass::test_foo\n"
        "    test_binding: tests/test_cls.py::RightClass::test_foo\n"
        "  - id: INV-CLS-WRONG\n"
        "    rule: Must not match WrongClass::test_foo\n"
        "    test_binding: tests/test_cls.py::WrongClass::test_foo\n"
        "  - id: INV-CLS-UNQUAL\n"
        "    rule: Unqualified test_foo matches RightClass::test_foo\n"
        "    test_binding: tests/test_cls.py::test_foo\n"
        "---\n# Class Binding Policy\n",
        encoding="utf-8",
    )

    # 1. Cached path via extract_invariants_and_verify
    traces = {t.invariant_id: t for t in extract_invariants_and_verify(eidos_dir, repo)}
    assert traces["INV-CLS-RIGHT"].has_test_coverage is True
    assert traces["INV-CLS-WRONG"].has_test_coverage is False
    assert traces["INV-CLS-UNQUAL"].has_test_coverage is True

    # 2. Uncached string path via _verify_single_invariant
    raw_map: dict[str, object] = {"tests/test_cls.py": test_code}
    assert _verify_single_invariant("INV-CLS-RIGHT", "tests/test_cls.py::RightClass::test_foo", repo, raw_map, {}) != []
    assert _verify_single_invariant("INV-CLS-WRONG", "tests/test_cls.py::WrongClass::test_foo", repo, raw_map, {}) == []
    assert _verify_single_invariant("INV-CLS-UNQUAL", "tests/test_cls.py::test_foo", repo, raw_map, {}) != []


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


def test_group_c2_fixture_docstrings_decorators_class_top_level_orphans_and_combined_invariants(tmp_path: Path) -> None:
    """Verify C2: docstring/block-comment eidos:fixture with dict decorators, top-level + class same-name orphan retention, and combined invariants."""  # eidos:fixture
    from eidos.vcs.invariants import detect_orphan_invariants, extract_invariants_and_verify

    repo = tmp_path / "c2_repo"
    eidos_dir = repo / "eidos"
    dom_dir = eidos_dir / "domains" / "core"
    cap_dir = dom_dir / "capabilities"
    cnt_dir = eidos_dir / "architecture" / "containers"
    tests_dir = repo / "tests"
    for d in (dom_dir, cap_dir, cnt_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. File with docstring-only eidos:fixture and a @decorator({"k": 1}) containing ':' and '{'
    test_doc_fix = (
        "import pytest\n\n"
        "@pytest.mark.parametrize(\n"
        "    'cfg',\n"
        "    [{'mode': 'strict'}],\n"
        ")\n"
        "def test_decorated_fixture(cfg: dict) -> None:\n"
        '    """Synthetic test fixture (eidos:fixture)."""\n'
        "    fake = 'INV-DOCSTRING-IGNORED-001'\n"
        "    assert fake and cfg\n\n"
        "def test_real_orphan() -> None:\n"
        "    x = 'INV-DOCSTRING-REAL-ORPHAN-002'\n"
        "    assert x\n"
    )
    (tests_dir / "test_doc_fixture.py").write_text(test_doc_fix, encoding="utf-8")

    # 2. File with both top-level test_same() and class TestSuite.test_same()
    test_collision = (
        "def test_same():\n"
        "    # INV-TOP-LEVEL-ORPHAN\n"
        "    assert True\n\n"
        "class TestSuite:\n"
        "    def test_same(self):\n"
        "        # INV-CLASS-LEVEL-ORPHAN\n"
        "        assert True\n"
    )
    (tests_dir / "test_collision.py").write_text(test_collision, encoding="utf-8")

    # Check both cached and uncached orphan detection
    cached_orphans = detect_orphan_invariants(repo, set(), eidos_dir=eidos_dir)
    uncached_orphans = detect_orphan_invariants(
        repo,
        set(),
        all_tests_content={
            "tests/test_doc_fixture.py": test_doc_fix,
            "tests/test_collision.py": test_collision,
        },
    )
    for orphan_list in (cached_orphans, uncached_orphans):
        orphan_ids = {oid for oid, _ in orphan_list}
        assert "INV-DOCSTRING-IGNORED-001" not in orphan_ids
        assert "INV-DOCSTRING-REAL-ORPHAN-002" in orphan_ids
        assert ("INV-TOP-LEVEL-ORPHAN", "tests/test_collision.py::test_same") in orphan_list
        assert ("INV-CLASS-LEVEL-ORPHAN", "tests/test_collision.py::TestSuite::test_same") in orphan_list
        assert ("INV-CLASS-LEVEL-ORPHAN", "tests/test_collision.py::test_same") not in orphan_list

    # 3. Domain and Container with BOTH top-level invariants and technical.invariants
    (dom_dir / "domain.md").write_text(
        """---
type: product/domain
id: DOM-CORE
title: Core Domain
invariants:
  - id: INV-DOM-TOP
    rule: Domain top invariant
    test_binding: tests/test_invs.py::test_all_invs
technical:
  invariants:
    - id: INV-DOM-TECH
      rule: Domain technical invariant
      test_binding: tests/test_invs.py::test_all_invs
---
# Core Domain
""",
        encoding="utf-8",
    )
    (cnt_dir / "cnt.md").write_text(
        """---
type: tech/container
id: CNT-BOTH
title: Both Container
source_path: src
invariants:
  - id: INV-CNT-TOP
    rule: Container top invariant
    test_binding: tests/test_invs.py::test_all_invs
technical:
  invariants:
    - id: INV-CNT-TECH
      rule: Container technical invariant
      test_binding: tests/test_invs.py::test_all_invs
---
# Both Container
""",
        encoding="utf-8",
    )
    (cap_dir / "cap.md").write_text(
        """---
type: product/capability
id: CAP-BOTH
title: Both Capability
domain: DOM-CORE
invariants:
  - id: INV-CAP-TOP
    rule: Capability top invariant
    test_binding: tests/test_invs.py::test_all_invs
technical:
  invariants:
    - id: INV-CAP-TECH
      rule: Capability technical invariant
      test_binding: tests/test_invs.py::test_all_invs
---
# Both Capability
""",
        encoding="utf-8",
    )
    (tests_dir / "test_invs.py").write_text(
        "def test_all_invs():\n"
        "    # INV-DOM-TOP INV-DOM-TECH INV-CNT-TOP INV-CNT-TECH INV-CAP-TOP INV-CAP-TECH\n"
        "    assert True\n",
        encoding="utf-8",
    )

    traces = {t.invariant_id: t for t in extract_invariants_and_verify(eidos_dir, repo)}
    for expected_id in ("INV-DOM-TOP", "INV-DOM-TECH", "INV-CNT-TOP", "INV-CNT-TECH", "INV-CAP-TOP", "INV-CAP-TECH"):
        assert expected_id in traces
        assert traces[expected_id].has_test_coverage is True


def test_group_c3_mode_only_noop_diff_and_delta_file_path_targets(tmp_path: Path, monkeypatch) -> None:
    """Verify C3: identical old/new content in real/versioned diff is not treated as structural/design drift, and file-path delta targets resolve."""  # eidos:fixture
    # 1. Identical old_c == new_c (e.g. git chmod mode-only change) on .py and .css -> zero drift!
    ws_noop = tmp_path / "c3_noop"
    env_noop = _diff_aware_env(
        ws_noop,
        monkeypatch,
        changed=["src/pkg/svc.py", "src/pkg/theme.css"],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_OLD),
            "src/pkg/theme.css": (":root { --c: #000; }\n", ":root { --c: #000; }\n"),
        },
        extra_files={"src/pkg/theme.css": ":root { --c: #000; }\n"},
    )
    res_noop = detect_drift(repo_root=ws_noop, eidos_dir=env_noop)
    assert res_noop.drift_detected is False
    assert res_noop.body_only_code_files == []
    assert res_noop.uncovered_design_files == []
    res_noop_strict = detect_drift(repo_root=ws_noop, eidos_dir=env_noop, strict=True)
    assert res_noop_strict.drift_detected is False
    assert res_noop_strict.body_only_code_files == []

    # 2. Active SpecDelta whose mutation target is a .md path (eidos/architecture/containers/x.md)
    #    and only exists in head_ref (_fetch_versions) satisfies Planned Mode!
    dlt_rel = "eidos/deltas/dlt-2026-090-path.md"
    dlt_content = """---
type: delta/mutation
id: DLT-2026-090
title: Path Target Delta
status: proposed
intent:
  kind: feature
  motivation: Support path target in mutations
mutations:
  - operation: modify
    target: eidos/architecture/containers/x.md
---
# Path Target Delta
"""
    ws_dlt = tmp_path / "c3_delta_path"
    env_dlt = _diff_aware_env(
        ws_dlt,
        monkeypatch,
        changed=["src/pkg/svc.py", dlt_rel],
        versions={
            "src/pkg/svc.py": (_CODE_OLD, _CODE_WITH_CLASS),
            dlt_rel: (None, dlt_content),
        },
    )
    res_dlt = detect_drift(repo_root=ws_dlt, eidos_dir=env_dlt, uncommitted=False)
    assert res_dlt.workflow_mode == "planned"
    assert res_dlt.drift_detected is False


def test_group_c4_incremental_sync_design_eviction_ownership_component_ref_and_consumes_api(tmp_path: Path) -> None:
    """Verify C4: incremental sync evicts stale styles_container/inferred_path and preserves consumes_api edges."""  # eidos:fixture
    import os
    import time

    from eidos.core.index.graph.graph_index import ArchitecturalIndex

    repo = tmp_path / "c4_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    ds_dir = eidos_dir / "design" / "systems"
    clt_dir = eidos_dir / "design" / "clients"
    old_pkg = repo / "src" / "old_pkg"
    new_pkg = repo / "src" / "new_pkg"
    for d in (cnt_dir, cmp_dir, ds_dir / "base", ds_dir / "brand", clt_dir, old_pkg, new_pkg):
        d.mkdir(parents=True, exist_ok=True)

    (old_pkg / "old_mod.py").write_text("def old_fn():\n    return 1\n", encoding="utf-8")
    (new_pkg / "new_mod.py").write_text(
        "from old_pkg.old_mod import old_fn\n\ndef new_fn():\n    return old_fn()\n",
        encoding="utf-8",
    )
    (new_pkg / "web_mod.py").write_text("def web_fn():\n    return 3\n", encoding="utf-8")

    cnt_file = cnt_dir / "web.md"
    cnt_file.write_text(
        """---
type: tech/container
id: CNT-WEB
title: Web Container
source_path: src/old_pkg
---
# Web Container
""",
        encoding="utf-8",
    )
    cmp_old_file = cmp_dir / "old.md"
    cmp_old_file.write_text(
        """---
type: tech/component
id: CMP-OLD
title: Old Module
container: CNT-WEB
source_path: src/old_pkg/old_mod.py
---
# Old Module
""",
        encoding="utf-8",
    )
    cmp_file = cmp_dir / "worker.md"
    cmp_file.write_text(
        """---
type: tech/component
id: CMP-WORKER
title: Worker
container: CNT-WEB
source_path: src/new_pkg/new_mod.py
---
# Worker
""",
        encoding="utf-8",
    )
    ds_base = ds_dir / "base" / "system.md"
    ds_base.write_text(
        """---
type: design/system
id: DS-BASE
title: Base Design System
status: active
---
# Base Design System
""",
        encoding="utf-8",
    )
    ds_brand = ds_dir / "brand" / "system.md"
    ds_brand.write_text(
        """---
type: design/system
id: DS-BRAND
title: Brand Design System
status: active
extends: DS-BASE
---
# Brand Design System
""",
        encoding="utf-8",
    )
    clt_file = clt_dir / "web.md"
    clt_file.write_text(
        """---
type: design/client
id: CLT-WEB
title: Web Client
platform: web-spa
container: CNT-WEB
design_system: DS-BRAND
---
# Web Client
""",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. AST-derived consumes_api edge between intra-container components is recorded
        consumes_edges = conn.execute(
            "SELECT source_id, target_id FROM edges WHERE rel_type = 'consumes_api';"
        ).fetchall()
        assert ("CMP-WORKER", "CMP-OLD") in [(r[0], r[1]) for r in consumes_edges]

        # 2. Initially DS-BASE styles CNT-WEB indirectly via DS-BRAND inheritance
        styles_cnt = {
            r[0]
            for r in conn.execute(
                "SELECT source_id FROM edges WHERE rel_type = 'styles_container' AND target_id = 'CNT-WEB';"
            ).fetchall()
        }
        assert styles_cnt == {"DS-BRAND", "DS-BASE"}

        # 3. Incrementally update DS-BRAND (drop extends: DS-BASE), delete CMP-OLD, and update CNT-WEB (change source_path to src/new_pkg)
        cmp_old_file.unlink()
        ds_brand.write_text(
            """---
type: design/system
id: DS-BRAND
title: Brand Design System
status: active
---
# Brand Design System
""",
            encoding="utf-8",
        )
        cnt_file.write_text(
            """---
type: tech/container
id: CNT-WEB
title: Web Container
source_path: src/new_pkg
---
# Web Container
""",
            encoding="utf-8",
        )
        bump = time.time() + 10.0
        os.utime(ds_brand, (bump, bump))
        os.utime(cnt_file, (bump, bump))

        idx.sync(force=False)

        # DS-BASE must no longer have a stale styles_container or styled_by edge to CNT-WEB
        styles_cnt_after = {
            r[0]
            for r in conn.execute(
                "SELECT source_id FROM edges WHERE rel_type = 'styles_container' AND target_id = 'CNT-WEB';"
            ).fetchall()
        }
        assert styles_cnt_after == {"DS-BRAND"}

        # Stale src/old_pkg must not remain in source_path or inferred_path; src/new_pkg must be present
        cnt_sources = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM symbol_mappings WHERE entity_id = 'CNT-WEB' AND kind IN ('package_path', 'source_path');"
            ).fetchall()
        }
        assert "src/old_pkg" not in cnt_sources
        assert "src/old_pkg/old_mod.py" not in cnt_sources
        assert "src/new_pkg" in cnt_sources
        assert "src/new_pkg/web_mod.py" in cnt_sources

        inferred = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM symbol_mappings WHERE entity_id = 'CLT-WEB' AND kind = 'inferred_path';"
            ).fetchall()
        }
        assert "src/old_pkg" not in inferred
        assert "src/old_pkg/old_mod.py" not in inferred
        assert "src/new_pkg" in inferred
        assert "src/new_pkg/new_mod.py" in inferred
    finally:
        idx.close()


def test_deep_audit_group_c_c1_through_c10(tmp_path: Path) -> None:
    """Verify deep audit Group C fixes (C1 through C10)."""  # eidos:fixture
    import os
    import time

    from eidos.core.index.ast.indexer import (
        INV_OR_POL_TOKEN_RE as _INV_OR_POL_TOKEN_RE,
    )
    from eidos.core.index.ast.indexer import (
        _has_function_level_fixture,
    )
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.spec.models import FrontmatterModel
    from eidos.vcs.diff import _discover_container_package_paths
    from eidos.vcs.invariants import (
        _verify_single_invariant,
        extract_invariants_and_verify,
    )
    from eidos.vcs.structural import _SpecDiffInspector

    # --- C2: _has_function_level_fixture handles Rust #[test], standalone # comments before @decorator, and multi-line /* ... */ ---
    rust_lines = [
        "#[test]",
        "fn test_rust_fixture() {",
        "    /* multi-line",
        "       eidos:fixture",
        "    */",
        '    let x = "INV-RUST-001";',
        "}",
    ]
    assert _has_function_level_fixture("\n".join(rust_lines), _INV_OR_POL_TOKEN_RE) is True

    py_comment_dec_lines = [
        "# Leading comment before decorator",
        "@pytest.mark.parametrize('x', [1])",
        "def test_py_fixture(x):",
        '    """Docstring with eidos:fixture."""',
        "    pass",
    ]
    assert _has_function_level_fixture("\n".join(py_comment_dec_lines), _INV_OR_POL_TOKEN_RE) is True

    # --- C6: _discover_container_package_paths handles inline list, YAML block list, and empty key ---
    cnt_dir_c6 = tmp_path / "c6_eidos" / "architecture" / "containers"
    cnt_dir_c6.mkdir(parents=True)
    (cnt_dir_c6 / "inline_list.md").write_text(
        "---\ntype: tech/container\nid: CNT-1\nsource_path: [\"src/a\", 'src/b/']\n---\n",
        encoding="utf-8",
    )
    (cnt_dir_c6 / "block_list.md").write_text(
        "---\ntype: tech/container\nid: CNT-2\nsource_path:\n  - src/c\n  - src/d  # comment\nstatus: active\n---\n",
        encoding="utf-8",
    )
    (cnt_dir_c6 / "empty_key.md").write_text(
        "---\ntype: tech/container\nid: CNT-3\nsource_path:\nstatus: active\n---\n",
        encoding="utf-8",
    )
    discovered_pkgs = _discover_container_package_paths(tmp_path / "c6_eidos")
    assert set(discovered_pkgs) == {"src/a", "src/b", "src/c", "src/d"}

    # --- C7: _SpecDiffInspector old == new vs substantive prose addition ---
    spec_txt = "---\ntype: tech/container\nid: CNT-X\n---\n# X\n"
    insp_noop = _SpecDiffInspector(
        tmp_path,
        None,
        "HEAD",
        False,
        versions_fn=lambda _p: (spec_txt, spec_txt),
    )
    assert insp_noop.is_substantive("eidos/architecture/containers/x.md") is False

    insp_sub = _SpecDiffInspector(
        tmp_path,
        None,
        "HEAD",
        False,
        versions_fn=lambda _p: (spec_txt, spec_txt + "\nAdded container details.\n"),
    )
    assert insp_sub.is_substantive("eidos/architecture/containers/x.md") is True

    # --- C8: _verify_single_invariant with "::::" and extract_invariants_and_verify skipping README.md & _partial.md ---
    assert _verify_single_invariant("INV-1", "::::", tmp_path, {}, {}) == []

    # --- C10: FrontmatterModel.source_paths deduplicates source_path entries ---
    fm_c10 = FrontmatterModel.model_validate(
        {"id": "CNT-C10", "type": "tech/container", "source_path": ["src/pkg", "src/pkg", "src/alt"]}
    )
    assert fm_c10.source_paths() == ["src/pkg", "src/alt"]

    # --- C3, C4, C5, C8, C9, C10: ArchitecturalIndex sync, domain invariants, duplicate ID protection, file_path in context/query, symbol_mappings test_binding ---
    repo = tmp_path / "c_index_repo"
    eidos_dir = repo / "eidos"
    dom_dir = eidos_dir / "domains" / "billing"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    tests_dir = repo / "tests"
    src_owned = repo / "src" / "owned_mod"
    for d in (dom_dir, cnt_dir, cmp_dir, tests_dir, src_owned):
        d.mkdir(parents=True, exist_ok=True)

    (src_owned / "handler.py").write_text("def handle():\n    return True\n", encoding="utf-8")
    (tests_dir / "test_billing.py").write_text(
        "def test_dom_inv():\n    # INV-DOM-BILL-001\n    assert True\n",
        encoding="utf-8",
    )

    # C8: README.md and _partial.md with fake invariants should be ignored by extract_invariants_and_verify
    (eidos_dir / "README.md").write_text(
        "---\ntype: product/policy\nid: POL-README\ninvariants:\n  - id: INV-README-IGNORE\n    rule: Ignored\n---\n",
        encoding="utf-8",
    )
    (eidos_dir / "_partial.md").write_text(
        "---\ntype: product/policy\nid: POL-PARTIAL\ninvariants:\n  - id: INV-PARTIAL-IGNORE\n    rule: Ignored\n---\n",
        encoding="utf-8",
    )

    # C3: Domain with invariant
    (dom_dir / "domain.md").write_text(
        "---\n"
        "type: product/domain\n"
        "id: DOM-BILLING\n"
        "title: Billing Domain\n"
        "invariants:\n"
        "  - id: INV-DOM-BILL-001\n"
        "    rule: All invoices must balance.\n"
        "    test_binding: tests/test_billing.py::test_dom_inv\n"
        "---\n# Billing Domain\n",
        encoding="utf-8",
    )

    # C4: Canonical container CNT-BILL + colliding duplicate file
    cnt_canon = cnt_dir / "01_billing.md"
    cnt_dup = cnt_dir / "02_billing_dup.md"
    cnt_canon.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILL\n"
        "title: Canonical Billing\n"
        "source_path: src/owned_mod\n"
        "---\n# Canonical Billing\n",
        encoding="utf-8",
    )
    cnt_dup.write_text(
        "---\ntype: tech/container\nid: CNT-BILL\ntitle: Duplicate Billing\n---\n# Duplicate Billing\n",
        encoding="utf-8",
    )

    # C10: Component with non-glob directory source_path
    cmp_file = cmp_dir / "bill_mod.md"
    cmp_file.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILL-MOD\n"
        "title: Billing Module\n"
        "container: CNT-BILL\n"
        "source_path: src/owned_mod\n"
        "responsibility: Handle billing\n"
        "---\n# Billing Module\n",
        encoding="utf-8",
    )

    invs_extracted = {t.invariant_id for t in extract_invariants_and_verify(eidos_dir, repo)}
    assert "INV-DOM-BILL-001" in invs_extracted
    assert "INV-README-IGNORE" not in invs_extracted
    assert "INV-PARTIAL-IGNORE" not in invs_extracted

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # C3: INV-DOM-BILL-001 indexed in entities table with source_id == DOM-BILLING and has_test_coverage
        inv_ent = conn.execute("SELECT type, data_json FROM entities WHERE id = 'INV-DOM-BILL-001';").fetchone()
        assert inv_ent is not None and inv_ent[0] == "invariant"
        inv_meta = orjson.loads(inv_ent[1])
        assert inv_meta["source_id"] == "DOM-BILLING" and inv_meta["has_test_coverage"] is True

        # C9: test_binding row present in symbol_mappings
        tb_rows = conn.execute(
            "SELECT symbol, entity_id FROM symbol_mappings WHERE kind = 'test_binding' AND entity_id = 'INV-DOM-BILL-001';"
        ).fetchall()
        assert ("tests/test_billing.py", "INV-DOM-BILL-001") in [(r[0], r[1]) for r in tb_rows]

        # C4: Delete colliding duplicate file and run incremental sync -> canonical CNT-BILL must remain intact!
        cnt_dup.unlink()
        idx.sync(force=False)
        cnt_row = conn.execute("SELECT title, file_path FROM entities WHERE id = 'CNT-BILL';").fetchone()
        assert cnt_row is not None and cnt_row[0] == "Canonical Billing"

        # C5: query_fts and get_tiered_context_slice include file_path
        q_res = idx.query_fts("Billing")
        assert any(r.get("id") == "CNT-BILL" and r.get("file_path") for r in q_res)
        ctx_guard = idx.get_tiered_context_slice(component="CNT-BILL", tier="guardrails")
        assert any(c.get("id") == "CNT-BILL" and c.get("file_path") for c in ctx_guard.components)
        ctx_deep = idx.get_tiered_context_slice(component="CNT-BILL", tier="deep")
        assert any(c.get("id") == "CNT-BILL" and c.get("file_path") for c in ctx_deep.components)

        # C10: Creating a new file under non-glob owned_path marks index dirty and maps to CMP-BILL-MOD
        new_src = src_owned / "sub_handler.py"
        new_src.write_text("def sub():\n    return 1\n", encoding="utf-8")
        bump = time.time() + 10.0
        os.utime(new_src, (bump, bump))
        assert idx.is_dirty()[0] is True
        idx.sync(force=False)
        mapped = conn.execute(
            "SELECT entity_id FROM symbol_mappings WHERE symbol = 'src/owned_mod/sub_handler.py' AND kind = 'source_path';"
        ).fetchall()
        assert "CMP-BILL-MOD" in {r[0] for r in mapped}
    finally:
        idx.close()


def test_dlt_2026_110_batch_git_slug_ids_and_unified_test_binding_cache(tmp_path, monkeypatch):
    """Verify DLT-2026-110-BATCH-GIT:
    1. batch_read_git_blobs and _get_files_versions_batch handle multi-byte UTF-8 and missing blobs via single cat-file --batch pipe.
    2. generate_collision_free_delta_id generates DLT-YYYY-NNN-<SLUG>-<4HEX> with zero Git subprocesses, and find_spec_by_id_or_path resolves unambiguous DLT-* prefixes.
    3. sync_index populates and prunes test_binding_cache in one pass so _load_or_update_test_binding_cache achieves a warm cache hit without re-parsing test files.
    """  # eidos:fixture
    import subprocess

    import orjson

    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.lifecycle.catalog import find_spec_by_id_or_path
    from eidos.core.lifecycle.delta_engine import create_delta, generate_collision_free_delta_id
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.vcs.diff import _get_files_versions_batch, batch_read_git_blobs
    from eidos.vcs.invariants import _load_or_update_test_binding_cache

    repo = tmp_path / "batch_repo"
    init_repository(repo, title="batch-test")
    eidos_dir = repo / "eidos"

    # Pillar 1: Batched Git blob retrieval with multi-byte UTF-8 and missing object
    src_dir = repo / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    utf8_file = src_dir / "unicode_mod.py"
    utf8_content = "# Café 🚀 — Ω multi-byte UTF-8\ndef compute():\n    return 'ok'\n"
    utf8_file.write_text(utf8_content, encoding="utf-8")

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@eidos.dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo, check=True, capture_output=True)

    blobs = batch_read_git_blobs(
        repo,
        [
            ("HEAD", "src/unicode_mod.py"),
            ("HEAD", "src/does_not_exist.py"),
        ],
    )
    assert blobs[("HEAD", "src/unicode_mod.py")] == utf8_content
    assert blobs[("HEAD", "src/does_not_exist.py")] is None

    utf8_file.write_text(utf8_content + "# uncommitted edit\n", encoding="utf-8")
    versions = _get_files_versions_batch(
        repo,
        ["src/unicode_mod.py", "src/does_not_exist.py"],
        base_ref="HEAD",
        head_ref="HEAD",
        uncommitted=True,
    )
    assert versions["src/unicode_mod.py"] == (utf8_content, utf8_content + "# uncommitted edit\n")
    assert versions["src/does_not_exist.py"] == (None, None)

    # Pillar 2: Zero-Git generate_collision_free_delta_id & unambiguous DLT-* prefix resolution
    def _forbid_subprocess(*args, **kwargs):
        raise AssertionError("generate_collision_free_delta_id must not spawn any subprocess!")

    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", _forbid_subprocess)
        gen_id = generate_collision_free_delta_id(eidos_dir, raw_id="DLT-2026-110", title="Batched Git Blob Retrieval")
    assert gen_id.startswith("DLT-2026-110-BATCHED-GIT-")
    assert len(gen_id.split("-")[-1]) == 4

    d1_path = create_delta(eidos_dir, "DLT-2026-110", title="Batched Git Blob Retrieval")
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110") == d1_path
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110-BATCHED-GIT") == d1_path
    assert find_spec_by_id_or_path(eidos_dir, gen_id) == d1_path

    # Ambiguous bare prefix raises ValueError when two deltas share DLT-2026-110
    d2_path = create_delta(eidos_dir, "DLT-2026-110", title="Second Parallel Feature")
    assert d2_path != d1_path
    with pytest.raises(ValueError, match="Ambiguous specification prefix"):
        find_spec_by_id_or_path(eidos_dir, "DLT-2026-110")
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110-BATCHED-GIT") == d1_path
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-110-SECOND-PARALLEL") == d2_path

    # Pillar 3: Unified test_binding_cache populated by sync_index and reused by _load_or_update_test_binding_cache
    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    test_file = tests_dir / "test_batch.py"
    test_file.write_text(
        "def test_batch_behavior():\n"
        '    """Verifies INV-SYS-001 behavior."""\n'
        "    assert True\n\n"
        "def test_plain_helper():\n"
        "    assert 1 == 1\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        row = conn.execute(
            "SELECT mtime_ns, sha256, file_tokens_json, functions_json FROM test_binding_cache WHERE file_path = 'tests/test_batch.py';"
        ).fetchone()
        assert row is not None
        assert "INV-SYS-001" in orjson.loads(row[2])
        funcs_map = orjson.loads(row[3])
        assert "test_batch_behavior" in funcs_map
        assert "test_plain_helper" not in funcs_map  # Only functions with non-empty tokens stored
    finally:
        idx.close()

    # Verify _load_or_update_test_binding_cache hits the warm cache without calling extract_test_file_cache_payload
    import eidos.vcs.invariants as inv_mod

    def _forbid_reparse(*args, **kwargs):
        raise AssertionError("Expected warm test_binding_cache hit without re-parsing test file!")

    with monkeypatch.context() as m:
        m.setattr(inv_mod, "extract_test_file_cache_payload", _forbid_reparse)
        cache_map = _load_or_update_test_binding_cache(repo, eidos_dir)
    assert "INV-SYS-001" in cache_map["tests/test_batch.py"].file_tokens
    assert "INV-SYS-001" in cache_map["tests/test_batch.py"].functions["test_batch_behavior"]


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


def test_invariants_catalog_recommendations_and_uncached_branches(tmp_path: Path, monkeypatch) -> None:
    """Cover get_living_specs_catalog, recommend_invariants_for_unbound_tests input forms,
    and uncached / file-level / unanchored _verify_single_invariant branches."""  # eidos:fixture
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file
    from eidos.vcs.invariants import (
        _CachedTestFile,
        _load_or_update_test_binding_cache,
        _verify_single_invariant,
        get_living_specs_catalog,
        recommend_invariants_for_unbound_tests,
    )

    # 1. Nonexistent repo_root and eidos_dir guards
    assert _load_or_update_test_binding_cache(tmp_path / "does_not_exist") == {}
    empty_cat = get_living_specs_catalog(tmp_path / "no_eidos", repo_root=tmp_path)
    assert empty_cat == {"capabilities": [], "components": [], "contracts": [], "policies": []}

    # 2. Scaffold repo with capability, container, component, contract, policy, and test file
    repo = tmp_path / "inv_cov_repo"
    init_repository(repo, title="inv-cov")
    eidos_dir = repo / "eidos"

    create_spec(eidos_dir, "domain", "DOM-COV", title="Coverage Domain")
    cnt_path = create_spec(eidos_dir, "container", "CNT-COV", title="Coverage Container")
    cmp_path = create_spec(eidos_dir, "component", "CMP-COV", title="Coverage Component")
    ctr_path = create_spec(eidos_dir, "contract", "CTR-COV", title="Coverage Contract")
    pol_path = create_spec(eidos_dir, "policy", "POL-COV-001", title="Coverage Policy")
    cap_path = create_spec(eidos_dir, "capability", "CAP-COV-001", title="Coverage Capability")

    cmp_doc = parse_spec_file(cmp_path)
    cmp_doc.frontmatter["container"] = "CNT-COV"
    cmp_doc.frontmatter["source_path"] = "src/cov.py"
    cmp_path.write_text(dump_spec_document(cmp_doc.frontmatter, cmp_doc.body), encoding="utf-8")

    ctr_doc = parse_spec_file(ctr_path)
    ctr_doc.frontmatter["container"] = "CNT-COV"
    ctr_path.write_text(dump_spec_document(ctr_doc.frontmatter, ctr_doc.body), encoding="utf-8")

    pol_doc = parse_spec_file(pol_path)
    pol_doc.frontmatter["invariants"] = [
        {
            "id": "INV-COV-FILE-ONLY",  # eidos:fixture
            "rule": "File-level invariant binding coverage rule.",
            "test_binding": "tests/test_cov.py",
        }
    ]
    pol_path.write_text(dump_spec_document(pol_doc.frontmatter, pol_doc.body), encoding="utf-8")
    _ = cnt_path, cap_path

    tests_dir = repo / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    test_cov = tests_dir / "test_cov.py"
    test_cov.write_text(
        "# Module token INV-COV-FILE-ONLY\n"
        "class TestCovSuite:\n"
        "    def test_method_bound(self):\n"
        "        # INV-COV-METHOD\n"
        "        assert True\n\n"
        "def test_unbound_coverage_rule():\n"
        "    assert True\n",
        encoding="utf-8",
    )

    # 3. _verify_single_invariant across uncached raw-string dict, lazy file loading, class suffix, and tb=None
    raw_tests: dict[str, str] = {"tests/other.py": "# unrelated\n"}
    assert _verify_single_invariant("INV-COV-METHOD", "tests/missing.py::test_x", repo, raw_tests, {}) == []
    assert _verify_single_invariant("INV-COV-METHOD", "tests/test_cov.py::test_method_bound", repo, raw_tests, {}) == [
        "tests/test_cov.py::test_method_bound"
    ]
    assert _verify_single_invariant(
        "INV-COV-METHOD", "tests/test_cov.py::TestCovSuite::test_method_bound", repo, raw_tests, {}
    ) == ["tests/test_cov.py::TestCovSuite::test_method_bound"]
    assert _verify_single_invariant("INV-COV-METHOD", "tests/test_cov.py::test_nonexistent", repo, raw_tests, {}) == []
    assert (
        _verify_single_invariant("INV-NOT-PRESENT", "tests/test_cov.py::test_method_bound", repo, raw_tests, {}) == []
    )
    assert _verify_single_invariant("INV-COV-FILE-ONLY", "tests/test_cov.py", repo, raw_tests, {}) == [
        "tests/test_cov.py"
    ]
    assert _verify_single_invariant("INV-NOT-PRESENT", "tests/test_cov.py", repo, raw_tests, {}) == []
    assert _verify_single_invariant("INV-COV-FILE-ONLY", None, repo, raw_tests, {}) == ["tests/test_cov.py"]

    # Lazy file load when uses_cached_entries=True (empty dict) + file-level miss + tb=None on _CachedTestFile
    cached_lazy: dict[str, _CachedTestFile] = {}
    assert _verify_single_invariant("INV-COV-FILE-ONLY", "tests/test_cov.py", repo, cached_lazy, {}) == [
        "tests/test_cov.py"
    ]
    assert _verify_single_invariant("INV-NOT-PRESENT", "tests/test_cov.py", repo, cached_lazy, {}) == []
    assert _verify_single_invariant("INV-COV-FILE-ONLY", None, repo, cached_lazy, {}) == ["tests/test_cov.py"]

    # 4. get_living_specs_catalog populates capabilities, components, contracts, and policies
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        catalog = get_living_specs_catalog(eidos_dir, repo_root=repo)
        assert any(c["id"] == "CAP-COV-001" for c in catalog["capabilities"])
        assert {c["id"] for c in catalog["components"]} >= {"CNT-COV", "CMP-COV"}
        assert any(c["id"] == "CTR-COV" for c in catalog["contracts"])
        assert any(p["id"] == "POL-COV-001" for p in catalog["policies"])

        # 5. recommend_invariants_for_unbound_tests with warm cache, empty cache, and explicit list forms
        from eidos.vcs.invariants import _load_or_update_test_binding_cache

        _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
        recs_from_warm_cache = recommend_invariants_for_unbound_tests(
            idx, eidos_dir=eidos_dir, top_k=2, use_semantic=False
        )
        assert "tests/test_cov.py::test_unbound_coverage_rule" in recs_from_warm_cache

        conn = idx._get_connection()
        conn.execute("DELETE FROM test_binding_cache;")
        conn.commit()
        recs_from_empty_cache = recommend_invariants_for_unbound_tests(
            repo, eidos_dir=Path("eidos"), top_k=2, use_semantic=False
        )
        assert "tests/test_cov.py::test_unbound_coverage_rule" in recs_from_empty_cache

        recs_explicit = recommend_invariants_for_unbound_tests(
            idx,
            unbound_tests=[
                "tests/test_cov.py::test_unbound_coverage_rule",
                "test_unbound_coverage_rule",
                {
                    "test_ref": "tests/test_cov.py::test_custom_dict_target",
                    "docstring": "invariant binding coverage rule",
                },
                {
                    "file_path": "tests/test_cov.py",
                    "docstring": "invariant binding coverage rule",
                },
                "test_verify_check",  # noise-only tokens -> empty query_text -> []
            ],
            top_k=2,
            use_semantic=False,
        )
        assert recs_explicit["tests/test_cov.py::test_unbound_coverage_rule"]
        assert recs_explicit["test_unbound_coverage_rule"]
        assert recs_explicit["tests/test_cov.py::test_custom_dict_target"]
        assert recs_explicit["tests/test_cov.py::"]
        assert recs_explicit["test_verify_check"] == []
    finally:
        idx.close()
        _ = monkeypatch


def test_shallow_clone_worktree_and_commit_range_tree_isolation(tmp_path):
    """Verify INV-DRIFT-SHALLOW-AND-COMMIT-TREE-FIDELITY: shallow clone/worktree fail-closed detection and --head commit-tree isolation."""
    import subprocess as sp

    from eidos.core.lifecycle.initializer import init_repository
    from eidos.vcs.diff import (
        GitResolutionError,
        _git_commit_count,
        _is_shallow_repository,
        _resolve_base_and_merge_base,
        _resolve_base_ref,
        batch_read_git_blobs,
        get_git_diff_files,
    )

    git_env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@eidos.dev",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@eidos.dev",
    }

    # 1. Build multi-commit upstream repository
    upstream = tmp_path / "upstream"
    init_repository(upstream, title="iso-test")
    sp.run(["git", "init", "-b", "main"], cwd=upstream, env=git_env, check=True, capture_output=True)
    (upstream / "src").mkdir(exist_ok=True)
    (upstream / "tests").mkdir(exist_ok=True)
    (upstream / "eidos" / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Service handles ping\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n\nProvides `ping`.\n",
        encoding="utf-8",
    )
    (upstream / "src" / "service.py").write_text("def ping() -> str:\n    return 'pong'\n", encoding="utf-8")
    (upstream / "tests" / "test_svc.py").write_text(
        "def test_svc_ping():\n"
        "    # INV-SVC-001\n"  # eidos:fixture
        "    assert True\n",
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=upstream, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "commit 1"], cwd=upstream, env=git_env, check=True, capture_output=True)

    # Commit 2: cleanly co-evolve code + container spec
    (upstream / "src" / "service.py").write_text(
        "def ping() -> str:\n    return 'pong'\n\ndef health() -> bool:\n    return True\n",
        encoding="utf-8",
    )
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Service handles ping and health\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n\nProvides `ping` and `health` endpoints.\n",
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=upstream, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "commit 2 clean"], cwd=upstream, env=git_env, check=True, capture_output=True)
    assert _is_shallow_repository(upstream) is False
    assert _git_commit_count(upstream, "HEAD") == 2

    # 2. Real shallow clone (`git clone --depth 1`) where origin/main == HEAD MUST fail closed
    shallow_dir = tmp_path / "shallow_clone"
    sp.run(
        ["git", "clone", "--depth", "1", f"file://{upstream}", str(shallow_dir)],
        env=git_env,
        check=True,
        capture_output=True,
    )
    assert _is_shallow_repository(shallow_dir) is True
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        _resolve_base_ref(shallow_dir, None)
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        _resolve_base_and_merge_base(shallow_dir, None, "origin/main")
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        detect_drift(repo_root=shallow_dir, eidos_dir=shallow_dir / "eidos", uncommitted=False)

    # 3. Linked Git worktree from shallow clone (where `.git` is a pointer file, not a directory) MUST also fail closed
    worktree_dir = tmp_path / "shallow_worktree"
    sp.run(
        ["git", "worktree", "add", "-b", "ci-wt", str(worktree_dir), "HEAD"],
        cwd=shallow_dir,
        env=git_env,
        check=True,
        capture_output=True,
    )
    assert (worktree_dir / ".git").is_file()
    assert _is_shallow_repository(worktree_dir) is True
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        detect_drift(repo_root=worktree_dir, eidos_dir=worktree_dir / "eidos", uncommitted=False)

    # Also verify synthetic `gitdir:` + `commondir/shallow` fallback when `git rev-parse` exits non-zero
    synth_wt = tmp_path / "synth_wt"
    synth_common = tmp_path / "synth_common"
    synth_gitdir = synth_common / "worktrees" / "wt1"
    synth_wt.mkdir()
    synth_gitdir.mkdir(parents=True)
    (synth_common / "shallow").write_text("deadbeef\n", encoding="utf-8")
    (synth_gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    (synth_wt / ".git").write_text(f"gitdir: {synth_gitdir}\n", encoding="utf-8")
    assert _is_shallow_repository(synth_wt) is True

    synth_wt2 = tmp_path / "synth_wt2"
    (synth_wt2 / "rel_gitdir").mkdir(parents=True)
    (synth_wt2 / "rel_gitdir" / "shallow").write_text("deadbeef\n", encoding="utf-8")
    (synth_wt2 / ".git").write_text("gitdir: rel_gitdir\n", encoding="utf-8")
    assert _is_shallow_repository(synth_wt2) is True

    # Exercise shallow fallback scan in `_resolve_base_and_merge_base` when `origin/main` has no merge-base with `main`
    sp.run(
        ["git", "checkout", "--orphan", "shallow-orphan"], cwd=shallow_dir, env=git_env, check=True, capture_output=True
    )
    (shallow_dir / "ORPHAN.txt").write_text("x\n", encoding="utf-8")
    sp.run(["git", "add", "ORPHAN.txt"], cwd=shallow_dir, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "shallow orphan"], cwd=shallow_dir, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=shallow_dir,
        env=git_env,
        check=True,
        capture_output=True,
    )
    sp.run(["git", "checkout", "main"], cwd=shallow_dir, env=git_env, check=True, capture_output=True)
    with pytest.raises(GitResolutionError, match="fetch-depth: 0"):
        _resolve_base_and_merge_base(shallow_dir, None, "HEAD")

    # 4. Genuine single-root-commit non-shallow repository + orphan branch fallback scan in _resolve_base_and_merge_base
    single_repo = tmp_path / "single_commit_repo"
    single_repo.mkdir()
    sp.run(["git", "init", "-b", "main"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    (single_repo / "README.md").write_text("# Root\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "initial"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    assert _is_shallow_repository(single_repo) is False
    assert _git_commit_count(single_repo, "HEAD") == 1
    res_base, res_mb, fell_back = _resolve_base_and_merge_base(single_repo, None, "HEAD")
    assert res_base == "origin/main"
    assert res_mb is not None
    assert fell_back is False

    # Create an unrelated orphan branch for `origin/main` so `_resolve_base_and_merge_base` exercises fallback scan to `main`
    sp.run(
        ["git", "checkout", "--orphan", "unrelated-origin"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    (single_repo / "README.md").write_text("# Unrelated\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "orphan"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    sp.run(["git", "checkout", "-b", "feature", "main"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    (single_repo / "README.md").write_text("# Feature\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "feat"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb_base, fb_mb, fb_fell = _resolve_base_and_merge_base(single_repo, None, "HEAD")
    assert fb_base == "main"
    assert fb_mb is not None
    assert fb_fell is False

    # Exercise explicit `head_ref != "HEAD"` branches in `_resolve_base_and_merge_base` + batch blob edge cases
    from eidos.vcs.diff import _get_files_versions_batch

    assert batch_read_git_blobs(single_repo, []) == {}
    assert _get_files_versions_batch(single_repo, []) == {}
    ub_base, ub_mb, ub_fell = _resolve_base_and_merge_base(single_repo, None, "unrelated-origin")
    assert ub_base == "origin/main"
    assert ub_mb is not None
    assert ub_fell is False

    sp.run(["git", "branch", "-f", "main", "HEAD"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb2_base, fb2_mb, fb2_fell = _resolve_base_and_merge_base(single_repo, None, "main")
    assert fb2_base == "main~1" and fb2_mb is not None and fb2_fell is False

    sp.run(["git", "checkout", "unrelated-origin"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    (single_repo / "README.md").write_text("# Unrelated 2\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "orphan 2"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=single_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    sp.run(["git", "checkout", "feature"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb3_base, fb3_mb, fb3_fell = _resolve_base_and_merge_base(single_repo, None, "unrelated-origin")
    assert fb3_base == "unrelated-origin~1" and fb3_mb is not None and fb3_fell is False
    sp.run(
        ["git", "checkout", "--orphan", "lone-orphan"], cwd=single_repo, env=git_env, check=True, capture_output=True
    )
    (single_repo / "README.md").write_text("# Lone\n", encoding="utf-8")
    sp.run(["git", "add", "README.md"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "lone orphan"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "checkout", "feature"], cwd=single_repo, env=git_env, check=True, capture_output=True)
    fb4_base, fb4_mb, fb4_fell = _resolve_base_and_merge_base(single_repo, None, "lone-orphan")
    assert fb4_base is None and fb4_mb is None and fb4_fell is True

    # 5. `--base HEAD~1 --head HEAD` (`uncommitted=False`) commit-tree snapshot isolation:
    #    (a) Dirty broken uncommitted working tree MUST NOT contaminate clean `HEAD` evaluation!
    (upstream / "tests" / "test_svc.py").write_text(
        "def test_svc_ping():\n"
        "    # INV-DIRTY-WORKTREE-ORPHAN\n"  # eidos:fixture
        "    assert True\n",
        encoding="utf-8",
    )
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "relationships:\n"
        "  - target: CNT-DOES-NOT-EXIST\n"
        "    type: uses\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Broken in dirty worktree\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n",
        encoding="utf-8",
    )
    res_dirty_wt = detect_drift(repo_root=upstream, eidos_dir=upstream / "eidos", uncommitted=True)
    assert res_dirty_wt.is_clean is False

    res_head_isolated = detect_drift(
        repo_root=upstream,
        eidos_dir=upstream / "eidos",
        base_ref="HEAD~1",
        head_ref="HEAD",
        uncommitted=False,
    )
    assert res_head_isolated.drift_detected is False
    assert res_head_isolated.is_clean is True
    assert res_head_isolated.uncovered_invariants == []
    assert res_head_isolated.orphan_invariants == []

    #    (b) Breakage committed in `HEAD` MUST still be caught even when locally fixed in the dirty working tree!
    sp.run(["git", "add", "."], cwd=upstream, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "commit 3 broken head"], cwd=upstream, env=git_env, check=True, capture_output=True)

    # Fix working tree locally without committing
    (upstream / "tests" / "test_svc.py").write_text(
        "def test_svc_ping():\n"
        "    # INV-SVC-001\n"  # eidos:fixture
        "    assert True\n",
        encoding="utf-8",
    )
    (upstream / "eidos" / "architecture" / "containers" / "svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-SVC\n"
        "title: Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "invariants:\n"
        "  - id: INV-SVC-001\n"  # eidos:fixture
        "    rule: Service handles ping and health\n"
        "    test_binding: tests/test_svc.py::test_svc_ping\n"
        "---\n"
        "# Service\n\nProvides `ping` and `health` endpoints.\n",
        encoding="utf-8",
    )
    res_broken_head = detect_drift(
        repo_root=upstream,
        eidos_dir=upstream / "eidos",
        base_ref="HEAD~1",
        head_ref="HEAD",
        uncommitted=False,
    )
    assert res_broken_head.is_clean is False
    assert {i.invariant_id for i in res_broken_head.uncovered_invariants} == {"INV-SVC-001"}  # eidos:fixture
    assert {o[0] for o in res_broken_head.orphan_invariants} == {"INV-DIRTY-WORKTREE-ORPHAN"}  # eidos:fixture
    assert not res_broken_head.validation_report.is_clean
    assert all("eidos_head_" not in rem for rem in res_broken_head.remediation_suggestions)
    assert all("eidos_head_" not in i.spec_path for i in res_broken_head.invariants)
    assert all("eidos_head_" not in loc for _, loc in res_broken_head.orphan_invariants)

    # 6. Subproject path scoping (`repo_root != git_root`) in monorepo Git repository
    mono = tmp_path / "monorepo"
    sub = mono / "services" / "billing"
    init_repository(sub, title="billing-sub")
    (sub / "src").mkdir(parents=True, exist_ok=True)
    (mono / "services" / "other").mkdir(parents=True, exist_ok=True)
    sp.run(["git", "init", "-b", "main"], cwd=mono, env=git_env, check=True, capture_output=True)
    (sub / "src" / "charge.py").write_text("def charge() -> int:\n    return 1\n", encoding="utf-8")
    (mono / "services" / "other" / "ignore.py").write_text("X = 1\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=mono, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "mono c1"], cwd=mono, env=git_env, check=True, capture_output=True)
    (sub / "src" / "charge.py").write_text("def charge() -> int:\n    return 2\n", encoding="utf-8")
    (mono / "services" / "other" / "ignore.py").write_text("X = 2\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=mono, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "mono c2"], cwd=mono, env=git_env, check=True, capture_output=True)
    sub_diff = get_git_diff_files(sub, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert sub_diff == ["src/charge.py"]
    blobs = batch_read_git_blobs(sub, [("HEAD", "src/charge.py"), ("HEAD", "src/missing.py")])
    assert "return 2" in (blobs[("HEAD", "src/charge.py")] or "")
    assert blobs[("HEAD", "src/missing.py")] is None
    sub_drift = detect_drift(
        repo_root=sub, eidos_dir=sub / "eidos", base_ref="HEAD~1", head_ref="HEAD", uncommitted=False
    )
    assert sub_drift.classification.code_files == ["src/charge.py"]


def test_uic_invariants_planned_delta_verify_and_skipped_test_rejection(tmp_path):
    """Verify INV-DRIFT-UIC-AND-SKIPPED-TEST-GUARD: design UIC-* invariants, applied SpecDelta verification, exact INV-* boundaries, and skipped-test rejection."""
    import subprocess as sp
    from types import SimpleNamespace

    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.vcs.invariants import (
        _verify_single_invariant,
        detect_orphan_invariants,
        extract_invariants_and_verify,
    )
    from eidos.vcs.structural import _SpecDiffInspector, _structural_addition_for, _SymbolMapCache

    git_env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@eidos.dev",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@eidos.dev",
    }

    # 1. UIC-* (`design/ui-component`) invariant scanning, exact INV-* boundaries, and TS/JS skipped/suite rejection
    repo = tmp_path / "uic_repo"
    init_repository(repo, title="uic-test")
    ds_spec = create_spec(repo / "eidos", "design-system", "DS-CORE", title="Core Design System")
    ds_spec.write_text(
        ds_spec.read_text(encoding="utf-8").replace("status: draft", "status: active", 1),
        encoding="utf-8",
    )
    uic_dir = ds_spec.parent / "components"
    cnt_dir = repo / "eidos" / "architecture" / "containers"
    dlt_dir = repo / "eidos" / "deltas"
    src_dir = repo / "src" / "core"
    tests_dir = repo / "tests"
    for d in (uic_dir, cnt_dir, dlt_dir, src_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    sp.run(["git", "init", "-b", "main"], cwd=repo, env=git_env, check=True, capture_output=True)

    (uic_dir / "nav-bar.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-NAV-BAR\n"
        "title: Navigation Bar\n"
        "design_system: DS-CORE\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "    rule: Nav bar traps keyboard focus when drawer opens\n"
        "    test_binding: tests/nav.test.ts::traps keyboard focus\n"
        "  - id: INV-UIC-NAV-UNCOVERED\n"  # eidos:fixture
        "    rule: Nav bar announces active route\n"
        "    test_binding: tests/nav.test.ts::announces route\n"
        "  - id: INV-AUTH-001\n"  # eidos:fixture
        "    rule: Session badge enforces auth rule\n"
        "    test_binding: tests/nav.test.ts::checks compliant prose suffix\n"
        "  - id: INV-AUTH-1\n"  # eidos:fixture
        "    rule: Must not match INV-AUTH-1-EXTENDED\n"  # eidos:fixture
        "    test_binding: tests/nav.test.ts::checks extended uppercase id\n"
        "  - id: INV-SKIP-GUARD\n"  # eidos:fixture
        "    rule: Must reject skipped/todo/fixme/describe bindings\n"
        "    test_binding: tests/skip.test.ts::skipped test case\n"
        "---\n"
        "# Navigation Bar\n",
        encoding="utf-8",
    )
    (uic_dir / "planned-modal.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-PLANNED-MODAL\n"
        "title: Planned Modal\n"
        "design_system: DS-CORE\n"
        "status: planned\n"
        "invariants:\n"
        "  - id: INV-UIC-PLANNED-TBD\n"  # eidos:fixture
        "    rule: Pending modal rule\n"
        "    test_binding: TBD\n"
        "---\n"
        "# Planned Modal\n",
        encoding="utf-8",
    )
    (uic_dir / "deprecated-widget.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-OLD-WIDGET\n"
        "title: Old Widget\n"
        "design_system: DS-CORE\n"
        "status: deprecated\n"
        "invariants:\n"
        "  - id: INV-UIC-DEPRECATED-IGNORED\n"  # eidos:fixture
        "    rule: Retired widget rule\n"
        "    test_binding: tests/missing.test.ts::gone\n"
        "---\n"
        "# Old Widget\n",
        encoding="utf-8",
    )
    (tests_dir / "nav.test.ts").write_text(
        'test("traps keyboard focus", () => {\n'
        "  // INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n\n"
        'test("checks compliant prose suffix", () => {\n'
        "  // Enforces INV-AUTH-001-compliant session rendering\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n\n"
        'test("checks extended uppercase id", () => {\n'
        "  // References INV-AUTH-1-EXTENDED only\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n",
        encoding="utf-8",
    )
    skip_ts_content = (
        "// INV-SKIP-GUARD\n"  # eidos:fixture
        'describe("suite wrapper only", () => {\n'
        "  // Preceding comment on skipped test\n"
        '  test.skip("skipped \\"escaped\\" test case", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  test.skip("skipped test case", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  it.skip("it skipped", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  test.todo("todo case");\n'
        '  test.fixme("fixme case", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  xit("xit disabled", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  xtest("xtest disabled", () => {\n'
        "    // INV-SKIP-GUARD\n"  # eidos:fixture
        "  });\n"
        '  test("unrelated active test", () => {\n'
        "    expect(1).toBe(1);\n"
        "  });\n"
        "});\n"
    )
    (tests_dir / "skip.test.ts").write_text(skip_ts_content, encoding="utf-8")

    traces = extract_invariants_and_verify(repo / "eidos", repo)
    by_id = {t.invariant_id: t for t in traces}
    assert "INV-UIC-DEPRECATED-IGNORED" not in by_id  # eidos:fixture
    assert by_id["INV-UIC-PLANNED-TBD"].has_test_coverage is True  # eidos:fixture
    assert by_id["INV-UIC-NAV-FOCUS"].has_test_coverage is True  # eidos:fixture
    assert by_id["INV-UIC-NAV-UNCOVERED"].has_test_coverage is False  # eidos:fixture
    assert by_id["INV-AUTH-001"].has_test_coverage is True  # eidos:fixture
    assert by_id["INV-AUTH-1"].has_test_coverage is False  # eidos:fixture
    assert by_id["INV-SKIP-GUARD"].has_test_coverage is False  # eidos:fixture

    # Also verify uncached raw-string fallback rejects disabled TS/JS modifiers and uppercase ID extensions
    raw_map = {
        "tests/skip.test.ts": skip_ts_content,
        "tests/nav.test.ts": (tests_dir / "nav.test.ts").read_text(encoding="utf-8"),
    }
    assert (
        _verify_single_invariant(
            "INV-SKIP-GUARD",  # eidos:fixture
            "tests/skip.test.ts::skipped test case",
            repo,
            raw_map,
            {},
        )
        == []
    )
    assert _verify_single_invariant("INV-SKIP-GUARD", "tests/skip.test.ts", repo, raw_map, {}) == []  # eidos:fixture
    assert _verify_single_invariant("INV-SKIP-GUARD", None, repo, raw_map, {}) == []  # eidos:fixture
    assert _verify_single_invariant(
        "INV-AUTH-001",  # eidos:fixture
        "tests/nav.test.ts::checks compliant prose suffix",
        repo,
        raw_map,
        {},
    ) == ["tests/nav.test.ts::checks compliant prose suffix"]
    assert (
        _verify_single_invariant(
            "INV-AUTH-1",  # eidos:fixture
            "tests/nav.test.ts::checks extended uppercase id",
            repo,
            raw_map,
            {},
        )
        == []
    )

    # Verify INV-UIC-NAV-FOCUS is NOT flagged as orphan, while undeclared INV-AUTH-1-EXTENDED IS flagged as orphan  # eidos:fixture
    orphans = detect_orphan_invariants(repo, {t.invariant_id for t in traces}, eidos_dir=repo / "eidos")
    orphan_ids = {oid for oid, _ in orphans}
    assert "INV-UIC-NAV-FOCUS" not in orphan_ids  # eidos:fixture
    assert "INV-AUTH-001" not in orphan_ids  # eidos:fixture
    assert "INV-AUTH-1-EXTENDED" in orphan_ids  # eidos:fixture

    # 2. Planned-mode `status: applied` SpecDelta verification & `_spec_coverage_verdict` enforcement
    (uic_dir / "nav-bar.md").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-NAV-BAR\n"
        "title: Navigation Bar\n"
        "design_system: DS-CORE\n"
        "status: active\n"
        "invariants:\n"
        "  - id: INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "    rule: Nav bar traps keyboard focus when drawer opens\n"
        "    test_binding: tests/nav.test.ts::traps keyboard focus\n"
        "---\n"
        "# Navigation Bar\n",
        encoding="utf-8",
    )
    (uic_dir / "planned-modal.md").unlink()
    (uic_dir / "deprecated-widget.md").unlink()
    (tests_dir / "nav.test.ts").write_text(
        'test("traps keyboard focus", () => {\n'
        "  // INV-UIC-NAV-FOCUS\n"  # eidos:fixture
        "  expect(true).toBe(true);\n"
        "});\n",
        encoding="utf-8",
    )
    (tests_dir / "skip.test.ts").unlink()
    (cnt_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "---\n"
        "# Core Service\n\nProvides `boot`.\n",
        encoding="utf-8",
    )
    (src_dir / "mod.py").write_text("def boot() -> bool:\n    return True\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "baseline uic + core"], cwd=repo, env=git_env, check=True, capture_output=True)

    delta_header = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-900-PLAN\n"
        "title: Planned Export Feature\n"
        "status: {status}\n"
        "intent:\n"
        "  kind: feature\n"
        "  severity: medium\n"
        "  motivation: Add export_bundle capability\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: {target}\n"
        "    details: Update Core Service\n"
        "    expect:\n"
        "      body:\n"
        "        contains:\n"
        "          - {needle}\n"
        "---\n"
        "# SpecDelta: Planned Export Feature\n"
    )

    # (a) `status: proposed` SpecDelta-only authoring (no code_files) passes cleanly in Planned Mode
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="proposed", target="architecture/containers/core.md", needle="export_bundle"),
        encoding="utf-8",
    )
    res_proposed_only = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_proposed_only.workflow_mode == "planned"
    assert res_proposed_only.drift_detected is False
    assert res_proposed_only.is_clean is True

    # (b) `status: applied` SpecDelta with unfulfilled mutation (`export_bundle` missing from CNT-CORE) MUST fail!
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="applied", target="CNT-CORE", needle="export_bundle"),
        encoding="utf-8",
    )
    res_applied_unfulfilled = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_applied_unfulfilled.workflow_mode == "planned"
    assert res_applied_unfulfilled.drift_detected is True
    assert res_applied_unfulfilled.is_clean is False
    assert any("Unfulfilled SpecDelta mutation" in msg for msg in res_applied_unfulfilled.validation_errors)

    # (c) `status: applied` SpecDelta with fulfilled mutation ("Core Service") alongside a new public
    #     function `export_bundle` in `src/core/mod.py` NOT anchored in `core.md` MUST NOT bypass `_spec_coverage_verdict`!
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="applied", target="CNT-CORE", needle="Core Service"),
        encoding="utf-8",
    )
    (src_dir / "mod.py").write_text(
        "def boot() -> bool:\n    return True\n\ndef export_bundle() -> bytes:\n    return b'ok'\n",
        encoding="utf-8",
    )
    (cnt_dir / "core.md").write_text(
        (cnt_dir / "core.md").read_text(encoding="utf-8") + "\n<!-- comment-only edit -->\n",
        encoding="utf-8",
    )
    res_applied_trivial = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_applied_trivial.drift_detected is True
    assert res_applied_trivial.is_clean is False
    assert any(r["file"] == "src/core/mod.py" for r in res_applied_trivial.trivially_covered_files)

    # (d) Fulfill both the SpecDelta mutation AND substantive `export_bundle` anchor in `core.md` -> CLEAN!
    (cnt_dir / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "---\n"
        "# Core Service\n\nProvides `boot` and `export_bundle`.\n",
        encoding="utf-8",
    )
    res_applied_clean = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True)
    assert res_applied_clean.workflow_mode == "planned"
    assert res_applied_clean.drift_detected is False
    assert res_applied_clean.is_clean is True

    # (e) Commit-range Planned Mode with path-based target (`architecture/containers/core.md`) resolves cleanly
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="proposed", target="architecture/containers/core.md", needle="export_bundle"),
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "planned commit range"], cwd=repo, env=git_env, check=True, capture_output=True)
    res_commit_planned = detect_drift(
        repo_root=repo, eidos_dir=repo / "eidos", base_ref="HEAD~1", head_ref="HEAD", uncommitted=False
    )
    assert res_commit_planned.workflow_mode == "planned"
    assert res_commit_planned.drift_detected is False
    assert res_commit_planned.is_clean is True

    # (f) `--strict` body-only edit covered by pre-apply SpecDelta vs uncovered trivial edit without delta,
    #     plus pre-existing `status: applied` delta prose edit & non-governed onboarding file no-op
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="proposed", target="CNT-CORE", needle="export_bundle") + "\nStrict note.\n",
        encoding="utf-8",
    )
    (src_dir / "mod.py").write_text(
        "def boot() -> bool:\n    return bool(1)\n\ndef export_bundle() -> bytes:\n    return b'ok'\n",
        encoding="utf-8",
    )
    res_strict_covered = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True, strict=True)
    assert res_strict_covered.drift_detected is False

    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        delta_header.format(status="applied", target="CNT-CORE", needle="export_bundle"),
        encoding="utf-8",
    )
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "apply delta"], cwd=repo, env=git_env, check=True, capture_output=True)

    # Editing prose on an already-applied delta + non-governed AGENTS.md/CLAUDE.md/SKILL.md + strict body-only trivial spec edit
    (dlt_dir / "dlt-2026-900-plan.md").write_text(
        (dlt_dir / "dlt-2026-900-plan.md").read_text(encoding="utf-8") + "\nArchived note.\n",
        encoding="utf-8",
    )
    (repo / "AGENTS.md").write_text("# Unmanaged notes\n", encoding="utf-8")
    (repo / "CLAUDE.md").write_text("# Unmanaged claude\n", encoding="utf-8")
    (repo / ".agents" / "skills" / "custom").mkdir(parents=True, exist_ok=True)
    # Remove .agents/skills right after checking non-governedrepo via _has_eidos_onboarding
    from eidos.vcs.drift import _has_eidos_onboarding, _materialize_head_snapshot

    empty_probe = tmp_path / "empty_probe"
    empty_probe.mkdir()
    assert _has_eidos_onboarding(empty_probe) is False
    (empty_probe / "skills-lock.json").write_text(
        '{"version": 1, "skills": {"eidos": {"source": "mchawa/eidos"}}}\n', encoding="utf-8"
    )
    assert _has_eidos_onboarding(empty_probe) is True
    assert _materialize_head_snapshot(repo, tmp_path, repo / "eidos", "eidos", "HEAD") is None
    assert _materialize_head_snapshot(repo, repo, repo / "eidos", "eidos", "INVALID_REF_DOES_NOT_EXIST") is None

    import shutil

    shutil.rmtree(repo / ".agents")
    (src_dir / "mod.py").write_text(
        "def boot() -> bool:\n    return bool(2)\n\ndef export_bundle() -> bytes:\n    return b'ok'\n",
        encoding="utf-8",
    )
    (cnt_dir / "core.md").write_text(
        (cnt_dir / "core.md").read_text(encoding="utf-8") + "\n<!-- strict trivial comment -->\n",
        encoding="utf-8",
    )
    res_strict_trivial = detect_drift(repo_root=repo, eidos_dir=repo / "eidos", uncommitted=True, strict=True)
    assert res_strict_trivial.drift_detected is True
    assert any(r["file"] == "src/core/mod.py" for r in res_strict_trivial.trivially_covered_files)
    assert "AGENTS.md" not in res_strict_trivial.validation_report.schema_errors
    assert "CLAUDE.md" not in res_strict_trivial.validation_report.schema_errors

    # 3. Overload-disambiguated keys in `_structural_addition_for` & `_SpecChangeInspector` edge branches
    smap = _SymbolMapCache(
        {
            "src/core/mod.ts": (
                "export function fmt(x: number): string { return ''; }",
                "export function fmt(x: string): string { return x; }",
            )
        }
    )
    smap._maps[("src/core/mod.ts", 0)] = {
        ("function", "fmt#1"): "1",
        ("function", "fmt#2"): "2",
    }
    smap._maps[("src/core/mod.ts", 1)] = {
        ("function", "fmt#1"): "1",
        ("function", "parse(raw:string)"): "3",
        ("function", "parse(raw:bytes)"): "4",
    }
    fake_diff = SimpleNamespace(
        added=[("function", "parse(raw:string)"), ("function", "parse(raw:bytes)")],
        boundary_added=[("function", "parse(raw:string)"), ("function", "parse(raw:bytes)")],
        removed=[("function", "fmt#2")],
    )
    add_info = _structural_addition_for("src/core/mod.ts", smap, symbol_diff=fake_diff)
    assert add_info is not None
    assert add_info.symbol_names == ["parse"]
    assert add_info.boundary_symbol_names == ["parse"]
    assert add_info.removed_symbol_names == []

    spec_vers = {
        "bad.json": ("{bad", "{bad2"),
        "bad.yaml": (":\n  - [unclosed", ":\n  - [changed"),
    }
    insp = _SpecDiffInspector(repo, None, "HEAD", True, versions_fn=lambda s: spec_vers.get(s, (None, None)))
    assert insp.is_substantive("bad.json") is True
    assert insp.is_substantive("bad.yaml") is True
    assert insp.head_content("architecture/containers/core.md") is not None
    assert insp.has_stale_removed_symbols("architecture/containers/core.md", ["export_bundle"]) is True

    # 4. Commit-range detect_drift rejects newly-applied SpecDelta with unfulfilled 'modify' lacking expect:
    #    and evicts temporary eidos_head_* snapshot instances from gi._INDEX_INSTANCES
    import subprocess

    import eidos.core.index.graph.graph_index as gi

    cr_repo = tmp_path / "commit_range_delta_repo"
    cr_repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=cr_repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@eidos.dev"], cwd=cr_repo, check=True)
    subprocess.run(["git", "config", "user.name", "Eidos Test"], cwd=cr_repo, check=True)
    (cr_repo / "src").mkdir()
    (cr_repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    cr_eidos = cr_repo / "eidos"
    (cr_eidos / "architecture" / "containers").mkdir(parents=True)
    (cr_eidos / "deltas").mkdir(parents=True)
    (cr_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CR-001\ntitle: CR Sys\nstatus: active\narchetypes:\n  - cli\n---\n# CR Sys\n",
        encoding="utf-8",
    )
    (cr_eidos / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-CR-APP\ntitle: CR App\nstatus: active\ncontainer_type: library\nruntime: Python 3.12\nsource_path: src\n---\n# CR App\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=cr_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=cr_repo, check=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=cr_repo, text=True).strip()

    # Commit an applied SpecDelta claiming 'modify CNT-CR-APP' without actually modifying app.md
    (cr_eidos / "deltas" / "dlt-2026-999-unmodified.md").write_text(
        f"---\ntype: delta/mutation\nid: DLT-2026-999\ntitle: Unfulfilled Modify\nstatus: applied\nvcs:\n  branch: main\n  base_commit: {base_sha}\nintent:\n  kind: enabler\n  motivation: Test commit-range baseline check\nmutations:\n  - operation: modify\n    target: CNT-CR-APP\n    details: Should fail when CNT-CR-APP was never touched\n---\n# SpecDelta\n\n## Problem Statement\nTest.\n\n## Proposed Specification Changes\nTest.\n\n## Implementation Plan\n1. Test.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=cr_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "apply unfulfilled delta"], cwd=cr_repo, check=True)

    res_cr = detect_drift(repo_root=cr_repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert res_cr.is_clean is False
    assert res_cr.drift_detected is True
    dlt_errs = res_cr.validation_report.schema_errors.get("eidos/deltas/dlt-2026-999-unmodified.md", [])
    assert any("digest matches pre-delta baseline" in msg for msg in dlt_errs)
    assert not any("eidos_head_" in str(k) for k in gi._INDEX_INSTANCES)


def test_executable_import_boundaries_and_ratchet_baseline(tmp_path: Path) -> None:
    """Verify INV-DRIFT-IMPORT-BOUNDARY-RATCHET: fail-closed tier_rules, allow/deny, enforce_declared_containers, ratchet_baseline across ast_import/ast_http, commit-tree isolation, and advisory shrink candidates."""
    import subprocess

    import orjson
    from typer.testing import CliRunner

    import eidos.core.index.graph.graph_index as gi
    from eidos.cli.main import app
    from eidos.vcs.report import generate_remediation_prompt

    repo = tmp_path / "ratchet_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@eidos.dev"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Eidos Test"], cwd=repo, check=True)

    eidos_dir = repo / "eidos"
    for sub in ("architecture/containers", "architecture/components", "architecture/contracts", "personas"):
        (eidos_dir / sub).mkdir(parents=True)
    for csub in ("src/core", "src/ui", "src/ext"):
        (repo / csub).mkdir(parents=True)

    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-RT-001\ntitle: Ratchet System\nstatus: active\narchetypes:\n  - service\n---\n# Ratchet System\n",
        encoding="utf-8",
    )
    (eidos_dir / "personas" / "eng.md").write_text(
        "---\ntype: product/persona\nid: PER-ENG\ntitle: Engineer\nstatus: active\nrole_type: human_engineer\n---\n# Engineer\n",
        encoding="utf-8",
    )
    # Declare a CTR-* between CNT-CORE and CNT-UI so edges has provenance='declared_spec' on CNT-CORE -> CNT-UI,
    # proving that tier_rules + ratchet_baseline STILL count raw ast_import and ast_http couplings in code_couplings!
    (eidos_dir / "architecture" / "contracts" / "ui-ctr.md").write_text(
        "---\ntype: tech/contract\nid: CTR-UI-HTTP\ntitle: UI HTTP\nstatus: active\nprotocol: rest_http\ncontainer: CNT-UI\n---\n# UI HTTP\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "core.md").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core Engine\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/core\ntier: core\n"
        "contracts:\n  provides: []\n  consumes: [CTR-UI-HTTP]\n---\n# Core Engine\n\nProvides `run_core`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "ui.md").write_text(
        "---\ntype: tech/container\nid: CNT-UI\ntitle: UI App\nstatus: active\ncontainer_type: web_app\n"
        "runtime: Python 3.12\nsource_path: src/ui\ntier: presentation\n"
        "contracts:\n  provides: [CTR-UI-HTTP]\n  consumes: []\n---\n# UI App\n\nProvides `ui_status`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "ext.md").write_text(
        "---\ntype: tech/container\nid: CNT-EXT\ntitle: Ext Adapter\nstatus: active\ncontainer_type: library\n"
        "runtime: Python 3.12\nsource_path: src/ext\ntier: extensibility\n---\n# Ext Adapter\n\nProvides `ext_call`.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ext-worker.md").write_text(
        "---\ntype: tech/component\nid: CMP-EXT-WORKER\ntitle: Ext Worker\ncontainer: CNT-EXT\nstatus: active\n"
        "source_path: src/ext/worker.py\n"
        "import_boundary:\n  allow: [CNT-CORE]\n---\n# Ext Worker\n\n## Responsibility\nExecutes `ext_call`.\n\n## Public Surface\n* `ext_call() -> int`\n",
        encoding="utf-8",
    )

    # Initial legacy state: CNT-CORE has 1 ast_import + 1 ast_http coupling to CNT-UI (total = 2, ratchet max_imports = 2)
    (repo / "src" / "ui" / "server.py").write_text(
        'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/ui/ping")\ndef ui_status() -> str:\n    return "ok"\n',
        encoding="utf-8",
    )
    (repo / "src" / "core" / "engine.py").write_text(
        'import httpx\nfrom ui.server import ui_status\ndef run_core() -> str:\n    httpx.get("http://localhost:3000/ui/ping")\n    return ui_status()\n',
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\ndef ext_call() -> int:\n    return len(run_core())\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-RT-001\ntitle: Ratchet Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-ENG]\n  external_systems: []\n"
        "import_boundaries:\n"
        "  enforce_declared_containers: true\n"
        "  tier_rules:\n"
        "    core:\n"
        "      deny: [presentation]\n"
        "  ratchet_baseline:\n"
        "    - source: CNT-CORE\n"
        "      target: CNT-UI\n"
        "      max_imports: 2\n"
        "      reason: Legacy brownfield UI coupling\n"
        "    - source: CNT-EXT\n"
        "      target: CNT-CORE\n"
        "      max_imports: 2\n"
        "      reason: Undeclared CNT-EXT -> CNT-CORE import\n"
        "---\n# Ratchet Arch\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "baseline with ratchet=2"], cwd=repo, check=True)

    # 1. Baseline passes cleanly; CNT-EXT -> CNT-CORE has observed=1 < max_imports=2 -> surfaces advisory shrink candidate!
    res_base = detect_drift(repo_root=repo, uncommitted=True)
    assert res_base.is_clean is True
    assert res_base.drift_detected is False
    assert res_base.boundary_violations == []
    assert len(res_base.ratchet_shrink_candidates) == 1
    assert res_base.ratchet_shrink_candidates[0]["source"] == "CNT-EXT"
    assert res_base.ratchet_shrink_candidates[0]["observed_imports"] == 1
    assert res_base.ratchet_shrink_candidates[0]["action"] == "lower max_imports to 1"

    # Commit a benign doc/spec update so HEAD~1..HEAD is a valid commit range
    (eidos_dir / "system.md").write_text(
        (eidos_dir / "system.md").read_text(encoding="utf-8") + "\nBaseline verified.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "doc note"], cwd=repo, check=True)

    # 2. Dirty working tree exceeds ratchet_baseline (3 > 2) AND violates CMP-EXT-WORKER.import_boundary.allow!
    (repo / "src" / "core" / "engine.py").write_text(
        "import httpx, requests\nfrom ui.server import ui_status\ndef run_core() -> str:\n"
        '    httpx.get("http://localhost:3000/ui/ping")\n'
        '    requests.get("http://localhost:3000/ui/ping")\n'
        "    return ui_status()\n",
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\nfrom ui.server import ui_status\ndef ext_call() -> int:\n    return len(run_core() + ui_status())\n",
        encoding="utf-8",
    )
    # Warm the working-tree index.db with the dirty violations BEFORE running --base HEAD~1 --head HEAD!
    res_dirty = detect_drift(repo_root=repo, uncommitted=True)
    assert res_dirty.is_clean is False
    assert res_dirty.drift_detected is True
    viol_pairs = {(v["source"], v["target"]): v for v in res_dirty.boundary_violations}
    assert ("CNT-CORE", "CNT-UI") in viol_pairs
    assert viol_pairs[("CNT-CORE", "CNT-UI")]["observed_imports"] == 3
    assert viol_pairs[("CNT-CORE", "CNT-UI")]["max_imports"] == 2
    assert ("CMP-EXT-WORKER", "CNT-UI") in viol_pairs
    assert viol_pairs[("CMP-EXT-WORKER", "CNT-UI")]["rule"] == "CMP-EXT-WORKER.import_boundary.allow"
    prompt_txt = generate_remediation_prompt(res_dirty)
    assert "Import boundary violation: `CNT-CORE -> CNT-UI`" in prompt_txt

    # CLI drift --uncommitted (--json and Rich) exits 1 and reports boundary_violations
    cli = CliRunner()
    cli_json = cli.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert cli_json.exit_code == 1
    cli_payload = orjson.loads(cli_json.stdout)
    assert len(cli_payload["boundary_violations"]) >= 2
    cli_rich = cli.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert cli_rich.exit_code == 1
    assert "Architectural Import Boundary Violations" in cli_rich.stdout

    # 3. Commit-tree isolation: --base HEAD~1 --head HEAD MUST ignore dirty working-tree couplings and pass cleanly!
    res_head_iso = detect_drift(repo_root=repo, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert res_head_iso.is_clean is True
    assert res_head_iso.boundary_violations == []
    assert not any("eidos_head_" in str(sc.get("spec_path", "")) for sc in res_head_iso.ratchet_shrink_candidates)

    # 4. Pay down all CNT-CORE -> CNT-UI debt (0 couplings) -> non-blocking 'remove_entry' shrink candidate + exit 0!
    (repo / "src" / "core" / "engine.py").write_text(
        'def run_core() -> str:\n    return "decoupled"\n',
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\ndef ext_call() -> int:\n    return len(run_core())\n",
        encoding="utf-8",
    )
    cli_clean = cli.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert cli_clean.exit_code == 0
    assert "Ratchet Tightening Opportunities" in cli_clean.stdout
    assert "remove_entry" in cli_clean.stdout

    # 5. Component allow-list containing a CMP-* ID still honors container-scoped ratchet_baseline (CMP-EXT-WORKER -> CNT-UI)
    from eidos.core.spec.validator import evaluate_import_boundaries

    (eidos_dir / "architecture" / "components" / "core-engine.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE-ENGINE\ntitle: Core Engine Mod\ncontainer: CNT-CORE\nstatus: active\n"
        "source_path: src/core/engine.py\n---\n# Core Engine Mod\n\n## Responsibility\nRuns `run_core`.\n\n## Public Surface\n* `run_core() -> str`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ui-srv.md").write_text(
        "---\ntype: tech/component\nid: CMP-UI-SRV\ntitle: UI Server Mod\ncontainer: CNT-UI\nstatus: active\n"
        "source_path: src/ui/server.py\n---\n# UI Server Mod\n\n## Responsibility\nRuns `ui_status`.\n\n## Public Surface\n* `ui_status() -> str`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ext-worker.md").write_text(
        "---\ntype: tech/component\nid: CMP-EXT-WORKER\ntitle: Ext Worker\ncontainer: CNT-EXT\nstatus: active\n"
        "source_path: src/ext/worker.py\n"
        "import_boundary:\n  allow: [CMP-CORE-ENGINE]\n---\n# Ext Worker\n\n## Responsibility\nExecutes `ext_call`.\n\n## Public Surface\n* `ext_call() -> int`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-RT-001\ntitle: Ratchet Arch\nstatus: active\n"
        "c4_context:\n  actors: [PER-ENG]\n  external_systems: []\n"
        "import_boundaries:\n"
        "  ratchet_baseline:\n"
        "    - source: CMP-EXT-WORKER\n"
        "      target: CNT-UI\n"
        "      max_imports: 1\n"
        "      reason: Legacy component-to-UI-container import\n"
        "---\n# Ratchet Arch\n",
        encoding="utf-8",
    )
    (repo / "src" / "ext" / "worker.py").write_text(
        "from core.engine import run_core\nfrom ui.server import ui_status\ndef ext_call() -> int:\n    return len(run_core() + ui_status())\n",
        encoding="utf-8",
    )
    assert evaluate_import_boundaries(eidos_dir, repo_root=repo) == ([], [])
    gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)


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


def test_agent_memory_classification_drift_and_stop_hook_isolation(tmp_path):
    """Verify INV-DRIFT-MEMORY-FILE-ISOLATION: eidos/memory/** isolates into memory_files without
    misclassifying domains/memory/, remains clean on memory-only edits, and never masks code drift."""
    import subprocess

    from eidos.vcs.diff import classify_changed_files
    from eidos.vcs.drift import detect_drift

    repo = tmp_path / "repo"
    (repo / "src" / "app").mkdir(parents=True)
    (repo / "src" / "app" / "core.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / "eidos" / "architecture" / "containers").mkdir(parents=True)
    (repo / "eidos" / "domains" / "core").mkdir(parents=True)
    (repo / "eidos" / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-MEM-DRIFT\ntitle: Mem Drift Demo\nstatus: active\narchetypes: [library]\n---\n# System\n",
        encoding="utf-8",
    )
    (repo / "eidos" / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Domain\n",
        encoding="utf-8",
    )
    (repo / "eidos" / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src/app\ndomain: DOM-CORE\n---\n# App\n\n## Public Surface\n* `run`\n",
        encoding="utf-8",
    )

    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "dev@eidos.dev"],
        ["config", "user.name", "Dev"],
        ["add", "-A"],
        ["commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    # 1. Path classification: top-level eidos/memory/** -> memory_files; eidos/domains/memory/ -> spec_files
    cls = classify_changed_files(
        [
            "eidos/memory/mem-real-sqlite-a3f9.md",
            "eidos/memory/archive/mem-old-1122.md",
            "eidos/domains/memory/domain.md",
        ],
        repo_root=repo,
        eidos_dir=repo / "eidos",
    )
    assert cls.memory_files == [
        "eidos/memory/mem-real-sqlite-a3f9.md",
        "eidos/memory/archive/mem-old-1122.md",
    ]
    assert cls.spec_files == ["eidos/domains/memory/domain.md"]
    assert cls.delta_files == []

    # 2. Memory-only edit produces clean drift
    (repo / "eidos" / "memory").mkdir(parents=True)
    (repo / "eidos" / "memory" / "mem-real-sqlite-a3f9.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-REAL-SQLITE-A3F9\n"
        "title: Never mock SQLite\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Use tmp_path SQLite DBs in integration tests.\n"
        "targets:\n"
        "  entities: [CMP-REMOVED]\n"
        "  paths: [eidos/architecture/components/removed.md]\n"
        "verified_at: '2026-11-24'\n"
        "---\n# Memory: Never mock SQLite\n\n## Guidance\nUse tmp_path.\n",
        encoding="utf-8",
    )

    drift_mem_only = detect_drift(repo, repo / "eidos", uncommitted=True)
    assert drift_mem_only.is_clean is True
    assert drift_mem_only.drift_detected is False
    assert drift_mem_only.validation_warnings == []

    # 3. Structural code addition + memory edit (no CNT-APP update) must still detect drift (no false-clean masking)
    (repo / "src" / "app" / "core.py").write_text(
        "def run():\n    return 1\n\ndef new_public_api():\n    return 2\n",
        encoding="utf-8",
    )
    drift_code_plus_mem = detect_drift(repo, repo / "eidos", uncommitted=True)
    assert drift_code_plus_mem.drift_detected is True
    assert drift_code_plus_mem.is_clean is False


def test_drift_ready_to_apply_deltas_and_fail_on_warnings(tmp_path: Path):
    """Verify INV-DRIFT-READY-TO-APPLY-DELTAS: diff-touched and spec-overlapping verified open SpecDeltas surface as ready_to_apply_deltas in eidos drift (JSON and Rich terminal) and escalate under --fail-on-warnings."""
    import subprocess

    from eidos.core.lifecycle.delta_engine import apply_delta, create_delta, set_delta_status
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    def _run_git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    repo = tmp_path / "ready_delta_drift"
    repo.mkdir()
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test")

    init_repository(repo, title="Ready Delta Test")
    eidos_dir = repo / "eidos"
    spec_a = create_spec(eidos_dir, "persona", "PER-ALPHA", title="Alpha Persona")
    spec_b = create_spec(eidos_dir, "persona", "PER-BETA", title="Beta Persona")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "init")

    # Pre-existing unrelated verified open delta (must NOT be blamed when only PER-ALPHA changes)
    unrelated_dlt = create_delta(eidos_dir, "DLT-2026-001", title="Unrelated Beta Update", kind="enabler")
    unrelated_dlt.write_text(
        unrelated_dlt.read_text(encoding="utf-8").replace(
            "mutations: []",
            'mutations:\n  - operation: modify\n    target: PER-BETA\n    details: Update beta.\n    expect:\n      body:\n        contains:\n          - "BETA_DONE"',
        ),
        encoding="utf-8",
    )
    spec_b.write_text(spec_b.read_text(encoding="utf-8") + "\nBETA_DONE\n", encoding="utf-8")
    # Empty-mutation open delta (must NEVER be flagged as ready_to_apply)
    create_delta(eidos_dir, "DLT-2026-002", title="Empty Draft Delta", kind="enabler")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "preexisting open deltas")

    # 1. Diff-touched open delta with UNFULFILLED mutation -> ready_to_apply_deltas == [] and --fail-on-warnings passes
    dlt_alpha = create_delta(eidos_dir, "DLT-2026-010", title="Update Alpha Persona", kind="enabler")
    dlt_alpha_id = dlt_alpha.stem.upper()
    dlt_alpha.write_text(
        dlt_alpha.read_text(encoding="utf-8").replace(
            "mutations: []",
            'mutations:\n  - operation: modify\n    target: PER-ALPHA\n    details: Update alpha.\n    expect:\n      body:\n        contains:\n          - "ALPHA_READY"',
        ),
        encoding="utf-8",
    )
    res_unfulfilled = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_unfulfilled.exit_code == 0, res_unfulfilled.output
    data_unfulfilled = orjson.loads(res_unfulfilled.output)
    assert data_unfulfilled["is_clean"] is True
    assert data_unfulfilled["ready_to_apply_deltas"] == []

    # 1b. Single-turn diff-touched case: open delta + target spec BOTH uncommitted together -> detected immediately
    orig_spec_a = spec_a.read_text(encoding="utf-8")
    spec_a.write_text(orig_spec_a + "\nALPHA_READY\n", encoding="utf-8")
    res_single_turn = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_single_turn.exit_code == 1
    assert [d["id"] for d in orjson.loads(res_single_turn.output)["ready_to_apply_deltas"]] == [dlt_alpha_id]

    # 1c. Schema-invalid open delta with satisfied mutations must NOT be reported as ready_to_apply
    orig_dlt_alpha = dlt_alpha.read_text(encoding="utf-8")
    dlt_alpha.write_text(orig_dlt_alpha.replace("kind: enabler", "kind: invalid_kind"), encoding="utf-8")
    res_invalid_dlt = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_invalid_dlt.exit_code == 1
    inv_dlt_data = orjson.loads(res_invalid_dlt.output)
    assert inv_dlt_data["is_clean"] is False
    assert inv_dlt_data["ready_to_apply_deltas"] == []
    dlt_alpha.write_text(orig_dlt_alpha, encoding="utf-8")
    spec_a.write_text(orig_spec_a, encoding="utf-8")

    # 2. Commit the unfulfilled delta, then fulfill ONLY PER-ALPHA in working tree (spec-overlapping multi-commit case)
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "propose DLT-2026-010")
    spec_a.write_text(spec_a.read_text(encoding="utf-8") + "\nALPHA_READY\n", encoding="utf-8")

    res_default_json = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_default_json.exit_code == 0
    data_ready = orjson.loads(res_default_json.output)
    assert data_ready["is_clean"] is True
    assert data_ready["drift_detected"] is False
    assert [d["id"] for d in data_ready["ready_to_apply_deltas"]] == [dlt_alpha_id]
    assert data_ready["ready_to_apply_deltas"][0]["verified_mutations"] == 1
    assert data_ready["ready_to_apply_deltas"][0]["total_mutations"] == 1

    # 3. Escalate under --fail-on-warnings (both proposed and in_review escalate; --warn-only suppresses exit 1)
    res_fail_rich = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings"])
    assert res_fail_rich.exit_code == 1
    assert "Open SpecDeltas Ready to Apply (Advisory)" in res_fail_rich.output
    assert "1 ready-to-apply open SpecDelta(s)" in res_fail_rich.output

    res_warn_only = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--warn-only"]
    )
    assert res_warn_only.exit_code == 0

    # 3b. Combined --fail-on-warnings banner when BOTH validation_warnings and ready_to_apply_deltas are non-empty
    import re

    (repo / "src" / "svc").mkdir(parents=True, exist_ok=True)
    dep_cnt = create_spec(eidos_dir, "container", "CNT-OLD-SVC", title="Old Service")
    act_cmp = create_spec(eidos_dir, "component", "CMP-NEW-SVC", title="New Service")
    dep_cnt.write_text(
        "---\ntype: tech/container\nid: CNT-OLD-SVC\ntitle: Old Service\nstatus: deprecated\n"
        "container_type: service\nruntime: Python\nsource_path: src/svc\n---\n# Old Service\n",
        encoding="utf-8",
    )
    act_cmp.write_text(
        "---\ntype: tech/component\nid: CMP-NEW-SVC\ntitle: New Service\nstatus: active\n"
        "container: CNT-OLD-SVC\nsource_path: src/svc\n---\n# New Service\n",
        encoding="utf-8",
    )
    res_combined = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings"])
    assert res_combined.exit_code == 1
    combined_flat = re.sub(r"\s+", " ", res_combined.output)
    assert "advisory validation warning(s) and 1 ready-to-apply open SpecDelta(s)" in combined_flat, combined_flat
    dep_cnt.unlink()
    act_cmp.unlink()

    ok_st, msg_st, _, _ = set_delta_status(eidos_dir, dlt_alpha_id, "in_review")
    assert ok_st, msg_st
    res_in_review_fail = runner.invoke(
        app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_in_review_fail.exit_code == 1
    in_review_data = orjson.loads(res_in_review_fail.output)
    assert in_review_data["ready_to_apply_deltas"][0]["status"] == "in_review"

    # 4. Commit on a branch and verify --base main --head HEAD detects ready_to_apply_deltas in commit-range mode
    _run_git(repo, "checkout", "-b", "feat/alpha")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "fulfill alpha without apply")
    res_branch_fail = runner.invoke(
        app, ["drift", "--base", "main", "--head", "HEAD", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_branch_fail.exit_code == 1
    assert [d["id"] for d in orjson.loads(res_branch_fail.output)["ready_to_apply_deltas"]] == [dlt_alpha_id]

    # 5. Apply delta -> ready_to_apply_deltas clears and --fail-on-warnings exits 0
    ok_app, msg_app, _ = apply_delta(eidos_dir, dlt_alpha_id)
    assert ok_app, msg_app
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "apply DLT-2026-010")
    res_applied = runner.invoke(
        app, ["drift", "--base", "main", "--head", "HEAD", "--path", str(eidos_dir), "--fail-on-warnings", "--json"]
    )
    assert res_applied.exit_code == 0, res_applied.output
    assert orjson.loads(res_applied.output)["ready_to_apply_deltas"] == []


def test_drift_untouched_consumers_advisory_and_barrels(tmp_path: Path):
    """Verify INV-DRIFT-UNTOUCHED-CONSUMERS: deterministic advisory untouched_consumers across direct imports, 1-hop barrels, body/signature/removed/constant/deleted changes, C# namespaces, commit-range snapshots, and non-blocking --fail-on-warnings."""
    import re
    import subprocess

    from eidos.cli.main import app
    from eidos.vcs.consumers import _extract_top_level_identifiers, _innermost_overlapping_symbols, _token_for_symbol

    def _run_git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    repo = tmp_path / "consumers_repo"
    repo.mkdir()
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test")

    eidos_dir = repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (eidos_dir / sub).mkdir(parents=True, exist_ok=True)

    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CONSUMERS\ntitle: Consumers Repo\nstatus: active\nversion: 1.0.0\narchetypes:\n  - library\n---\n# Consumers Repo\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Container\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE\ntitle: Core\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/pkg/helper.py\n  - src/pkg/facade.py\n  - src/pkg/legacy.py\n---\n"
        "# Core\n\n## Public Surface\n* `compute_rate`\n* `stable_helper`\n* `LegacyBox`\n* `deprecated_hook`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "services.md").write_text(
        "---\ntype: tech/component\nid: CMP-SERVICES\ntitle: Services\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/svc/direct_caller.py\n  - src/svc/barrel_caller.py\n  - src/svc/unrelated_caller.py\n"
        "  - src/svc/legacy_caller.py\n---\n# Services\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "dotnet.md").write_text(
        "---\ntype: tech/component\nid: CMP-DOTNET\ntitle: Dotnet\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/dotnet/Billing.cs\n  - src/dotnet/Checkout.cs\n---\n# Dotnet\n",
        encoding="utf-8",
    )

    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "svc").mkdir(parents=True)
    (repo / "src" / "dotnet").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "pkg" / "helper.py").write_text(
        "DEFAULT_RATE = 10\n\n"
        "class LegacyBox:\n"
        "    def __init__(self, value: int) -> None:\n"
        "        self.value = value\n\n"
        "    def format_value(self) -> str:\n"
        "        return str(self.value)\n\n"
        "def compute_rate(amount: int) -> int:\n"
        "    return amount * DEFAULT_RATE\n\n"
        "def stable_helper(x: int) -> int:\n"
        "    return x + 1\n\n"
        "def _private_old() -> int:\n"
        "    return 42\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "facade.py").write_text(
        "from pkg.helper import compute_rate as compute_rate\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "legacy.py").write_text(
        "def deprecated_hook() -> str:\n    return 'old'\n",
        encoding="utf-8",
    )
    (repo / "src" / "svc" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "svc" / "direct_caller.py").write_text(
        "from pkg.helper import compute_rate, _private_old, DEFAULT_RATE\n\n"
        "def run_direct(n: int) -> int:\n"
        "    return compute_rate(n) + _private_old() + DEFAULT_RATE\n",
        encoding="utf-8",
    )
    (repo / "src" / "svc" / "barrel_caller.py").write_text(
        "from pkg.facade import compute_rate\n\ndef run_via_facade(n: int) -> int:\n    return compute_rate(n)\n",
        encoding="utf-8",
    )
    # Imports pkg.helper, but ONLY references stable_helper -> MUST NOT be flagged when compute_rate changes.
    (repo / "src" / "svc" / "unrelated_caller.py").write_text(
        "from pkg.helper import stable_helper\n\ndef run_unrelated(n: int) -> int:\n    return stable_helper(n)\n",
        encoding="utf-8",
    )
    (repo / "src" / "svc" / "legacy_caller.py").write_text(
        "from pkg.legacy import deprecated_hook\n\ndef run_legacy() -> str:\n    return deprecated_hook()\n",
        encoding="utf-8",
    )
    (repo / "src" / "dotnet" / "Billing.cs").write_text(
        "namespace Acme.Billing {\n"
        "    public class InvoiceCalculator {\n"
        "        public int ComputeTotal(int amount) { return amount * 2; }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "dotnet" / "Checkout.cs").write_text(
        "using Acme.Billing;\n"
        "namespace Acme.Checkout {\n"
        "    public class Cart {\n"
        "        public int Checkout(int x) { return new InvoiceCalculator().ComputeTotal(x); }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    # Test file importing pkg.helper -> MUST be excluded from untouched_consumers.
    (repo / "tests" / "test_helper.py").write_text(
        "from pkg.helper import compute_rate\n\ndef test_rate():\n    assert compute_rate(2) == 20\n",
        encoding="utf-8",
    )

    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "initial commit")

    # 1. Body-only edit to compute_rate + constant DEFAULT_RATE + removed _private_old (no spec drift on body-only,
    #    plus check direct, barrel via facade.py, facade.py itself, unrelated exclusion, test exclusion, and --fail-on-warnings = 0).
    (repo / "src" / "pkg" / "helper.py").write_text(
        "DEFAULT_RATE = 20\n\n"
        "class LegacyBox:\n"
        "    def __init__(self, value: int) -> None:\n"
        "        self.value = value\n\n"
        "    def format_value(self) -> str:\n"
        "        return str(self.value)\n\n"
        "def compute_rate(amount: int) -> int:\n"
        "    return (amount + 1) * DEFAULT_RATE\n\n"
        "def stable_helper(x: int) -> int:\n"
        "    return x + 1\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    res_json = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings", "--json"])
    assert res_json.exit_code == 0, res_json.output
    data = orjson.loads(res_json.output)
    assert data["is_clean"] is True

    consumers = data["untouched_consumers"]
    by_file = {c["file"]: c for c in consumers}
    assert "src/svc/direct_caller.py" in by_file
    assert "src/svc/barrel_caller.py" in by_file
    assert "src/pkg/facade.py" in by_file
    assert "src/svc/unrelated_caller.py" not in by_file
    assert "tests/test_helper.py" not in by_file

    direct = by_file["src/svc/direct_caller.py"]
    assert direct["owner"] == "CMP-SERVICES"
    assert direct["target_file"] == "src/pkg/helper.py"
    assert direct["via"] is None
    assert "compute_rate" in direct["symbols"]
    assert "_private_old" in direct["symbols"]
    assert "DEFAULT_RATE" in direct["symbols"]
    assert direct["change_kinds"][0] == "symbol_removed"
    assert "body_changed" in direct["change_kinds"]

    barrel = by_file["src/svc/barrel_caller.py"]
    assert barrel["owner"] == "CMP-SERVICES"
    assert barrel["target_file"] == "src/pkg/helper.py"
    assert barrel["via"] == "src/pkg/facade.py"
    assert barrel["symbols"] == ["compute_rate"]
    assert barrel["change_kinds"] == ["body_changed"]

    # Direct consumer with symbol_removed ranks ahead of body_changed-only barrel consumer.
    assert consumers.index(direct) < consumers.index(barrel)

    # Rich terminal output renders advisory section while exiting 0 even under --fail-on-warnings.
    res_rich = runner.invoke(
        app,
        ["drift", "--uncommitted", "--path", str(eidos_dir), "--fail-on-warnings"],
    )
    assert res_rich.exit_code == 0, res_rich.output
    rich_flat = re.sub(r"\s+", " ", res_rich.output)
    assert "Untouched Sibling Consumers to Review (Advisory)" in rich_flat
    assert "src/svc/direct_caller.py" in rich_flat
    assert "[symbol_removed, body_changed]" in rich_flat
    assert "via src/pkg/facade.py" in rich_flat
    assert "[body_changed]" in rich_flat

    # 2. Modifying direct_caller.py removes it from untouched_consumers (already in diff).
    (repo / "src" / "svc" / "direct_caller.py").write_text(
        "from pkg.helper import compute_rate, DEFAULT_RATE\n\n"
        "def run_direct(n: int) -> int:\n"
        "    return compute_rate(n) + DEFAULT_RATE\n",
        encoding="utf-8",
    )
    res_touched = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir), "--json"])
    assert res_touched.exit_code == 0, res_touched.output
    touched_files = {c["file"] for c in orjson.loads(res_touched.output)["untouched_consumers"]}
    assert "src/svc/direct_caller.py" not in touched_files
    assert "src/svc/barrel_caller.py" in touched_files

    # 3. Deleted target file + C# namespace consumer + commit-range (--base main --head HEAD) snapshot isolation.
    (repo / "src" / "pkg" / "legacy.py").unlink()
    (repo / "src" / "dotnet" / "Billing.cs").write_text(
        "namespace Acme.Billing {\n"
        "    public class InvoiceCalculator {\n"
        "        public int ComputeTotal(int amount) { return amount * 3; }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    # Keep living specs synced with deleted legacy.py so commit-range drift is clean.
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Container\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\n---\n"
        "# App\n\nRetired `src/pkg/legacy.py` module.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE\ntitle: Core\ncontainer: CNT-APP\nstatus: active\n"
        "source_path:\n  - src/pkg/helper.py\n  - src/pkg/facade.py\n---\n"
        "# Core\n\nRemoved `src/pkg/legacy.py`.\n\n## Public Surface\n* `compute_rate`\n* `stable_helper`\n* `LegacyBox`\n",
        encoding="utf-8",
    )
    _run_git(repo, "checkout", "-b", "feat/consumers")
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", "update helper, delete legacy, edit Billing.cs")

    res_branch = runner.invoke(
        app,
        ["drift", "--base", "main", "--head", "HEAD", "--path", str(eidos_dir), "--fail-on-warnings", "--json"],
    )
    assert res_branch.exit_code == 0, res_branch.output
    branch_data = orjson.loads(res_branch.output)
    assert branch_data["is_clean"] is True
    branch_consumers = branch_data["untouched_consumers"]
    branch_by_file = {c["file"]: c for c in branch_consumers}

    assert "src/svc/legacy_caller.py" in branch_by_file
    assert branch_by_file["src/svc/legacy_caller.py"]["change_kinds"] == ["file_deleted"]
    assert branch_by_file["src/svc/legacy_caller.py"]["target_file"] == "src/pkg/legacy.py"
    # file_deleted has severity 0 -> sorted first.
    assert branch_consumers[0]["file"] == "src/svc/legacy_caller.py"

    assert "src/dotnet/Checkout.cs" in branch_by_file
    assert branch_by_file["src/dotnet/Checkout.cs"]["target_file"] == "src/dotnet/Billing.cs"
    assert any("ComputeTotal" in s for s in branch_by_file["src/dotnet/Checkout.cs"]["symbols"])

    # Snapshot paths must never leak into untouched_consumers output.
    for uc in branch_consumers:
        assert "eidos_head_" not in uc["file"]
        assert "eidos_head_" not in uc["target_file"]

    # 4. Unit checks for helper edge cases: dunders, nested classes, Python multi-line/deleted constants vs multiline
    #    strings, wildcard barrels, deleted C# namespace targets, Java single-class imports, and CLI Rich >15 overflow.
    assert _token_for_symbol("LegacyBox", "__init__") == ("LegacyBox.__init__", "legacybox")
    assert _token_for_symbol("LegacyBox", "__call__") == ("LegacyBox.__call__", "legacybox")
    assert _token_for_symbol("Outer::Inner", "id") == ("Outer::Inner.id", "inner")
    assert _extract_top_level_identifiers(["    INDENTED = 1", "return = 2", "API_VER = '2'"], 1, 3) == ["API_VER"]
    assert _innermost_overlapping_symbols([], 1, 2) == []

    from eidos.vcs.consumers import _extract_file_change_summary
    from eidos.vcs.structural import _SymbolMapCache

    py_old = '"""\nstatus = 1\n"""\n__all__ = ["MULTI_ITEMS"]\nMULTI_ITEMS = {\n    "alpha",\n}\nOLD_CONST = 99\n'
    py_new = '"""\nstatus = 2\n"""\n__all__ = ["MULTI_ITEMS", "EXTRA"]\nMULTI_ITEMS = {\n    "alpha",\n    "beta",\n}\n'
    py_sum = _extract_file_change_summary(
        "src/pkg/consts.py",
        py_old,
        py_new,
        smap=_SymbolMapCache({"src/pkg/consts.py": (py_old, py_new)}),
        symbol_diff=None,
    )
    assert "MULTI_ITEMS" in py_sum.symbol_kinds and py_sum.symbol_kinds["MULTI_ITEMS"] == {"body_changed"}
    assert "OLD_CONST" in py_sum.symbol_kinds and py_sum.symbol_kinds["OLD_CONST"] == {"symbol_removed"}
    assert "status" not in py_sum.symbol_kinds
    assert "__all__" not in py_sum.symbol_kinds

    # Wildcard barrel (__init__.py `from .helper import *`), same-package non-reexport sibling, Java single-class import,
    # and deleted C# namespace target.
    wild_repo = tmp_path / "poly_barrel_repo"
    wild_repo.mkdir()
    _run_git(wild_repo, "init", "-b", "main")
    _run_git(wild_repo, "config", "user.email", "test@example.com")
    _run_git(wild_repo, "config", "user.name", "Test")
    w_eidos = wild_repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (w_eidos / sub).mkdir(parents=True, exist_ok=True)
    (w_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-WILD\ntitle: Wild\nstatus: active\nversion: 1.0.0\narchetypes:\n  - library\n---\n# Wild\n",
        encoding="utf-8",
    )
    (w_eidos / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-WILD\ntitle: Wild\nstatus: active\ncontainer_type: library\nruntime: Polyglot\nsource_path: src\n---\n# Wild\n",
        encoding="utf-8",
    )
    for d in ("src/pkg", "src/app", "src/java/billing", "src/java/app", "src/cs"):
        (wild_repo / d).mkdir(parents=True)
    (wild_repo / "src" / "pkg" / "helper.py").write_text(
        "def wild_calc(x: int) -> int:\n    return x + 1\n", encoding="utf-8"
    )
    (wild_repo / "src" / "pkg" / "__init__.py").write_text("from .helper import *\n", encoding="utf-8")
    # Same-package sibling importing helper.py without referencing wild_calc (exercises facade skip branch).
    (wild_repo / "src" / "pkg" / "sibling.py").write_text(
        "from pkg import helper\n\ndef other() -> int:\n    return 0\n", encoding="utf-8"
    )
    (wild_repo / "src" / "app" / "wild_consumer.py").write_text(
        "from pkg import wild_calc\nfrom pkg.sibling import other\n\ndef go() -> int:\n    return wild_calc(1) + other()\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "java" / "billing" / "Pricer.java").write_text(
        "package com.acme.billing;\npublic class Pricer {\n    public int price(int n) { return n * 2; }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "java" / "app" / "OrderApp.java").write_text(
        "package com.acme.app;\nimport com.acme.billing.Pricer;\npublic class OrderApp {\n    int run(int n) { return new Pricer().price(n); }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "RetiredTax.cs").write_text(
        "namespace Acme.Tax {\n    public class RetiredTaxEngine {\n        public int CalcTax(int x) { return x; }\n    }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "TaxCaller.cs").write_text(
        "using Acme.Tax;\nnamespace Acme.Orders {\n    public class OrderSvc {\n        public int Run(int x) { return new RetiredTaxEngine().CalcTax(x); }\n    }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "UnrelatedTaxCaller.cs").write_text(
        "using Acme.Tax;\nnamespace Acme.Orders {\n    public class OtherSvc {\n        public int Run(int x) { return x; }\n    }\n}\n",
        encoding="utf-8",
    )
    _run_git(wild_repo, "add", ".")
    _run_git(wild_repo, "commit", "-m", "init wild")

    (wild_repo / "src" / "pkg" / "helper.py").write_text(
        "def wild_calc(x: int) -> int:\n    return x + 2\n", encoding="utf-8"
    )
    (wild_repo / "src" / "java" / "billing" / "Pricer.java").write_text(
        "package com.acme.billing;\npublic class Pricer {\n    public int price(int n) { return n * 3; }\n}\n",
        encoding="utf-8",
    )
    (wild_repo / "src" / "cs" / "RetiredTax.cs").unlink()

    wild_res = detect_drift(repo_root=wild_repo, eidos_dir=w_eidos, uncommitted=True)
    wild_by_file = {c["file"]: c for c in wild_res.untouched_consumers}
    assert "src/app/wild_consumer.py" in wild_by_file
    assert wild_by_file["src/app/wild_consumer.py"]["via"] == "src/pkg/__init__.py"
    assert wild_by_file["src/app/wild_consumer.py"]["symbols"] == ["wild_calc"]
    assert "src/java/app/OrderApp.java" in wild_by_file
    assert any("price" in s for s in wild_by_file["src/java/app/OrderApp.java"]["symbols"])
    assert "src/cs/TaxCaller.cs" in wild_by_file
    assert wild_by_file["src/cs/TaxCaller.cs"]["change_kinds"] == ["file_deleted"]
    assert "src/cs/UnrelatedTaxCaller.cs" not in wild_by_file

    # CLI Rich overflow (>15 consumers) and >5 symbols truncation (+1) + bracketed path escaping.
    many_consumers = [
        {
            "file": f"src/app/[id]/c_{i:02d}.py",
            "line": i + 1,
            "owner": "CMP-SERVICES",
            "target_file": "src/pkg/helper.py",
            "symbols": [f"sym_{j}" for j in range(6)],
            "change_kinds": ["body_changed"],
            "via": None,
        }
        for i in range(17)
    ]
    from unittest.mock import patch

    from eidos.core.spec.validator import ValidationReport
    from eidos.vcs.diff import ChangedFilesClassification
    from eidos.vcs.drift import DriftCheckResult

    mock_result = DriftCheckResult(
        is_clean=True,
        drift_detected=False,
        workflow_mode="direct",
        classification=ChangedFilesClassification(),
        validation_report=ValidationReport(),
        untouched_consumers=many_consumers,
    )
    with patch("eidos.cli.drift_commands.detect_drift", return_value=mock_result):
        res_overflow = runner.invoke(app, ["drift", "--uncommitted", "--path", str(eidos_dir)])
    assert res_overflow.exit_code == 0, res_overflow.output
    ov_flat = re.sub(r"\s+", " ", res_overflow.output)
    assert "src/app/[id]/c_00.py:1" in ov_flat
    assert "[body_changed]" in ov_flat
    assert "(+1)" in ov_flat
    assert "... and 2 more (use --json for full list)" in ov_flat

    # 5. Go (go.mod multi-file package, third-party rejection, deleted .go file, code_couplings dedup)
    #    and Rust (crate::, super::, self::, wildcard lib.rs barrel, grouped use_list, Cargo workspace cross-crate).
    go_rs_repo = tmp_path / "go_rust_repo"
    go_rs_repo.mkdir()
    _run_git(go_rs_repo, "init", "-b", "main")
    _run_git(go_rs_repo, "config", "user.email", "test@example.com")
    _run_git(go_rs_repo, "config", "user.name", "Test")
    gr_eidos = go_rs_repo / "eidos"
    for sub in ("architecture/containers", "architecture/components"):
        (gr_eidos / sub).mkdir(parents=True, exist_ok=True)
    (gr_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-GORS\ntitle: GoRust\nstatus: active\nversion: 1.0.0\narchetypes:\n  - library\n---\n# GoRust\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "containers" / "go-svc.md").write_text(
        "---\ntype: tech/container\nid: CNT-GO\ntitle: Go Service\nstatus: active\ncontainer_type: service\nruntime: Go 1.23\n"
        "source_path:\n  - internal\n  - cmd\n---\n# Go Service\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "go-billing.md").write_text(
        "---\ntype: tech/component\nid: CMP-GO-BILLING\ntitle: GoBilling\ncontainer: CNT-GO\nstatus: active\n"
        "source_path: internal/billing\n---\n# GoBilling\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "go-api.md").write_text(
        "---\ntype: tech/component\nid: CMP-GO-API\ntitle: GoApi\ncontainer: CNT-GO\nstatus: active\n"
        "source_path: cmd\n---\n# GoApi\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "containers" / "rust-ws.md").write_text(
        "---\ntype: tech/container\nid: CNT-RUST\ntitle: Rust Workspace\nstatus: active\ncontainer_type: library\nruntime: Rust 1.82\n"
        "source_path: crates\n---\n# Rust Workspace\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "rust-core.md").write_text(
        "---\ntype: tech/component\nid: CMP-RS-CORE\ntitle: RustCore\ncontainer: CNT-RUST\nstatus: active\n"
        "source_path: crates/core-lib/src\n---\n# RustCore\n",
        encoding="utf-8",
    )
    (gr_eidos / "architecture" / "components" / "rust-app.md").write_text(
        "---\ntype: tech/component\nid: CMP-RS-APP\ntitle: RustApp\ncontainer: CNT-RUST\nstatus: active\n"
        "source_path: crates/app-bin/src\n---\n# RustApp\n",
        encoding="utf-8",
    )

    for rel_dir in (
        "internal/billing",
        "cmd/api",
        "cmd/worker",
        "crates/core-lib/src/pricing",
        "crates/app-bin/src/handlers",
    ):
        (go_rs_repo / rel_dir).mkdir(parents=True)

    (go_rs_repo / "go.mod").write_text("module github.com/acme/shop\n\ngo 1.23\n", encoding="utf-8")
    (go_rs_repo / "internal" / "billing" / "tax.go").write_text(
        "package billing\n\nfunc CalcTax(amount int) int {\n\treturn amount * 10\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "invoice.go").write_text(
        "package billing\n\nfunc BuildInvoice(id int) int {\n\treturn id + 1\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "retired.go").write_text(
        "package billing\n\nfunc RetiredDiscount(x int) int {\n\treturn x\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "doc.go").write_text(
        "// Package billing handles invoicing.\npackage billing\n",
        encoding="utf-8",
    )
    (go_rs_repo / "cmd" / "api" / "main.go").write_text(
        'package main\n\nimport (\n\t"fmt"\n\t"github.com/acme/shop/internal/billing"\n\t"github.com/other/shop/internal/billing"\n)\n\n'
        "func Handle() {\n\tfmt.Println(billing.CalcTax(5) + billing.RetiredDiscount(1))\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "cmd" / "worker" / "main.go").write_text(
        'package main\n\nimport "github.com/acme/shop/internal/billing"\n\n'
        "func RunWorker() int {\n\treturn billing.BuildInvoice(9)\n}\n",
        encoding="utf-8",
    )

    (go_rs_repo / "crates" / "core-lib" / "Cargo.toml").write_text(
        '[package]\nname = "core-lib"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (go_rs_repo / "crates" / "core-lib" / "src" / "lib.rs").write_text(
        "pub mod pricing;\npub use pricing::*;\n", encoding="utf-8"
    )
    (go_rs_repo / "crates" / "core-lib" / "src" / "pricing" / "mod.rs").write_text(
        "pub fn calc_price(n: i32) -> i32 { n * 2 }\n\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    use super::*;\n"
        "    #[test]\n"
        "    fn it_works() { assert_eq!(calc_price(2), 4); }\n"
        "}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "core-lib" / "src" / "sibling.rs").write_text(
        "use crate::calc_price;\n\npub fn run_sibling(n: i32) -> i32 { calc_price(n) }\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "app-bin" / "Cargo.toml").write_text(
        '[package]\nname = "app-bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "main.rs").write_text(
        "mod handlers;\nuse core_lib::pricing::calc_price;\nuse std::collections::HashMap;\n\n"
        "fn main() { let _ = calc_price(3); let _ = handlers::format_price(3); }\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "mod.rs").write_text(
        "pub mod fmt_helper;\nuse self::fmt_helper::wrap_price;\n\n"
        "pub fn format_price(n: i32) -> i32 { wrap_price(n) }\n",
        encoding="utf-8",
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "fmt_helper.rs").write_text(
        "pub fn wrap_price(n: i32) -> i32 { n + 1 }\n", encoding="utf-8"
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "super_caller.rs").write_text(
        "use super::fmt_helper::wrap_price;\n\npub fn call_super(n: i32) -> i32 { wrap_price(n) }\n",
        encoding="utf-8",
    )

    _run_git(go_rs_repo, "add", ".")
    _run_git(go_rs_repo, "commit", "-m", "init go and rust workspace")

    # Modify Go tax.go + delete retired.go; modify Rust pricing/mod.rs + fmt_helper.rs.
    (go_rs_repo / "internal" / "billing" / "tax.go").write_text(
        "package billing\n\nfunc CalcTax(amount int) int {\n\treturn amount * 15\n}\n",
        encoding="utf-8",
    )
    (go_rs_repo / "internal" / "billing" / "retired.go").unlink()
    (go_rs_repo / "internal" / "billing" / "doc.go").unlink()
    (go_rs_repo / "crates" / "core-lib" / "src" / "pricing" / "mod.rs").write_text(
        "pub fn calc_price(n: i32) -> i32 { n * 3 }\n", encoding="utf-8"
    )
    (go_rs_repo / "crates" / "app-bin" / "src" / "handlers" / "fmt_helper.rs").write_text(
        "pub fn wrap_price(n: i32) -> i32 { n + 5 }\n", encoding="utf-8"
    )

    gr_res = detect_drift(repo_root=go_rs_repo, eidos_dir=gr_eidos, uncommitted=True)
    gr_pairs = {(c["file"], c["target_file"]): c for c in gr_res.untouched_consumers}

    # Go: cmd/api/main.go flagged for both tax.go (CalcTax) and deleted retired.go (RetiredDiscount);
    #     cmd/worker/main.go NOT flagged for either!
    assert ("cmd/api/main.go", "internal/billing/tax.go") in gr_pairs
    assert gr_pairs[("cmd/api/main.go", "internal/billing/tax.go")]["symbols"] == ["CalcTax"]
    assert ("cmd/api/main.go", "internal/billing/retired.go") in gr_pairs
    assert gr_pairs[("cmd/api/main.go", "internal/billing/retired.go")]["change_kinds"] == ["file_deleted"]
    assert ("cmd/worker/main.go", "internal/billing/tax.go") not in gr_pairs
    assert ("cmd/worker/main.go", "internal/billing/retired.go") not in gr_pairs
    # Deleting doc-only doc.go when sibling .go files remain must NOT blast package importers.
    assert ("cmd/api/main.go", "internal/billing/doc.go") not in gr_pairs
    assert ("cmd/worker/main.go", "internal/billing/doc.go") not in gr_pairs

    # Rust: wildcard barrel lib.rs -> sibling.rs, cross-crate core_lib -> app-bin/src/main.rs,
    #       self:: in handlers/mod.rs, and super:: in handlers/super_caller.rs!
    assert ("crates/core-lib/src/sibling.rs", "crates/core-lib/src/pricing/mod.rs") in gr_pairs
    assert gr_pairs[("crates/core-lib/src/sibling.rs", "crates/core-lib/src/pricing/mod.rs")]["via"] == (
        "crates/core-lib/src/lib.rs"
    )
    assert ("crates/app-bin/src/main.rs", "crates/core-lib/src/pricing/mod.rs") in gr_pairs
    assert ("crates/app-bin/src/handlers/mod.rs", "crates/app-bin/src/handlers/fmt_helper.rs") in gr_pairs
    assert ("crates/app-bin/src/handlers/super_caller.rs", "crates/app-bin/src/handlers/fmt_helper.rs") in gr_pairs

    # Verify code_couplings deduplicated Go package import to 1 coupling per importing file -> target component
    # and recorded cross-crate Rust ast_import coupling (CMP-RS-APP -> CMP-RS-CORE).
    from eidos.core.index.graph.graph_index import get_architectural_index

    gr_idx = get_architectural_index(repo_root=go_rs_repo, eidos_dir=gr_eidos)
    gr_conn = gr_idx._get_connection()
    go_couplings = gr_conn.execute(
        "SELECT src_file, target_ref FROM code_couplings WHERE source_entity_id = 'CMP-GO-API' AND target_entity_id = 'CMP-GO-BILLING';"
    ).fetchall()
    assert len(go_couplings) == 2  # 1 from cmd/api/main.go + 1 from cmd/worker/main.go (deduped across package files)
    assert all(r["target_ref"] == "internal/billing" for r in go_couplings)
    rs_couplings = gr_conn.execute(
        "SELECT src_file, target_ref FROM code_couplings WHERE source_entity_id = 'CMP-RS-APP' AND target_entity_id = 'CMP-RS-CORE';"
    ).fetchall()
    assert len(rs_couplings) == 1
    assert rs_couplings[0]["src_file"] == "crates/app-bin/src/main.rs"
    assert rs_couplings[0]["target_ref"] == "crates/core-lib/src/pricing/mod.rs"


def test_drift_affected_memories_advisory_isolation(tmp_path: Path) -> None:
    """Verify INV-DRIFT-AFFECTED-MEMORIES-ADVISORY: diff-scoped affected_memories matching, --head snapshot isolation, and strict non-blocking semantics even under --fail-on-warnings."""
    import subprocess

    import orjson
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.memory import add_memory, archive_memory

    def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    repo = tmp_path / "drift_mem_repo"
    repo.mkdir()
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.email", "dev@example.com")
    _run_git(repo, "config", "user.name", "Dev")

    init_repository(repo, title="Drift Memory Repo")
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "api.py").write_text("def handle_request() -> int:\n    return 200\n", encoding="utf-8")
    (repo / "src" / "worker.py").write_text("def run_job() -> int:\n    return 1\n", encoding="utf-8")

    (eidos_dir / "architecture" / "containers" / "cnt-app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "---\n# App Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-api.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-API\n"
        "title: ApiHandler\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/api.py\n"
        "---\n# ApiHandler\n\n## Public Surface\n* `handle_request()`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-worker.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-WORKER\n"
        "title: WorkerRunner\n"
        "container: CNT-APP\n"
        "status: active\n"
        "source_path: src/worker.py\n"
        "---\n# WorkerRunner\n\n## Public Surface\n* `run_job()`\n",
        encoding="utf-8",
    )

    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", "initial")

    # Seed active fresh, stale, expired, unrelated, global, and archived memories
    m_fresh = add_memory(
        eidos_dir,
        title="Keep API response headers lowercase",
        guidance="Normalize response headers in src/api.py.",
        paths=["src/api.py"],
        use_semantic=False,
    )
    m_stale = add_memory(
        eidos_dir,
        title="Legacy API middleware cleanup",
        summary="Legacy middleware file was removed.",
        paths=["src/api.py", "src/removed_middleware.py"],
        use_semantic=False,
    )
    m_expired = add_memory(
        eidos_dir,
        title="Temporary API rate limit cap",
        category="project",
        summary="Temporary rate cap during migration.",
        entities=["CMP-API"],
        expires_at="2020-01-01",
        use_semantic=False,
    )
    m_unrelated = add_memory(
        eidos_dir,
        title="Worker batch size limit",
        summary="Keep worker batches under 500.",
        paths=["src/worker.py"],
        use_semantic=False,
    )
    m_global = add_memory(
        eidos_dir,
        title="Global formatting convention",
        summary="Run ruff format before pushing.",
        use_semantic=False,
    )
    m_archived = add_memory(
        eidos_dir,
        title="Archived API note",
        summary="Retired API tip.",
        paths=["src/api.py"],
        use_semantic=False,
    )
    archive_memory(eidos_dir, m_archived["id"], reason="Superseded")

    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", "add team memories")

    # Body-only edit to src/api.py (zero drift, is_clean=True)
    (repo / "src" / "api.py").write_text("def handle_request() -> int:\n    return 201\n", encoding="utf-8")

    # 1. Uncommitted drift: diff-scoped affected_memories sorted by severity (expired -> stale -> fresh), strictly non-blocking
    res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res.is_clean is True
    assert res.drift_detected is False
    aff_ids = [m["id"] for m in res.affected_memories]
    assert aff_ids == [m_expired["id"], m_stale["id"], m_fresh["id"]]
    assert [m["freshness"] for m in res.affected_memories] == ["expired", "stale", "fresh"]
    assert m_unrelated["id"] not in aff_ids
    assert m_global["id"] not in aff_ids
    assert m_archived["id"] not in aff_ids

    # 2. CLI --json & Rich under --fail-on-warnings MUST stay exit code 0!
    cli = CliRunner()
    cli_json = cli.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--path", str(eidos_dir), "--json"])
    assert cli_json.exit_code == 0, cli_json.stdout
    payload = orjson.loads(cli_json.stdout)
    assert payload["is_clean"] is True
    assert [m["id"] for m in payload["affected_memories"]] == [m_expired["id"], m_stale["id"], m_fresh["id"]]

    cli_rich = cli.invoke(app, ["drift", "--uncommitted", "--fail-on-warnings", "--path", str(eidos_dir)])
    assert cli_rich.exit_code == 0, cli_rich.stdout
    rich_flat = " ".join(cli_rich.stdout.split())
    assert "Team Operational Memories Affected by Diff (Advisory)" in rich_flat
    assert f"eidos memory verify {m_stale['id']}" in rich_flat
    assert f"eidos memory archive {m_expired['id']}" in rich_flat

    # 3. --base/--head commit-range snapshot isolation: uncommitted memory edits MUST NOT leak into commit-range drift
    _run_git(repo, "add", "src/api.py")
    _run_git(repo, "commit", "-m", "body-only api tweak")
    m_wt_only = add_memory(
        eidos_dir,
        title="Working tree only API note",
        summary="Uncommitted note must not leak into commit-range drift.",
        paths=["src/api.py"],
        use_semantic=False,
    )

    range_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref="HEAD~1", head_ref="HEAD", uncommitted=False)
    assert range_res.is_clean is True
    range_ids = [m["id"] for m in range_res.affected_memories]
    assert m_wt_only["id"] not in range_ids
    assert range_ids == [m_expired["id"], m_stale["id"], m_fresh["id"]]
    # Committed path-anchored fresh memory stays 'fresh' (not 'unverifiable') in snapshot runs!
    fresh_item = next(m for m in range_res.affected_memories if m["id"] == m_fresh["id"])
    assert fresh_item["freshness"] == "fresh"
    assert str(tmp_path) not in fresh_item["relative_path"]

    # 4. Stacked applied SpecDeltas in the same diff: a later verified SemVer bump cleanly supersedes an earlier one
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "contracts").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "contracts" / "ctr-api.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API\n"
        "title: App API\n"
        "status: active\n"
        'version: "2.1.0"\n'
        "protocol: other\n"
        "custom_protocol: internal_rpc\n"
        "container: CNT-APP\n"
        "---\n# App API\n\nSupports v2.0 and v2.1.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-901-bump-major-aaaa.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901-BUMP-MAJOR-AAAA\n"
        'title: "Major API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Major bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.0.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.0.0"\n'
        "      body:\n"
        "        contains: ['v2.0']\n"
        "---\n# SpecDelta: Major API bump\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-902-bump-minor-bbbb.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-902-BUMP-MINOR-BBBB\n"
        'title: "Minor API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Minor bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.1.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.1.0"\n'
        "      body:\n"
        "        contains: ['v2.1']\n"
        "---\n# SpecDelta: Minor API bump\n",
        encoding="utf-8",
    )
    stacked_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert stacked_res.is_clean is True, stacked_res.validation_errors

    # 4b. Security check: superseded SemVer MUST NOT waive an unfulfilled sibling expect.frontmatter key!
    (eidos_dir / "deltas" / "dlt-2026-901-bump-major-aaaa.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901-BUMP-MAJOR-AAAA\n"
        'title: "Major API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Major bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.0.0 and record DEC-NEVER-IMPLEMENTED.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.0.0"\n'
        '        decisions.id: ["DEC-NEVER-IMPLEMENTED"]\n'
        "      body:\n"
        "        contains: ['v2.0']\n"
        "---\n# SpecDelta: Major API bump\n",
        encoding="utf-8",
    )
    bypass_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert bypass_res.is_clean is False
    assert any("DEC-NEVER-IMPLEMENTED" in e for e in bypass_res.validation_errors)

    # 4c. 3-delta chain (DLT-1 -> DLT-2 -> DLT-3) with path-vs-ID target normalization passes cleanly
    (eidos_dir / "domains" / "app" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "app" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-APP\ntitle: App\nstatus: active\nclassification: core\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "app" / "capabilities" / "cap-app.md").write_text(
        "---\ntype: product/capability\nid: CAP-APP\ntitle: App Cap\ndomain: DOM-APP\nstatus: active\nversion: '1.2.0'\ntechnical:\n  containers: [CNT-APP]\n---\n# App Cap\n\nv1.1 and v1.2.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-901-bump-major-aaaa.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901-BUMP-MAJOR-AAAA\n"
        'title: "Major API bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Major bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: eidos/architecture/contracts/ctr-api.md\n"
        "    details: Bump CTR-API to 2.0.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.0.0"\n'
        "      body:\n"
        "        contains: ['v2.0']\n"
        "---\n# SpecDelta: Major API bump\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-902-bump-minor-bbbb.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-902-BUMP-MINOR-BBBB\n"
        'title: "Minor API and Cap bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Minor bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CTR-API\n"
        "    details: Bump CTR-API to 2.1.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "2.1.0"\n'
        "      body:\n"
        "        contains: ['v2.1']\n"
        "  - operation: modify\n"
        "    target: CAP-APP\n"
        "    details: Bump CAP-APP to 1.1.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.1.0"\n'
        "      body:\n"
        "        contains: ['v1.1']\n"
        "---\n# SpecDelta: Minor API and Cap bump\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-903-bump-cap-cccc.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-903-BUMP-CAP-CCCC\n"
        'title: "Cap 1.2 bump"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Cap bump.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CAP-APP\n"
        "    details: Bump CAP-APP to 1.2.0.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.2.0"\n'
        "      body:\n"
        "        contains: ['v1.2']\n"
        "---\n# SpecDelta: Cap 1.2 bump\n",
        encoding="utf-8",
    )
    chain_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert chain_res.is_clean is True, chain_res.validation_errors

    # 5. Doc file edits (classification.doc_files) & parent container (CNT-*) anchors surface in affected_memories,
    #    while non-spec files under eidos/memory/ (e.g. notes.txt) stay excluded.
    (repo / "docs" / "guides").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "guides" / "cli.md").write_text("# CLI Guide\n", encoding="utf-8")
    m_doc = add_memory(
        eidos_dir,
        title="Docs CLI quote convention",
        summary="Keep quoted CLI examples free of nested flags.",
        paths=["docs/guides/**"],
        use_semantic=False,
    )
    m_parent_cnt = add_memory(
        eidos_dir,
        title="App container env var requirement",
        summary="CNT-APP requires APP_ENV set in tests.",
        entities=["CNT-APP"],
        use_semantic=False,
    )
    (eidos_dir / "memory" / "notes.txt").write_text("scratch\n", encoding="utf-8")
    (repo / "src" / "api.py").write_text("def handle_request() -> int:\n    return 202\n", encoding="utf-8")
    doc_cnt_res = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    doc_cnt_ids = [m["id"] for m in doc_cnt_res.affected_memories]
    assert m_doc["id"] in doc_cnt_ids
    assert m_parent_cnt["id"] in doc_cnt_ids
    assert all("eidos/memory/notes.txt" not in m["matched_paths"] for m in doc_cnt_res.affected_memories)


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


def test_filter_sibling_relocated_symbols_includes_child_components_not_other_containers(tmp_path: Path) -> None:
    """Relocating a CMP-* file into a subpackage inside its parent CNT-* must not trigger false stale_removed_symbol on CNT-*."""
    import os
    import sqlite3
    import subprocess as sp

    from eidos.vcs.structural import _filter_sibling_relocated_symbols, _SymbolMapCache

    repo = tmp_path / "reloc_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    src_app = repo / "src" / "app"
    src_other = repo / "src" / "other"
    for d in (cnt_dir, cmp_dir, src_app, src_other):
        d.mkdir(parents=True, exist_ok=True)

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    sp.run(["git", "init"], cwd=repo, env=git_env, check=True, capture_output=True)
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-RELOC\ntitle: Reloc\nstatus: active\narchetypes:\n  - library\n---\n# Reloc\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-RELOC\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Arch\n",
        encoding="utf-8",
    )
    cnt_app = cnt_dir / "app.md"
    cnt_app.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n"
        "# App\n\n"
        "Uses `StorageEngine` in `storage.py`.\n",
        encoding="utf-8",
    )
    (cnt_dir / "other.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-OTHER\n"
        "title: Other\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/other\n"
        "---\n"
        "# Other\n",
        encoding="utf-8",
    )
    cmp_storage = cmp_dir / "storage.md"
    cmp_storage.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-STORAGE\n"
        "title: Storage\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/storage.py\n"
        "---\n"
        "# Storage\n\n"
        "## Public Surface\n"
        "* `StorageEngine`\n",
        encoding="utf-8",
    )
    (src_app / "storage.py").write_text("class StorageEngine:\n    pass\n", encoding="utf-8")
    (src_other / "keep.py").write_text("def keep() -> int:\n    return 1\n", encoding="utf-8")
    sp.run(["git", "add", "."], cwd=repo, env=git_env, check=True, capture_output=True)
    sp.run(["git", "commit", "-m", "baseline"], cwd=repo, env=git_env, check=True, capture_output=True)

    # 1. Move src/app/storage.py -> src/app/graph/storage.py inside child CMP-STORAGE of CNT-APP
    (src_app / "graph").mkdir()
    sp.run(["git", "mv", "src/app/storage.py", "src/app/graph/storage.py"], cwd=repo, env=git_env, check=True)
    cmp_storage.write_text(
        cmp_storage.read_text(encoding="utf-8").replace("src/app/storage.py", "src/app/graph/storage.py"),
        encoding="utf-8",
    )
    cnt_app.write_text(
        cnt_app.read_text(encoding="utf-8").replace("`storage.py`", "`graph/storage.py`"),
        encoding="utf-8",
    )
    res_moved = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_moved.is_clean is True
    assert res_moved.drift_detected is False
    assert not any(r.get("rule") == "stale_removed_symbol" for r in res_moved.trivially_covered_files)

    # 2. Negative control: moving StorageEngine into unrelated CNT-OTHER MUST still flag stale_removed_symbol on CNT-APP
    sp.run(["git", "mv", "src/app/graph/storage.py", "src/other/storage.py"], cwd=repo, env=git_env, check=True)
    cmp_storage.write_text(
        cmp_storage.read_text(encoding="utf-8")
        .replace("container: CNT-APP", "container: CNT-OTHER")
        .replace("src/app/graph/storage.py", "src/other/storage.py"),
        encoding="utf-8",
    )
    res_cross_cnt = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    assert res_cross_cnt.drift_detected is True
    assert any(
        r.get("file") == "src/app/storage.py" and r.get("rule") == "stale_removed_symbol"
        for r in res_cross_cnt.trivially_covered_files
    )

    # 3. Graceful fallback when edges lookup raises sqlite3.OperationalError
    class _BrokenIdx:
        def _get_connection(self):
            raise sqlite3.OperationalError("edges missing")

    smap = _SymbolMapCache({"src/app/storage.py": ("class StorageEngine:\n    pass\n", None)})
    assert _filter_sibling_relocated_symbols(
        ["StorageEngine"],
        cf="src/app/storage.py",
        cid="CNT-APP",
        all_comp_mappings=[("src/app/storage.py", "CNT-APP", "eidos/architecture/containers/app.md")],
        smap=smap,
        idx=_BrokenIdx(),
    ) == ["StorageEngine"]


def test_stacked_applied_deltas_superseded_by_later_delta_verified_at_apply_commit(tmp_path: Path):
    """Stacked applied SpecDeltas in a multi-commit range pass when superseded by a later verified delta AND verified at their apply commit, while failing closed on unfulfilled, unguarded, or retroactively tampered deltas."""
    import os
    import subprocess as sp

    from eidos.vcs.snapshot import _find_delta_apply_commit, _resolve_range_commit_order

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    cap_dir = eidos_dir / "domains" / "core" / "capabilities"
    dlt_dir = eidos_dir / "deltas"
    src_app = repo / "src" / "app"
    tests_dir = repo / "tests"
    for d in (cnt_dir, cmp_dir, cap_dir, dlt_dir, src_app, tests_dir):
        d.mkdir(parents=True)

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@e.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@e.com",
    }

    def _git(*args: str) -> str:
        res = sp.run(["git", *args], cwd=repo, env=git_env, check=True, capture_output=True, text=True)
        return res.stdout.strip()

    _git("init", "-b", "main")
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-STACK\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Arch\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Core Domain\n",
        encoding="utf-8",
    )
    cnt_app = cnt_dir / "app.md"
    cnt_app.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/app\n"
        "---\n# App\n",
        encoding="utf-8",
    )
    cmp_mod = cmp_dir / "mod.md"
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nInitial module.\n",
        encoding="utf-8",
    )
    cap_core = cap_dir / "core.md"
    cap_core.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        'version: "1.0.0"\n'
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants: []\n"
        "---\n# Core Capability\n",
        encoding="utf-8",
    )
    inv_id = f"{'INV'}-MOD-RULE"
    (src_app / "old_mod.py").write_text("def run_mod() -> int:\n    return 1\n", encoding="utf-8")
    (tests_dir / "test_mod.py").write_text(
        f"def test_mod_rule():\n    # {inv_id}\n    assert True\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: baseline C0")
    c0 = _git("rev-parse", "HEAD")

    # C1: Apply DLT-2026-001 referencing flat old_mod.py on CMP-MOD + adding a new invariant on CAP-CORE
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nImplements `run_mod` in `old_mod.py`.\n",
        encoding="utf-8",
    )
    cap_core.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        'version: "1.1.0"\n'
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_id}\n"
        '      rule: "CMP-MOD keeps logic in old_mod.py."\n'
        "      test_binding: tests/test_mod.py::test_mod_rule\n"
        "---\n# Core Capability\n",
        encoding="utf-8",
    )
    dlt1 = dlt_dir / "dlt-2026-001-add-old-mod-aaaa.md"
    dlt1.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-ADD-OLD-MOD-AAAA\n"
        'title: "Add old_mod behavior"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Add old_mod rule.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Document old_mod.py.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['old_mod.py']\n"
        "  - operation: modify\n"
        "    target: CAP-CORE\n"
        "    details: Bump CAP-CORE version.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.1.0"\n'
        "  - operation: add\n"
        f"    target: {inv_id}\n"
        "    details: Add test invariant.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        rule: "old_mod.py"\n'
        "---\n# SpecDelta: Add old_mod behavior\n",
        encoding="utf-8",
    )
    (src_app / "old_mod.py").write_text("def run_mod(scale: int = 1) -> int:\n    return scale\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-2026-001")
    c1 = _git("rev-parse", "HEAD")

    # C2: Apply DLT-2026-002 reorganizing old_mod.py -> pkg/mod.py, superseding CMP-MOD and CAP-CORE
    (src_app / "pkg").mkdir()
    _git("mv", "src/app/old_mod.py", "src/app/pkg/mod.py")
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/pkg/mod.py\n"
        "---\n# Mod\n\nImplements `run_mod` in `pkg/mod.py`.\n",
        encoding="utf-8",
    )
    cap_core.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE\n"
        "title: Core Capability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        'version: "1.1.1"\n'
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {inv_id}\n"
        '      rule: "CMP-MOD keeps logic in pkg/mod.py."\n'
        "      test_binding: tests/test_mod.py::test_mod_rule\n"
        "---\n# Core Capability\n",
        encoding="utf-8",
    )
    dlt2 = dlt_dir / "dlt-2026-002-reorg-pkg-bbbb.md"
    dlt2.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002-REORG-PKG-BBBB\n"
        'title: "Reorganize mod into pkg"\n'
        "status: applied\n"
        "intent:\n  kind: enabler\n  motivation: Move into subpackage.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Update CMP-MOD to pkg/mod.py.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['pkg/mod.py']\n"
        "  - operation: modify\n"
        "    target: CAP-CORE\n"
        "    details: Update CAP-CORE invariant rule to pkg/mod.py.\n"
        "    expect:\n"
        "      frontmatter:\n"
        '        version: "1.1.1"\n'
        "      body:\n"
        "        contains: ['Core Capability']\n"
        "---\n# SpecDelta: Reorganize mod into pkg\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "refactor: apply DLT-2026-002")
    c2 = _git("rev-parse", "HEAD")

    # 1. Positive: stacked push C0..C2 passes cleanly because DLT-001 verified at C1 and was superseded by DLT-002 at C2
    res_ok = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2)
    assert res_ok.is_clean is True, res_ok.validation_errors
    assert res_ok.drift_detected is False
    assert res_ok.validation_errors == []

    # 2. Negative (retroactive tampering): editing DLT-001 at C3 after supersession MUST fail closed
    _git("checkout", "-b", "branch-tamper", c2)
    dlt1.write_text(
        dlt1.read_text(encoding="utf-8").replace("old_mod.py", "retroactive_bogus_token"),
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: retroactively tamper DLT-001")
    c3_tamper = _git("rev-parse", "HEAD")
    res_tamper = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c3_tamper)
    assert res_tamper.is_clean is False
    assert res_tamper.drift_detected is True
    assert any("retroactive_bogus_token" in err for err in res_tamper.validation_errors)

    # 3. Negative (unguarded silent revert): mutating CMP-MOD after C1 WITHOUT a superseding delta MUST fail closed
    _git("checkout", "-b", "branch-unguarded", c1)
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nSilently dropped token.\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "chore: silently drop CMP-MOD token")
    c2_revert = _git("rev-parse", "HEAD")
    res_revert = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_revert)
    assert res_revert.is_clean is False
    assert res_revert.drift_detected is True
    assert any("old_mod.py" in err for err in res_revert.validation_errors)

    # 4. Negative (unfulfilled at apply commit): DLT-003 unfulfilled at C1_bad MUST still fail even if DLT-004 touches CMP-MOD later
    _git("checkout", "-b", "branch-unfulfilled", c0)
    dlt_dir.mkdir(parents=True, exist_ok=True)
    dlt3 = dlt_dir / "dlt-2026-003-unfulfilled-cccc.md"
    dlt3.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-003-UNFULFILLED-CCCC\n"
        'title: "Never fulfilled delta"\n'
        "status: applied\n"
        "intent:\n  kind: feature\n  motivation: Unfulfilled test.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Claim never_written_token exists.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['never_written_token']\n"
        "---\n# SpecDelta: Never fulfilled delta\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: commit unfulfilled DLT-003")
    cmp_mod.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-APP\n"
        "source_path: src/app/old_mod.py\n"
        "---\n# Mod\n\nUpdated by valid DLT-004.\n",
        encoding="utf-8",
    )
    dlt4 = dlt_dir / "dlt-2026-004-valid-dddd.md"
    dlt4.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-004-VALID-DDDD\n"
        'title: "Valid later delta"\n'
        "status: applied\n"
        "intent:\n  kind: enabler\n  motivation: Valid update.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-MOD\n"
        "    details: Update CMP-MOD.\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['valid DLT-004']\n"
        "---\n# SpecDelta: Valid later delta\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "refactor: apply valid DLT-004")
    c2_unfulfilled = _git("rev-parse", "HEAD")
    res_unfulfilled = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_unfulfilled)
    assert res_unfulfilled.is_clean is False
    assert res_unfulfilled.drift_detected is True
    assert any("never_written_token" in err for err in res_unfulfilled.validation_errors)

    # 5. Direct helper boundary guards in snapshot.py
    assert _resolve_range_commit_order(repo, "--bad-ref", c2) == ("", {})
    assert _resolve_range_commit_order(repo, c0, "nonexistent_ref_xyz") == ("", {})
    head_sha, order = _resolve_range_commit_order(repo, c0, c2)
    assert head_sha == c2 and len(order) == 2
    assert _find_delta_apply_commit(repo, c0, head_sha, "", order) is None
    assert _find_delta_apply_commit(repo, c0, head_sha, "eidos/deltas/nonexistent.md", order) is None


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


def test_stacked_delta_historical_replay_emits_squash_safety_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Option A: applied SpecDeltas passing only via historical commit replay emit a squash-safety warning."""
    import subprocess
    from types import SimpleNamespace

    from eidos.core.spec.models import ValidationReport
    from eidos.vcs.report import _record_historical_replay_delta_warning, _record_unfulfilled_delta_errors

    # 1. Unit coverage for truncation (>3 items), deduplication, path remapping, and fallback error branch
    vr = ValidationReport()
    head_unres = [
        (i, SimpleNamespace(action="modify", target=f"CMP-T{i}"), f"/tmp/snap/eidos/c{i}.md missing token_{i}")
        for i in range(4)
    ]
    remap = lambda s: s.replace("/tmp/snap/", "")  # noqa: E731
    msg1 = _record_historical_replay_delta_warning(
        vr, "/tmp/snap/eidos/deltas/dlt-1.md", "DLT-1", "abcdef1234567890", head_unres, remap_path=remap
    )
    msg2 = _record_historical_replay_delta_warning(
        vr, "/tmp/snap/eidos/deltas/dlt-1.md", "DLT-1", "abcdef1234567890", head_unres, remap_path=remap
    )
    assert msg1 == msg2
    assert len(vr.warnings) == 1
    assert msg1.startswith("eidos/deltas/dlt-1.md: Applied SpecDelta 'DLT-1' passed only via historical commit replay")
    assert "abcdef123456" in msg1
    assert "(+1 more)" in msg1
    assert "/tmp/snap/" not in msg1
    assert "Squash-merging" in msg1

    _record_unfulfilled_delta_errors(
        vr, "eidos/deltas/dlt-2.md", None, None, "/tmp/snap/eidos/missing.md", remap_path=remap
    )
    assert vr.schema_errors["eidos/deltas/dlt-2.md"] == ["eidos/missing.md"]

    # 2. End-to-end Git test: multi-commit stacked deltas where DLT-2 overwrites DLT-1's body.contains text
    repo = tmp_path / "squash_warn_repo"
    repo.mkdir()
    eidos_dir = repo / "eidos"

    def _git(*args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    _git("init", "-b", "main")
    _git("config", "user.email", "dev@eidos.dev")
    _git("config", "user.name", "Dev")

    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (eidos_dir / "deltas").mkdir(parents=True)
    (repo / "src" / "app").mkdir(parents=True)

    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-APP\ntitle: App\nstatus: active\n"
        "c4_context:\n  actors: []\n  external_systems: []\n---\n# App\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: service\nruntime: Python 3.12\nsource_path: src/app\n---\n# App\n",
        encoding="utf-8",
    )
    cmp_mod = eidos_dir / "architecture" / "components" / "mod.md"
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.0.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nInitial text.\n",
        encoding="utf-8",
    )
    (repo / "src" / "app" / "mod.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "chore: baseline")
    c0 = _git("rev-parse", "HEAD")

    # C1: Apply DLT-1 expecting version 1.1.0 and old_phrase
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.1.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nImplements old_phrase behavior.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-901-first-aaaa.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-901-FIRST-AAAA\ntitle: First change\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Add old_phrase.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n"
        "    details: Add old_phrase and bump version to 1.1.0.\n"
        "    expect:\n      frontmatter:\n        version: '1.1.0'\n"
        "      body:\n        contains:\n          - old_phrase\n"
        "---\n# First change\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-901")
    c1 = _git("rev-parse", "HEAD")

    # C2a (SemVer-only supersession): DLT-2 bumps version to 1.2.0 while preserving old_phrase -> ZERO replay warnings
    _git("checkout", "-b", "semver-only", c1)
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.2.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nImplements old_phrase and new_phrase behavior.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-902-semver-bbbb.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-902-SEMVER-BBBB\ntitle: SemVer bump\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Bump version keeping old_phrase.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n"
        "    details: Bump version to 1.2.0 and add new_phrase.\n"
        "    expect:\n      frontmatter:\n        version: '1.2.0'\n"
        "      body:\n        contains:\n          - new_phrase\n"
        "---\n# SemVer bump\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "feat: apply DLT-902 preserving old_phrase")
    c2_semver = _git("rev-parse", "HEAD")

    res_semver = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_semver)
    assert res_semver.is_clean is True, res_semver.validation_errors
    assert res_semver.validation_warnings == []

    # C2b (Prose rewrite requiring historical replay): DLT-3 drops old_phrase -> passes replay WITH squash-safety warning
    _git("checkout", "-b", "rewrite-branch", c1)
    cmp_mod.write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\nstatus: active\nversion: '1.2.0'\n"
        "container: CNT-APP\nsource_path: src/app/mod.py\n---\n# Mod\n\nImplements rewritten_phrase behavior.\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-903-rewrite-cccc.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-903-REWRITE-CCCC\ntitle: Rewrite wording\nstatus: applied\n"
        "intent:\n  kind: enabler\n  motivation: Reword old_phrase to rewritten_phrase.\n"
        "mutations:\n  - operation: modify\n    target: CMP-MOD\n"
        "    details: Replace old_phrase with rewritten_phrase.\n"
        "    expect:\n      frontmatter:\n        version: '1.2.0'\n"
        "      body:\n        contains:\n          - rewritten_phrase\n"
        "---\n# Rewrite wording\n",
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-m", "refactor: apply DLT-903 rewriting old_phrase")
    c2_rewrite = _git("rev-parse", "HEAD")

    res_replay = detect_drift(repo_root=repo, eidos_dir=eidos_dir, base_ref=c0, head_ref=c2_rewrite)
    assert res_replay.is_clean is True, res_replay.validation_errors
    assert res_replay.drift_detected is False
    assert res_replay.validation_errors == []
    assert len(res_replay.validation_warnings) == 1
    warn_text = res_replay.validation_warnings[0]
    assert "DLT-2026-901-FIRST-AAAA" in warn_text
    assert c1[:12] in warn_text
    assert "[modify CMP-MOD]" in warn_text
    assert "old_phrase" in warn_text
    assert "Squash-merging" in warn_text
    assert "eidos_drift_snap" not in warn_text

    # CLI without --fail-on-warnings exits 0 (advisory); WITH --fail-on-warnings exits 1 pre-merge!
    monkeypatch.chdir(repo)
    cli_ok = runner.invoke(app, ["drift", "--base", c0, "--head", c2_rewrite, "--json"])
    assert cli_ok.exit_code == 0, cli_ok.stdout
    payload_ok = orjson.loads(cli_ok.stdout)
    assert payload_ok["is_clean"] is True
    assert any("DLT-2026-901-FIRST-AAAA" in w for w in payload_ok["validation_warnings"])

    cli_fail = runner.invoke(app, ["drift", "--base", c0, "--head", c2_rewrite, "--fail-on-warnings", "--json"])
    assert cli_fail.exit_code == 1, cli_fail.stdout
    payload_fail = orjson.loads(cli_fail.stdout)
    assert any("Squash-merging" in w for w in payload_fail["validation_warnings"])

    cli_semver_fail_flag = runner.invoke(
        app, ["drift", "--base", c0, "--head", c2_semver, "--fail-on-warnings", "--json"]
    )
    assert cli_semver_fail_flag.exit_code == 0, cli_semver_fail_flag.stdout
