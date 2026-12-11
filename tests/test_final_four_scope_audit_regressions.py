"""Comprehensive regression tests for all 22 verified backend findings from the 4-scope follow-up audit (Scopes A-C)."""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import orjson
import pytest
import yaml
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.context import get_context_slice
from eidos.core.index.context.globs import _expand_single_context_file_pattern
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.lifecycle.design_engine import _resolve_design_entity_ref, build_design_spec
from eidos.core.lifecycle.initializer import _ensure_eidos_gitignore, init_repository
from eidos.core.spec.models import ArchitectureImportBoundariesModel, DeltaMutationModel, FrontmatterModel
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.references import resolve_contained_adoc_ref
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import resolve_workspace_context
from eidos.portal.builder import build_static_portal

_RUNNER = CliRunner()


def _make_symlink(link_path: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        os.symlink(target, link_path, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"Symlink creation unsupported in this environment: {exc}")


def _write_spec(path: Path, frontmatter: dict[str, Any], body: str = "= Spec\n\nBody text.\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False).strip()
    path.write_text(f"---\n{fm_yaml}\n---\n\n{body}", encoding="utf-8")
    return path


def _scaffold_minimal_repo(repo_root: Path) -> Path:
    repo_root.mkdir(parents=True, exist_ok=True)
    eidos_dir = repo_root / "eidos"
    _write_spec(
        eidos_dir / "system.adoc",
        {
            "type": "product/system",
            "id": "SYS-DEMO",
            "title": "Demo System",
            "status": "active",
            "archetypes": ["service"],
        },
        "= Demo System\n\nCore demo overview.\n",
    )
    return eidos_dir


# =============================================================================
# Scope A — Spec Core & Models (A-1 through A-7)
# =============================================================================


class TestScopeASpecCoreRegressions:
    """Regressions for Scope A findings A-1 through A-7."""

    def test_a1_symlinked_eidos_dir_aborts_before_reading_external_adoc_or_creating_cache(self, tmp_path: Path) -> None:
        external = tmp_path / "external_secret"
        _write_spec(
            external / "system.adoc",
            {"type": "product/system", "id": "SYS-EXT", "title": "External", "status": "active"},
        )
        _write_spec(
            external / "domains" / "billing.adoc",
            {"type": "product/domain", "id": "DOM-EXT", "title": "External Billing", "status": "active"},
        )
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        sym_eidos = repo / "eidos"
        _make_symlink(sym_eidos, external, target_is_directory=True)

        report = SpecValidator().validate_directory(sym_eidos)
        assert not report.is_clean
        assert report.documents == []
        assert not (external / ".cache").exists()
        assert any(
            "symlink" in msg.lower() or "symbolic link" in msg.lower()
            for errs in report.schema_errors.values()
            for msg in errs
        )

    def test_a1_symlinked_eidos_dir_with_invalid_config_still_aborts_before_scanning(self, tmp_path: Path) -> None:
        external = tmp_path / "external_with_bad_cfg"
        _write_spec(
            external / "system.adoc",
            {"type": "product/system", "id": "SYS-EXT2", "title": "External 2", "status": "active"},
        )
        (external / "eidos.yaml").write_text("schema_version: 999\nunknown_key: true\n", encoding="utf-8")
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        sym_eidos = repo / "eidos"
        _make_symlink(sym_eidos, external, target_is_directory=True)

        report = SpecValidator().validate_directory(sym_eidos)
        assert not report.is_clean
        assert report.documents == []
        assert not (external / ".cache").exists()

    def test_a1_symlink_loop_root_dir_aborts_cleanly(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        loop_a = repo / "loop_a"
        loop_b = repo / "loop_b"
        _make_symlink(loop_a, loop_b, target_is_directory=True)
        _make_symlink(loop_b, loop_a, target_is_directory=True)

        report = SpecValidator().validate_directory(loop_a)
        assert not report.is_clean
        assert report.documents == []
        assert any(
            "loop" in msg.lower() or "symbolic link" in msg.lower()
            for errs in report.schema_errors.values()
            for msg in errs
        )

    def test_a1_real_eidos_dir_with_symlinked_eidos_yaml_still_validates_docs(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        outside_cfg = tmp_path / "outside.yaml"
        outside_cfg.write_text("schema_version: 1\n", encoding="utf-8")
        _make_symlink(eidos_dir / "eidos.yaml", outside_cfg)

        report = SpecValidator().validate_directory(eidos_dir)
        assert not report.is_clean
        assert len(report.documents) == 1
        assert report.documents[0].doc_id == "SYS-DEMO"

        # Symlinked subdirectory passed directly to validate_directory aborts before scanning external .adoc
        ext_sub = tmp_path / "ext_sub"
        _write_spec(
            ext_sub / "leaked.adoc",
            {
                "type": "product/domain",
                "id": "DOM-LEAK",
                "title": "Leaked",
                "status": "active",
                "classification": "core",
            },
        )
        sym_sub = eidos_dir / "sym_domains"
        _make_symlink(sym_sub, ext_sub, target_is_directory=True)
        sub_report = SpecValidator().validate_directory(sym_sub)
        assert not sub_report.is_clean
        assert sub_report.documents == []

    def test_a2_backslash_traversal_rejected_and_windows_relative_adoc_resolves(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        outside_doc = tmp_path / "outside.adoc"
        _write_spec(
            outside_doc,
            {"type": "product/domain", "id": "DOM-OUT", "title": "Outside", "status": "active"},
        )
        _write_spec(
            eidos_dir / "domains" / "billing.adoc",
            {
                "type": "product/domain",
                "id": "DOM-BILLING",
                "title": "Billing",
                "status": "active",
                "classification": "core",
            },
        )
        _write_spec(
            eidos_dir / "domains" / "win_ok.adoc",
            {
                "type": "product/capability",
                "id": "CAP-WIN-OK",
                "title": "Windows Link OK",
                "status": "active",
                "domain": "domains\\billing.adoc",
            },
        )
        _write_spec(
            eidos_dir / "domains" / "win_escape.adoc",
            {
                "type": "product/capability",
                "id": "CAP-WIN-ESC",
                "title": "Windows Escape",
                "status": "active",
                "domain": "..\\..\\..\\outside.adoc",
            },
        )

        report = SpecValidator().validate_directory(eidos_dir)
        assert any("outside.adoc" in br and "outside repository root" in br.lower() for br in report.broken_references)
        assert not any("billing.adoc" in br for br in report.broken_references)

    def test_a3_missing_adoc_reference_with_whitespace_reported_and_delta_exemptions_respected(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        _write_spec(
            eidos_dir / "domains" / "cap.adoc",
            {
                "type": "product/capability",
                "id": "CAP-SPACE",
                "title": "Whitespace Ref",
                "status": "active",
                "domain": "eidos/domains/missing domain.adoc",
            },
        )
        _write_spec(
            eidos_dir / "deltas" / "dlt-applied.adoc",
            {
                "type": "delta/mutation",
                "id": "DLT-2026-001",
                "title": "Applied Delta",
                "status": "applied",
                "intent": {"summary": "Historical applied change."},
                "mutations": [
                    {
                        "operation": "modify",
                        "target": "eidos/domains/historical gone.adoc",
                        "title": "Historical gone",
                    }
                ],
            },
        )
        _write_spec(
            eidos_dir / "deltas" / "dlt-add.adoc",
            {
                "type": "delta/mutation",
                "id": "DLT-2026-002",
                "title": "Planned Add Delta",
                "status": "planned",
                "intent": {"summary": "Planned addition."},
                "mutations": [
                    {
                        "operation": "add",
                        "target": "eidos/domains/future domain.adoc",
                        "title": "Future domain",
                    }
                ],
            },
        )

        report = SpecValidator().validate_directory(eidos_dir)
        assert any("missing domain.adoc" in br for br in report.broken_references)
        assert not any("historical gone.adoc" in br for br in report.broken_references)
        assert not any("future domain.adoc" in br for br in report.broken_references)

    def test_a4_design_validation_normalizes_backslashes_for_parent_manifest_and_screens(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        base_dir = eidos_dir / "design" / "systems" / "base"
        (base_dir / "tokens").mkdir(parents=True)
        (base_dir / "tokens" / "tokens.json").write_text(
            orjson.dumps({"color": {"brand": {"$value": "#111", "$type": "color"}}}).decode("utf-8"),
            encoding="utf-8",
        )
        _write_spec(
            base_dir / "system.adoc",
            {
                "type": "design/system",
                "id": "DS-BASE",
                "title": "Base DS",
                "status": "active",
                "tokens": {"spec_format": "w3c_design_tokens", "manifest": "tokens\\tokens.json"},
            },
        )
        child_dir = eidos_dir / "design" / "systems" / "child"
        child_dir.mkdir(parents=True)
        (child_dir / "tokens.json").write_text(
            orjson.dumps({"color": {"accent": {"$value": "#222", "$type": "color"}}}).decode("utf-8"),
            encoding="utf-8",
        )
        _write_spec(
            child_dir / "system.adoc",
            {
                "type": "design/system",
                "id": "DS-CHILD",
                "title": "Child DS",
                "status": "active",
                "extends": "..\\base\\system.adoc",
                "tokens": {"spec_format": "w3c_design_tokens", "manifest": "tokens.json"},
            },
        )
        client_dir = eidos_dir / "design" / "clients" / "web"
        _write_spec(
            client_dir / "screens" / "home.adoc",
            {
                "type": "design/screen",
                "id": "SCR-HOME",
                "title": "Home Screen",
                "status": "active",
                "route": "/home",
            },
        )
        _write_spec(
            client_dir / "client.adoc",
            {
                "type": "design/client",
                "id": "CLT-WEB",
                "title": "Web Client",
                "status": "active",
                "platform": "web",
                "design_system": "DS-CHILD",
                "screens": ["screens\\home.adoc"],
            },
        )

        report = SpecValidator().validate_directory(eidos_dir)
        assert report.is_clean, (
            f"Expected clean report, got schema={report.schema_errors} broken={report.broken_references}"
        )

        # Cyclic `extends` using backslashes must be detected as circular inheritance
        cyc_repo = tmp_path / "cyc_repo"
        (cyc_repo / ".git").mkdir(parents=True)
        cyc_eidos = _scaffold_minimal_repo(cyc_repo)
        for slug, ds_id, target_rel in (
            ("alpha", "DS-ALPHA", "..\\beta\\system.adoc"),
            ("beta", "DS-BETA", "..\\alpha\\system.adoc"),
        ):
            ds_dir = cyc_eidos / "design" / "systems" / slug
            ds_dir.mkdir(parents=True)
            (ds_dir / "tokens.json").write_text(
                orjson.dumps({"color": {"c": {"$value": "#111", "$type": "color"}}}).decode("utf-8"),
                encoding="utf-8",
            )
            _write_spec(
                ds_dir / "system.adoc",
                {
                    "type": "design/system",
                    "id": ds_id,
                    "title": ds_id,
                    "status": "active",
                    "extends": target_rel,
                    "tokens": {"spec_format": "w3c_design_tokens", "manifest": "tokens.json"},
                },
            )
        cyc_report = SpecValidator().validate_directory(cyc_eidos)
        assert any("Circular design system inheritance" in msg for msg in cyc_report.broken_references), (
            cyc_report.broken_references
        )

    def test_a5_subdirectory_validation_with_workspace_does_not_prune_other_cache_rows(self, tmp_path: Path) -> None:
        from eidos.core.index.graph.storage import load_spec_validation_cache

        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        _write_spec(
            eidos_dir / "domains" / "billing.adoc",
            {
                "type": "product/domain",
                "id": "DOM-BILLING",
                "title": "Billing",
                "status": "active",
                "classification": "core",
            },
        )
        validator = SpecValidator()
        full_report = validator.validate_directory(eidos_dir)
        assert full_report.is_clean

        db_path = eidos_dir / ".cache" / "index.db"
        before_rows = load_spec_validation_cache(db_path)
        assert len(before_rows) >= 2

        ws = resolve_workspace_context(eidos_dir=eidos_dir)
        sub_report = validator.validate_directory(eidos_dir / "domains", workspace=ws)
        assert sub_report.is_clean

        after_rows = load_spec_validation_cache(db_path)
        assert set(before_rows.keys()).issubset(set(after_rows.keys()))

    def test_a6_uppercase_adoc_suffix_still_enforces_placement_rules(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        # All three fixtures are schema-valid except for directory placement, asserting exact placement violations
        _write_spec(
            eidos_dir / "domains" / "misplaced_component.ADOC",
            {
                "type": "tech/component",
                "id": "CMP-BAD-LOC",
                "title": "Misplaced Component",
                "status": "active",
                "container": "CNT-DEMO",
            },
        )
        _write_spec(
            eidos_dir / "domains" / "misplaced_screen.ADOC",
            {
                "type": "design/screen",
                "id": "SCR-BAD-LOC",
                "title": "Misplaced Screen",
                "status": "active",
                "route": "/bad",
            },
        )
        _write_spec(
            eidos_dir / "domains" / "misplaced_memory.ADOC",
            {
                "type": "agent/memory",
                "id": "MEM-BAD-LOC",
                "title": "Misplaced Memory",
                "status": "active",
                "category": "pitfall",
                "summary": "A misplaced team memory.",
                "verified_at": "2026-01-01",
            },
        )

        validator = SpecValidator()
        comp_doc = parse_spec_file(eidos_dir / "domains" / "misplaced_component.ADOC")
        scr_doc = parse_spec_file(eidos_dir / "domains" / "misplaced_screen.ADOC")
        mem_doc = parse_spec_file(eidos_dir / "domains" / "misplaced_memory.ADOC")
        validator.validate_document(comp_doc, root_dir=eidos_dir)
        validator.validate_document(scr_doc, root_dir=eidos_dir)
        validator.validate_document(mem_doc, root_dir=eidos_dir)
        assert any("architecture/components/" in e for e in comp_doc.errors), comp_doc.errors
        assert any("design/clients/<client>/screens/" in e for e in scr_doc.errors), scr_doc.errors
        assert any("eidos/memory/" in e for e in mem_doc.errors), mem_doc.errors

    def test_a7_non_string_yaml_keys_preserved_without_collapsing_frontmatter_model(self, tmp_path: Path) -> None:
        doc_path = tmp_path / "non_str_keys.adoc"
        doc_path.write_text(
            "---\n"
            "type: product/domain\n"
            "id: DOM-KEYS\n"
            "title: Numeric Keys Domain\n"
            "status: active\n"
            "200: ok_status\n"
            "true: bool_key\n"
            "null: null_key\n"
            "---\n\n= Numeric Keys Domain\n",
            encoding="utf-8",
        )
        parsed = parse_spec_file(doc_path)
        assert parsed.doc_type == "product/domain"
        assert parsed.doc_id == "DOM-KEYS"
        assert parsed.model.type == "product/domain"
        assert parsed.model.id == "DOM-KEYS"

        # Existing string keys must not be overwritten by coerced non-string keys
        fm_model = FrontmatterModel.model_validate(
            {"type": "product/domain", "id": "DOM-X", "200": "kept", 200: "ignored"}
        )
        assert fm_model.type == "product/domain"
        assert getattr(fm_model, "200", None) == "kept"

        mut_model = DeltaMutationModel.model_validate(
            {"operation": "modify", "target": "CMP-X", "expect": {200: "status_ok", None: "none_val"}}
        )
        assert mut_model.expect["200"] == "status_ok"
        assert mut_model.expect[""] == "none_val"


# =============================================================================
# Scope B — Index, Lifecycle & Context (B-1 through B-5)
# =============================================================================


class TestScopeBIndexLifecycleRegressions:
    """Regressions for Scope B findings B-1 through B-5."""

    @pytest.mark.parametrize("bad_name", ["", ".", "..", "../evil", "a/b", "a\\b", "bad\x00name"])
    def test_b1_init_repository_rejects_unsafe_eidos_dir_name(self, tmp_path: Path, bad_name: str) -> None:
        with pytest.raises(ValueError, match="Invalid specifications directory name"):
            init_repository(tmp_path / "proj", eidos_dir_name=bad_name)

    def test_b1_init_repository_rejects_symlink_targets_and_prunes_walk_symlinks(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()

        # 1. Symlinked project_dir
        sym_proj = tmp_path / "sym_proj"
        _make_symlink(sym_proj, outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symbolic link"):
            init_repository(sym_proj)

        # 2. Non-directory project_dir
        file_proj = tmp_path / "file_proj"
        file_proj.write_text("not a dir", encoding="utf-8")
        with pytest.raises(ValueError, match="not a directory"):
            init_repository(file_proj)

        # 3. Symlinked repo_root when explicit eidos/ path is passed
        sym_repo = tmp_path / "sym_repo"
        _make_symlink(sym_repo, outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symbolic link"):
            init_repository(sym_repo / "eidos")

        # 4. File at eidos_dir
        repo_file_eidos = tmp_path / "repo_file_eidos"
        repo_file_eidos.mkdir()
        (repo_file_eidos / "eidos").write_text("file", encoding="utf-8")
        with pytest.raises(ValueError, match="not a directory"):
            init_repository(repo_file_eidos)

        # 5. Symlinked skeleton subdirectory fails BEFORE creating any files
        repo_sym_sub = tmp_path / "repo_sym_sub"
        (repo_sym_sub / "eidos").mkdir(parents=True)
        _make_symlink(repo_sym_sub / "eidos" / "domains", outside, target_is_directory=True)
        with pytest.raises(ValueError):
            init_repository(repo_sym_sub, force=True)
        assert not (outside / ".gitkeep").exists()
        assert not (repo_sym_sub / "eidos" / "system.adoc").exists()

        # 6. Symlinked CI workflow fails before writing to outside target
        repo_sym_ci = tmp_path / "repo_sym_ci"
        repo_sym_ci.mkdir()
        outside_ci = tmp_path / "outside_ci.yml"
        outside_ci.write_text("original", encoding="utf-8")
        (repo_sym_ci / ".github" / "workflows").mkdir(parents=True)
        _make_symlink(repo_sym_ci / ".github" / "workflows" / "eidos-drift.yml", outside_ci)
        with pytest.raises(ValueError):
            init_repository(repo_sym_ci, ci="github", force=True)
        assert outside_ci.read_text(encoding="utf-8") == "original"

        # 7. Extra symlinked empty dir inside eidos/ is pruned during os.walk (never receives .gitkeep outside)
        ext_empty = tmp_path / "ext_empty"
        ext_empty.mkdir()
        repo_walk = tmp_path / "repo_walk"
        (repo_walk / "eidos" / "custom_empty").mkdir(parents=True)
        _make_symlink(repo_walk / "eidos" / "extra_link", ext_empty, target_is_directory=True)
        ok, _msg, _files = init_repository(repo_walk, title="Walk Safe", force=True)
        assert ok
        assert (repo_walk / "eidos" / "custom_empty" / ".gitkeep").is_file()
        assert not (ext_empty / ".gitkeep").exists()

        # 8. _ensure_eidos_gitignore rejects symlinked eidos_dir and appends .cache/ safely
        sym_ed = tmp_path / "sym_ed"
        _make_symlink(sym_ed, outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            _ensure_eidos_gitignore(sym_ed)

        real_ed = tmp_path / "real_ed"
        real_ed.mkdir()
        (real_ed / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
        _ensure_eidos_gitignore(real_ed)
        assert ".cache/" in (real_ed / ".gitignore").read_text(encoding="utf-8")

        # 9. Clean init with title=None and ci="github" creates empty system.adoc and CI workflow atomically
        clean_ci_repo = tmp_path / "clean_ci_repo"
        clean_ci_repo.mkdir()
        ok_ci, _msg_ci, files_ci = init_repository(clean_ci_repo, title=None, ci="github")
        assert ok_ci
        assert (clean_ci_repo / "eidos" / "system.adoc").read_bytes() == b""
        assert (clean_ci_repo / ".github" / "workflows" / "eidos-drift.yml").is_file()
        assert any(p.name == "eidos-drift.yml" for p in files_ci)

    def test_b2_get_context_slice_loads_config_from_resolved_index_not_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        other_cwd = tmp_path / "other_cwd"
        other_cwd.mkdir()
        (other_cwd / "eidos").mkdir()
        (other_cwd / "eidos" / "eidos.yaml").write_text(
            "version: 1\ncontext:\n  default_tier: deep\n", encoding="utf-8"
        )

        target_repo = tmp_path / "target_repo"
        (target_repo / ".git").mkdir(parents=True)
        target_eidos = _scaffold_minimal_repo(target_repo)
        (target_eidos / "eidos.yaml").write_text("version: 1\ncontext:\n  default_tier: anchor\n", encoding="utf-8")
        (target_repo / "src").mkdir()
        (target_repo / "src" / "app.py").write_text("def hello() -> int:\n    return 1\n", encoding="utf-8")

        monkeypatch.chdir(other_cwd)
        ctx = get_context_slice(files=["src/app.py"], eidos_dir=target_eidos, repo_root=None)
        assert ctx.tier == "anchor"

    def test_b3_graph_index_close_clears_debounce_and_reopens_cleanly_within_50ms(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        idx = ArchitecturalIndex(eidos_dir=eidos_dir, repo_root=repo)
        idx._ensure_synced()
        assert idx._last_synced_check > 0.0

        # Close immediately and verify _last_synced_check is reset and subsequent sync works within 50ms
        idx.close()
        assert idx._last_synced_check == 0.0
        idx._ensure_synced()
        assert not idx._closed
        assert any(e["id"] == "SYS-DEMO" for e in idx.get_entities())

        # Simulate external DB file replacement (different inode) within the 50ms debounce window (POSIX allows unlinking open DB)
        if sys.platform != "win32":
            db_path = eidos_dir / ".cache" / "index.db"
            assert db_path.exists()
            idx._ensure_synced()
            # unlink + recreate DB file while _last_synced_check is fresh (< 50ms ago)
            backup = tmp_path / "backup.db"
            backup.write_bytes(db_path.read_bytes())
            db_path.unlink()
            db_path.write_bytes(backup.read_bytes())
            idx._ensure_synced()
            assert any(e["id"] == "SYS-DEMO" for e in idx.get_entities())
        idx.close()

    def test_b4_context_glob_rejects_glob_dotdot_and_resolves_symlinked_static_prefix(self, tmp_path: Path) -> None:
        real_root = tmp_path / "real_workspace"
        (real_root / "src").mkdir(parents=True)
        (real_root / "src" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "secret.py").write_text("SECRET = True\n", encoding="utf-8")

        resolved_root = real_root.resolve()
        # Reject `<glob>/..` traversal before normpath collapses it
        assert (
            _expand_single_context_file_pattern(
                resolved_root, None, f"{resolved_root.as_posix()}/*/../secret.py", existing_only=True
            )
            == []
        )
        assert (
            _expand_single_context_file_pattern(resolved_root, None, "C:/repo/*/../secret.py", existing_only=True) == []
        )

        # Safe non-glob `..` inside repo still resolves cleanly
        (real_root / "src" / "sub").mkdir(parents=True, exist_ok=True)
        assert _expand_single_context_file_pattern(
            resolved_root, None, f"{resolved_root.as_posix()}/src/sub/../*.py", existing_only=True
        ) == ["src/alpha.py"]

        # Symlinked static prefix (analogous to macOS /tmp -> /private/tmp) matches files inside resolved_root
        alias_root = tmp_path / "alias_workspace"
        _make_symlink(alias_root, real_root, target_is_directory=True)
        matches = _expand_single_context_file_pattern(
            resolved_root, None, f"{alias_root.as_posix()}/src/*.py", existing_only=True
        )
        assert matches == ["src/alpha.py"]

    def test_b5_design_engine_rejects_symlink_loops_and_symlinked_destinations(self, tmp_path: Path) -> None:
        # 1. Symlink loop on eidos_dir raises ValueError (not RuntimeError/OSError)
        loop_a = tmp_path / "loop_a"
        loop_b = tmp_path / "loop_b"
        _make_symlink(loop_a, loop_b, target_is_directory=True)
        _make_symlink(loop_b, loop_a, target_is_directory=True)
        with pytest.raises(ValueError, match=r"cannot be resolved|symlink"):
            build_design_spec(
                "design-system",
                eidos_dir=loop_a,
                doc_id="DS-ALPHA",
                slug="ds-alpha",
                title="Alpha",
                heading="Alpha",
            )
        with pytest.raises(ValueError, match=r"cannot be resolved|symlink"):
            _resolve_design_entity_ref("systems/core/system.adoc", "DS-", "system.adoc", loop_a)

        # 2. Symlinked design system destination or tokens.json fails without writing outside
        repo = tmp_path / "repo"
        eidos_dir = _scaffold_minimal_repo(repo)
        outside = tmp_path / "outside_tokens_dir"
        outside.mkdir()
        (eidos_dir / "design" / "systems").mkdir(parents=True)
        _make_symlink(eidos_dir / "design" / "systems" / "alpha", outside, target_is_directory=True)
        with pytest.raises(ValueError):
            build_design_spec(
                "design-system",
                eidos_dir=eidos_dir,
                doc_id="DS-ALPHA",
                slug="ds-alpha",
                title="Alpha",
                heading="Alpha",
            )
        assert not (outside / "tokens.json").exists()

        # 3. Symlinked tokens.json inside real system dir
        beta_dir = eidos_dir / "design" / "systems" / "beta"
        beta_dir.mkdir(parents=True)
        outside_tok = tmp_path / "outside_tokens.json"
        outside_tok.write_text('{"keep": true}', encoding="utf-8")
        _make_symlink(beta_dir / "tokens.json", outside_tok)
        with pytest.raises(ValueError):
            build_design_spec(
                "design-system",
                eidos_dir=eidos_dir,
                doc_id="DS-BETA",
                slug="ds-beta",
                title="Beta",
                heading="Beta",
            )
        assert outside_tok.read_text(encoding="utf-8") == '{"keep": true}'

        # 4. Clean build_design_spec still succeeds and creates tokens.json atomically
        dest_dir, dest_file, fm, _body = build_design_spec(
            "design-system",
            eidos_dir=eidos_dir,
            doc_id="DS-GAMMA",
            slug="ds-gamma",
            title="Gamma",
            heading="Gamma",
        )
        assert dest_file == dest_dir / "system.adoc"
        assert (dest_dir / "tokens.json").is_file()
        assert fm["id"] == "DS-GAMMA"


# =============================================================================
# Scope C — CLI, Portal Builder & Hatch Build (C-1 through C-10)
# =============================================================================


class TestScopeCCLIPortalBuildRegressions:
    """Regressions for Scope C findings C-1 through C-10."""

    def test_c1_c9_portal_commands_reject_ancestor_symlink_eidos_and_catch_builder_errors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 1. Ancestor symlinked eidos/ rejected when invoked on a subdirectory
        outside_eidos = tmp_path / "outside_eidos"
        _write_spec(
            outside_eidos / "system.adoc",
            {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"},
        )
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "src").mkdir()
        _make_symlink(repo / "eidos", outside_eidos, target_is_directory=True)
        out_site = tmp_path / "site_bad"

        res_anc = _RUNNER.invoke(app, ["portal", "build", "-p", str(repo / "src"), "-o", str(out_site)])
        assert res_anc.exit_code != 0
        assert not out_site.exists()

        # 1b. Ancestor empty/markerless symlinked eidos/ (not pre-resolved by resolve_cli_eidos_dir) rejected in _resolve_safe_portal_roots
        empty_ext = tmp_path / "empty_ext"
        empty_ext.mkdir()
        repo_anc2 = tmp_path / "repo_anc2"
        (repo_anc2 / ".git").mkdir(parents=True)
        (repo_anc2 / "src" / "pkg").mkdir(parents=True)
        _make_symlink(repo_anc2 / "eidos", empty_ext, target_is_directory=True)
        res_anc2 = _RUNNER.invoke(app, ["portal", "build", "-p", str(repo_anc2 / "src" / "pkg"), "-o", str(out_site)])
        assert res_anc2.exit_code != 0
        assert not out_site.exists()

        # 1c. Subdirectory inside a real eidos/ discovers ancestor eidos/ cleanly via _resolve_safe_portal_roots
        sub_repo = tmp_path / "sub_repo"
        (sub_repo / ".git").mkdir(parents=True)
        sub_eidos = _scaffold_minimal_repo(sub_repo)
        (sub_eidos / "domains").mkdir(parents=True)
        out_sub = tmp_path / "site_sub"
        res_sub = _RUNNER.invoke(
            app, ["portal", "build", "-p", str(sub_eidos / "domains"), "-o", str(out_sub), "--single-file"]
        )
        assert res_sub.exit_code == 0, res_sub.output
        assert (out_sub / "index.html").is_file()

        # 1d. Subdirectory in a repo with NO eidos/ hits repo boundary cleanly without false crash
        no_eidos_repo = tmp_path / "no_eidos_repo"
        (no_eidos_repo / ".git").mkdir(parents=True)
        (no_eidos_repo / "sub").mkdir()
        out_no_eidos = tmp_path / "site_no_eidos"
        res_no_eidos = _RUNNER.invoke(
            app, ["portal", "build", "-p", str(no_eidos_repo / "sub"), "-o", str(out_no_eidos), "--single-file"]
        )
        assert res_no_eidos.exit_code == 0, res_no_eidos.output

        # 2. Symlink loop and missing / non-directory targets fail cleanly
        loop_a = tmp_path / "p_loop_a"
        loop_b = tmp_path / "p_loop_b"
        _make_symlink(loop_a, loop_b, target_is_directory=True)
        _make_symlink(loop_b, loop_a, target_is_directory=True)
        res_loop = _RUNNER.invoke(app, ["portal", "build", "-p", str(loop_a), "-o", str(tmp_path / "s_loop")])
        assert res_loop.exit_code != 0

        res_missing = _RUNNER.invoke(app, ["portal", "build", "-p", str(tmp_path / "no_such_dir")])
        assert res_missing.exit_code != 0

        not_a_dir = tmp_path / "plain_file"
        not_a_dir.write_text("x", encoding="utf-8")
        res_file = _RUNNER.invoke(app, ["portal", "build", "-p", str(not_a_dir)])
        assert res_file.exit_code != 0

        # 3. Symlinked --out fails cleanly via fail_cli (no unhandled traceback)
        good_repo = tmp_path / "good_repo"
        (good_repo / ".git").mkdir(parents=True)
        good_eidos = _scaffold_minimal_repo(good_repo)
        ext_out = tmp_path / "ext_out"
        ext_out.mkdir()
        sym_out = tmp_path / "sym_out"
        _make_symlink(sym_out, ext_out, target_is_directory=True)
        res_sym_out = _RUNNER.invoke(app, ["portal", "build", "-p", str(good_eidos), "-o", str(sym_out)])
        assert res_sym_out.exit_code != 0
        assert res_sym_out.exception is None or isinstance(res_sym_out.exception, SystemExit)
        assert not (ext_out / "index.html").exists()

        # 4. Non-git project under benign symlinked mount succeeds for portal build and serve
        real_mount = tmp_path / "real_mount"
        proj_under_mount = real_mount / "nongit_proj"
        _scaffold_minimal_repo(proj_under_mount)
        link_mount = tmp_path / "link_mount"
        _make_symlink(link_mount, real_mount, target_is_directory=True)
        out_ok = tmp_path / "site_ok"
        res_ok = _RUNNER.invoke(
            app,
            ["portal", "build", "-p", str(link_mount / "nongit_proj" / "eidos"), "-o", str(out_ok), "--single-file"],
        )
        assert res_ok.exit_code == 0, res_ok.output
        assert (out_ok / "index.html").is_file()

        # 5. portal serve wires _resolve_safe_portal_roots and config resolution cleanly
        captured: dict[str, Any] = {}
        monkeypatch.setattr(
            "eidos.cli.portal_commands.run_portal_server",
            lambda **kwargs: captured.update(kwargs),
        )
        res_serve = _RUNNER.invoke(app, ["portal", "serve", "-p", str(good_eidos)])
        assert res_serve.exit_code == 0, res_serve.output
        assert captured["eidos_dir"] == good_eidos.resolve()

    def test_c2_build_static_portal_rejects_symlinks_with_zero_partial_writes(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        outside = tmp_path / "outside_dir"
        outside.mkdir()
        outside_file = tmp_path / "outside.txt"
        outside_file.write_text("KEEP", encoding="utf-8")

        # 1. Symlinked output_dir
        sym_out = tmp_path / "sym_out"
        _make_symlink(sym_out, outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symbolic link"):
            build_static_portal(eidos_dir, sym_out)

        # 2. Non-directory output_dir
        file_out = tmp_path / "file_out"
        file_out.write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="not a directory"):
            build_static_portal(eidos_dir, file_out)

        # 3. Symlinked assets/ inside output_dir aborts BEFORE writing data.json
        out_sym_assets = tmp_path / "out_sym_assets"
        out_sym_assets.mkdir()
        _make_symlink(out_sym_assets / "assets", outside, target_is_directory=True)
        with pytest.raises(ValueError):
            build_static_portal(eidos_dir, out_sym_assets, single_file=False)
        assert not (out_sym_assets / "data.json").exists()

        # 4. Symlinked index.html inside output_dir aborts BEFORE touching external target or writing data.json
        out_sym_idx = tmp_path / "out_sym_idx"
        out_sym_idx.mkdir()
        _make_symlink(out_sym_idx / "index.html", outside_file)
        with pytest.raises(ValueError):
            build_static_portal(eidos_dir, out_sym_idx, single_file=True)
        assert outside_file.read_text(encoding="utf-8") == "KEEP"
        assert not (out_sym_idx / "data.json").exists()

        # 5. Clean chunked build succeeds atomically
        out_clean = tmp_path / "out_clean"
        built = build_static_portal(eidos_dir, out_clean, single_file=False)
        assert built == out_clean.resolve()
        assert (out_clean / "index.html").is_file()
        assert (out_clean / "data.json").is_file()
        assert (out_clean / "favicon.svg").is_file()
        assert (out_clean / "assets").is_dir()
        assert (out_clean / "specs").is_dir()

    def test_c3_c8_context_cli_rejects_symlink_eidos_and_uses_subproject_config_roots(self, tmp_path: Path) -> None:
        outside_eidos = tmp_path / "outside_eidos"
        _write_spec(
            outside_eidos / "system.adoc",
            {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"},
        )
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        _make_symlink(repo / "eidos", outside_eidos, target_is_directory=True)

        res_sym = _RUNNER.invoke(app, ["context", "-p", str(repo / "eidos"), "--json"])
        assert res_sym.exit_code != 0

        # Subproject config loaded properly via _resolve_cli_config_roots
        mono = tmp_path / "mono"
        (mono / ".git").mkdir(parents=True)
        sub = mono / "services" / "api"
        sub_eidos = _scaffold_minimal_repo(sub)
        (sub_eidos / "eidos.yaml").write_text("version: 1\ncontext:\n  default_tier: anchor\n", encoding="utf-8")
        (sub / "src").mkdir()
        (sub / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
        res_ctx = _RUNNER.invoke(app, ["context", "-p", str(sub_eidos), "-f", str(sub / "src" / "main.py"), "--json"])
        assert res_ctx.exit_code == 0, res_ctx.output
        payload = orjson.loads(res_ctx.output)
        assert payload["tier"] == "anchor"

    def test_c4_c6_init_cli_does_not_double_strip_eidos_and_handles_symlink_loop(self, tmp_path: Path) -> None:
        # 1. `eidos init <repo>/eidos` must initialize `<repo>/eidos` (NOT `<repo>.parent/eidos`)
        target_repo = tmp_path / "my_service"
        target_repo.mkdir()
        res_init = _RUNNER.invoke(app, ["init", str(target_repo / "eidos"), "--title", "My Service"])
        assert res_init.exit_code == 0, res_init.output
        assert (target_repo / "eidos" / "system.adoc").is_file()
        assert not (tmp_path / "eidos").exists()

        # 2. Symlink loop fails cleanly without raw traceback
        loop_a = tmp_path / "init_loop_a"
        loop_b = tmp_path / "init_loop_b"
        _make_symlink(loop_a, loop_b, target_is_directory=True)
        _make_symlink(loop_b, loop_a, target_is_directory=True)
        res_loop = _RUNNER.invoke(app, ["init", str(loop_a)])
        assert res_loop.exit_code != 0
        assert res_loop.exception is None or isinstance(res_loop.exception, SystemExit)

    def test_c7_config_show_uses_cli_config_roots_and_rejects_symlink_config(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        (eidos_dir / "eidos.yaml").write_text("version: 1\ncontext:\n  default_tier: anchor\n", encoding="utf-8")
        res_ok = _RUNNER.invoke(app, ["config", "show", "-p", str(eidos_dir), "--json"])
        assert res_ok.exit_code == 0, res_ok.output
        data = orjson.loads(res_ok.output)
        assert data["status"] == "loaded"
        assert data["config"]["context"]["default_tier"] == "anchor"

        # Symlinked eidos.yaml fails closed
        ext_cfg = tmp_path / "ext_cfg.yaml"
        ext_cfg.write_text("version: 1\n", encoding="utf-8")
        (eidos_dir / "eidos.yaml").unlink()
        _make_symlink(eidos_dir / "eidos.yaml", ext_cfg)
        res_sym = _RUNNER.invoke(app, ["config", "show", "-p", str(eidos_dir), "--json"])
        assert res_sym.exit_code != 0

    def test_c5_c10_hatch_build_hook_passes_explicit_root_paths_and_resolved_pnpm(self, tmp_path: Path) -> None:
        hook_path = (
            Path(__file__).resolve().parents[1] / "src" / "eidos" / "portal" / "frontend" / "scripts" / "hatch_build.py"
        )
        spec = importlib.util.spec_from_file_location("test_hatch_build_mod", hook_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Case 1: dist/index.html present -> passes explicit --dist, --favicon, --assets-dir rooted in self.root
        root1 = tmp_path / "build_root_1"
        fe1 = root1 / "src" / "eidos" / "portal" / "frontend"
        (fe1 / "dist").mkdir(parents=True)
        (fe1 / "public").mkdir(parents=True)
        (fe1 / "scripts").mkdir(parents=True)
        (fe1 / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
        (fe1 / "public" / "favicon.svg").write_text("<svg/>", encoding="utf-8")
        (fe1 / "scripts" / "build_assets.py").write_text("# stub\n", encoding="utf-8")
        assets1 = root1 / "assets" / "portal"

        calls1: list[tuple[list[str], str]] = []

        def _fake_run_1(cmd: list[str], *, cwd: str, check: bool) -> subprocess.CompletedProcess[str]:
            calls1.append((cmd, cwd))
            assets1.mkdir(parents=True, exist_ok=True)
            (assets1 / "bundle.html.gz").write_bytes(b"gz")
            (assets1 / "favicon.svg").write_text("<svg/>", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        hook1 = mod.PortalAssetsBuildHook()
        hook1.root = str(root1)
        with patch.object(mod.subprocess, "run", side_effect=_fake_run_1):
            hook1.initialize("1.0.0", {})

        assert len(calls1) == 1
        cmd1, cwd1 = calls1[0]
        assert cmd1[0] == sys.executable
        assert "--dist" in cmd1 and str(fe1 / "dist" / "index.html") in cmd1
        assert "--favicon" in cmd1 and str(fe1 / "public" / "favicon.svg") in cmd1
        assert "--assets-dir" in cmd1 and str(assets1) in cmd1
        assert cwd1 == str(root1)

        # Case 2: bundle missing, dist missing -> uses resolved shutil.which("pnpm") for `pnpm build`, then _sync_assets()
        root2 = tmp_path / "build_root_2"
        fe2 = root2 / "src" / "eidos" / "portal" / "frontend"
        (fe2 / "public").mkdir(parents=True)
        (fe2 / "scripts").mkdir(parents=True)
        (fe2 / "public" / "favicon.svg").write_text("<svg/>", encoding="utf-8")
        (fe2 / "scripts" / "build_assets.py").write_text("# stub\n", encoding="utf-8")
        assets2 = root2 / "assets" / "portal"

        calls2: list[tuple[list[str], str]] = []

        def _fake_run_2(cmd: list[str], *, cwd: str, check: bool) -> subprocess.CompletedProcess[str]:
            calls2.append((cmd, cwd))
            if cmd[0] == "C:\\tools\\pnpm.CMD":
                (fe2 / "dist").mkdir(parents=True, exist_ok=True)
                (fe2 / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
            else:
                assets2.mkdir(parents=True, exist_ok=True)
                (assets2 / "bundle.html.gz").write_bytes(b"gz")
                (assets2 / "favicon.svg").write_text("<svg/>", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        hook2 = mod.PortalAssetsBuildHook()
        hook2.root = str(root2)
        with (
            patch.object(mod.shutil, "which", return_value="C:\\tools\\pnpm.CMD"),
            patch.object(mod.subprocess, "run", side_effect=_fake_run_2),
        ):
            hook2.initialize("1.0.0", {})

        assert len(calls2) == 2
        assert calls2[0][0] == ["C:\\tools\\pnpm.CMD", "build"]
        assert calls2[0][1] == str(fe2)
        assert calls2[1][0][0] == sys.executable
        assert "--assets-dir" in calls2[1][0] and str(assets2) in calls2[1][0]


# =============================================================================
# Adversarial Diff Review Follow-Up Regressions (Commit 41553b3 Findings)
# =============================================================================


class TestReview41553b3FollowUpRegressions:
    """Regressions for all backend findings uncovered during adversarial review of commit 41553b3."""

    def test_ra1_ra2_ra3_ra4_validator_containment_edge_cases(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # RA-1: Relative path and explicit workspace on a valid symlinked git repo root must PASS
        real_repo = tmp_path / "real_repo"
        (real_repo / ".git").mkdir(parents=True)
        _scaffold_minimal_repo(real_repo)
        sym_repo = tmp_path / "sym_repo"
        _make_symlink(sym_repo, real_repo, target_is_directory=True)

        monkeypatch.chdir(tmp_path)
        rel_report = SpecValidator().validate_directory(Path("sym_repo"))
        assert rel_report.is_clean, rel_report.schema_errors
        assert len(rel_report.documents) == 1

        ws_sym = resolve_workspace_context(start_dir=sym_repo)
        ws_report = SpecValidator().validate_directory(sym_repo, workspace=ws_sym)
        assert ws_report.is_clean, ws_report.schema_errors
        assert len(ws_report.documents) == 1

        # RA-2: Non-git symlinked subdirectory and nested symlink ancestor inside eidos/ fail closed
        external = tmp_path / "ext_nongit"
        _write_spec(
            external / "sub" / "leaked.adoc",
            {
                "type": "product/domain",
                "id": "DOM-LEAK",
                "title": "Leaked",
                "status": "active",
                "classification": "core",
            },
        )
        ng_repo = tmp_path / "ng_repo"
        ng_eidos = _scaffold_minimal_repo(ng_repo)
        sym_domains = ng_eidos / "sym_domains"
        _make_symlink(sym_domains, external / "sub", target_is_directory=True)
        rep_sub = SpecValidator().validate_directory(sym_domains)
        assert not rep_sub.is_clean
        assert rep_sub.documents == []
        assert not (external / "sub" / ".cache").exists()

        sym_nest = ng_eidos / "sym_nest"
        _make_symlink(sym_nest, external, target_is_directory=True)
        rep_nest = SpecValidator().validate_directory(sym_nest / "sub")
        assert not rep_nest.is_clean
        assert rep_nest.documents == []

        # RA-3: Symlinked eidos/ with unrelated EIDOS_* env error STILL records symlink containment error
        env_repo = tmp_path / "env_repo"
        (env_repo / ".git").mkdir(parents=True)
        _make_symlink(env_repo / "eidos", external, target_is_directory=True)
        monkeypatch.setenv("EIDOS_DRIFT_STRICT", "bogus_value")
        rep_env = SpecValidator().validate_directory(env_repo / "eidos")
        assert not rep_env.is_clean
        assert rep_env.documents == []
        all_msgs = [m for errs in rep_env.schema_errors.values() for m in errs]
        assert any("symbolic link" in m.lower() for m in all_msgs), all_msgs
        monkeypatch.delenv("EIDOS_DRIFT_STRICT", raising=False)

        # RA-4: Symlink loop on subdirectory with workspace reports blocked subdir key and loop message
        loop_repo = tmp_path / "loop_repo"
        (loop_repo / ".git").mkdir(parents=True)
        loop_eidos = _scaffold_minimal_repo(loop_repo)
        loop_a = loop_eidos / "loop_a"
        loop_b = loop_eidos / "loop_b"
        _make_symlink(loop_a, loop_b, target_is_directory=True)
        _make_symlink(loop_b, loop_a, target_is_directory=True)
        ws_loop = resolve_workspace_context(eidos_dir=loop_eidos)
        rep_loop = SpecValidator().validate_directory(loop_a, workspace=ws_loop)
        assert not rep_loop.is_clean
        assert "eidos/loop_a" in rep_loop.schema_errors
        assert any("loop" in m.lower() for m in rep_loop.schema_errors["eidos/loop_a"])

    def test_ra5_ra6_ra7_uppercase_adoc_refs_abs_backslash_and_tier_rules_keys(self, tmp_path: Path) -> None:
        # RA-5: Uppercase .ADOC references in design/flow must NOT bypass validation or containment
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        _write_spec(
            eidos_dir / "design" / "flows" / "test.adoc",
            {
                "type": "design/flow",
                "id": "FLOW-TEST",
                "title": "Test Flow",
                "status": "active",
                "steps": [
                    {
                        "step": 1,
                        "title": "Step 1",
                        "screen": "../../../../outside.ADOC",
                        "client": "eidos/design/clients/web/missing client.ADOC",
                    }
                ],
            },
        )
        rep = SpecValidator().validate_directory(eidos_dir)
        assert not rep.is_clean
        assert any("outside.ADOC" in br and "outside repository root" in br.lower() for br in rep.broken_references)
        assert any("missing client.ADOC" in br for br in rep.broken_references)

        # RA-6: Absolute path containing backslash traversal returns escaped_repo=True on POSIX
        if os.name != "nt":
            abs_bs = f"{repo.resolve().as_posix()}/eidos/domains\\..\\..\\..\\outside.adoc"
            resolved_c, escaped = resolve_contained_adoc_ref(abs_bs, eidos_dir / "system.adoc", eidos_dir)
            assert resolved_c is None
            assert escaped is True

        # RA-7: ArchitectureImportBoundariesModel.tier_rules preserves string keys and drops None
        ib_model = ArchitectureImportBoundariesModel.model_validate(
            {
                "tier_rules": {
                    "1": {"allow": ["kept"]},
                    1: {"allow": ["overwritten"]},
                    None: {"allow": ["ghost"]},
                }
            }
        )
        assert list(ib_model.tier_rules.keys()) == ["1"]
        assert ib_model.tier_rules["1"].allow == ["kept"]
        assert "None" not in ib_model.tier_rules

    def test_rb1_rb2_rb6_context_globs_win_abs_unc_and_loop_prefix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_root = tmp_path / "ws"
        (real_root / "src").mkdir(parents=True)
        (real_root / "src" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        resolved_root = real_root.resolve()

        # RB-1: On POSIX, Windows drive-letter paths return [] even when cwd is inside resolved_root
        if os.name != "nt":
            monkeypatch.chdir(real_root / "src")
            assert _expand_single_context_file_pattern(resolved_root, None, "C:/evil/secret.py") == []
            assert _expand_single_context_file_pattern(resolved_root, None, "C:\\outside\\file.py") == []

        # RB-2: UNC prefix is preserved without dropping second slash
        unc_conn = sqlite3.connect(":memory:")
        unc_conn.row_factory = sqlite3.Row
        try:
            unc_conn.execute("CREATE TABLE symbol_mappings (symbol TEXT, kind TEXT)")
            unc_conn.execute("CREATE TABLE entities (id TEXT, type TEXT, metadata TEXT)")
            unc_conn.execute("INSERT INTO symbol_mappings VALUES ('src/mod.py', 'file')")
            unc_root = Path("//server/share/repo")
            unc_res = _expand_single_context_file_pattern(
                unc_root, unc_conn, "//server/share/repo/src/*.py", existing_only=False
            )
        finally:
            unc_conn.close()
        assert unc_res == ["src/mod.py"]

        # RB-6: Symlink loop in leading static prefix fails closed (returns []) instead of collapsing `..`
        loop_a = real_root / "loop_a"
        loop_b = real_root / "loop_b"
        _make_symlink(loop_a, loop_b, target_is_directory=True)
        _make_symlink(loop_b, loop_a, target_is_directory=True)
        assert (
            _expand_single_context_file_pattern(
                resolved_root, None, f"{resolved_root.as_posix()}/loop_a/../src/alpha.py", existing_only=True
            )
            == []
        )

    def test_rb3_rb4_rb5_rb7_context_initializer_and_design_engine_symlink_hardening(self, tmp_path: Path) -> None:
        # RB-3: get_context_slice rejects external and in-repo symlinked eidos_dir before loading config/creating cache
        outside = tmp_path / "outside_ctx"
        _write_spec(
            outside / "system.adoc",
            {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"},
        )
        (outside / "eidos.yaml").write_text("version: 1\ncontext:\n  default_tier: anchor\n", encoding="utf-8")
        repo = tmp_path / "ctx_repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "src").mkdir()
        (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        _make_symlink(repo / "eidos", outside, target_is_directory=True)
        with pytest.raises(ValueError, match=r"symbolic link|symlink"):
            get_context_slice(files=["src/app.py"], eidos_dir=repo / "eidos", repo_root=None)
        assert not (outside / ".cache").exists()

        # RB-4: In-repo symlinked ancestor fails BEFORE writing skeleton outside repo
        init_outside = tmp_path / "init_outside"
        init_outside.mkdir()
        init_repo = tmp_path / "init_repo"
        (init_repo / ".git").mkdir(parents=True)
        _make_symlink(init_repo / "services", init_outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            init_repository(init_repo / "services" / "api", title="API")
        assert not (init_outside / "api").exists()
        with pytest.raises(ValueError, match="symlink"):
            _ensure_eidos_gitignore(init_repo / "services" / "eidos")
        assert not (init_outside / "eidos").exists()

        # RB-5: Dangling symlink system.adoc fails BEFORE writing tokens.json
        ds_repo = tmp_path / "ds_repo"
        ds_eidos = _scaffold_minimal_repo(ds_repo)
        alpha_dir = ds_eidos / "design" / "systems" / "alpha"
        alpha_dir.mkdir(parents=True)
        _make_symlink(alpha_dir / "system.adoc", tmp_path / "nonexistent_outside.adoc")
        with pytest.raises(ValueError, match="symlink"):
            build_design_spec(
                "design-system",
                eidos_dir=ds_eidos,
                doc_id="DS-ALPHA",
                slug="ds-alpha",
                title="Alpha",
                heading="Alpha",
                write_tokens=True,
            )
        assert not (alpha_dir / "tokens.json").exists()

        # RB-7: _resolve_design_entity_ref ID/slug scan refuses symlinked design/systems/ outside eidos_dir
        ext_sys = tmp_path / "ext_sys"
        _write_spec(
            ext_sys / "evil" / "system.adoc",
            {"type": "design/system", "id": "DS-LEAKED", "title": "Leaked", "status": "active"},
        )
        ds_repo2 = tmp_path / "ds_repo2"
        ds_eidos2 = _scaffold_minimal_repo(ds_repo2)
        (ds_eidos2 / "design" / "clients").mkdir(parents=True)
        _make_symlink(ds_eidos2 / "design" / "systems", ext_sys, target_is_directory=True)
        _dest_dir, _dest_file, fm, _body = build_design_spec(
            "client",
            eidos_dir=ds_eidos2,
            doc_id="CLT-WEB",
            slug="clt-web",
            title="Web",
            heading="Web",
            design_system="evil",
        )
        assert fm["design_system"] == "DS-EVIL"
        assert fm["design_system"] != "DS-LEAKED"

        # Real contained design/systems/<slug>/system.adoc still resolves cleanly
        _write_spec(
            ds_eidos / "design" / "systems" / "brand" / "system.adoc",
            {"type": "design/system", "id": "DS-BRAND-MAIN", "title": "Brand", "status": "active"},
        )
        _dd, _df, fm_ok, _b = build_design_spec(
            "client",
            eidos_dir=ds_eidos,
            doc_id="CLT-APP",
            slug="clt-app",
            title="App",
            heading="App",
            design_system="brand",
        )
        assert fm_ok["design_system"] == "DS-BRAND-MAIN"

    def test_rc1_rc2_rc3_portal_commands_alignment_and_mount_parity(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # RC-1: `repo/docs/guide.adoc` with symlinked `repo/eidos -> outside` must fail closed
        outside_eidos = tmp_path / "rc1_outside"
        _write_spec(
            outside_eidos / "system.adoc",
            {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"},
        )
        rc1_repo = tmp_path / "rc1_repo"
        (rc1_repo / ".git").mkdir(parents=True)
        (rc1_repo / "docs").mkdir()
        (rc1_repo / "docs" / "guide.adoc").write_text("= Guide\n", encoding="utf-8")
        _make_symlink(rc1_repo / "eidos", outside_eidos, target_is_directory=True)
        rc1_out = tmp_path / "rc1_out"
        res_rc1 = _RUNNER.invoke(app, ["portal", "build", "-p", str(rc1_repo / "docs"), "-o", str(rc1_out)])
        assert res_rc1.exit_code != 0
        assert not rc1_out.exists()

        # RC-2a: Populated subdir inside eidos/ loads eidos/eidos.yaml (portal.serve.port)
        rc2_repo = tmp_path / "rc2_repo"
        (rc2_repo / ".git").mkdir(parents=True)
        rc2_eidos = _scaffold_minimal_repo(rc2_repo)
        _write_spec(
            rc2_eidos / "domains" / "billing.adoc",
            {
                "type": "product/domain",
                "id": "DOM-BILL",
                "title": "Billing",
                "status": "active",
                "classification": "core",
            },
        )
        (rc2_eidos / "eidos.yaml").write_text("version: 1\nportal:\n  serve:\n    port: 4321\n", encoding="utf-8")
        captured: dict[str, Any] = {}
        monkeypatch.setattr("eidos.cli.portal_commands.run_portal_server", lambda **kw: captured.update(kw))
        res_rc2a = _RUNNER.invoke(app, ["portal", "serve", "-p", str(rc2_eidos / "domains")])
        assert res_rc2a.exit_code == 0, res_rc2a.output
        assert captured["port"] == 4321

        # RC-2a2: Sibling docs/ subdir inside a repo with valid eidos/ aligns raw_spec to repo/eidos
        (rc2_repo / "docs").mkdir()
        (rc2_repo / "docs" / "guide.adoc").write_text("= Guide\n", encoding="utf-8")
        captured.clear()
        res_rc2_docs = _RUNNER.invoke(app, ["portal", "serve", "-p", str(rc2_repo / "docs")])
        assert res_rc2_docs.exit_code == 0, res_rc2_docs.output
        assert captured["port"] == 4321
        assert captured["eidos_dir"] == rc2_eidos.resolve()

        # Custom spec dir with system.adoc or architecture/containers/ is recognized as a spec root
        custom_spec_root = tmp_path / "custom_specs"
        (custom_spec_root / "architecture" / "containers").mkdir(parents=True)
        res_custom = _RUNNER.invoke(
            app, ["portal", "build", "-p", str(custom_spec_root), "-o", str(tmp_path / "custom_out"), "--single-file"]
        )
        assert res_custom.exit_code == 0, res_custom.output

        # RC-2b: Explicit .spec/ in repo that also has eidos/ uses .spec/eidos.yaml (not eidos/eidos.yaml)
        dot_spec = rc2_repo / ".spec"
        dot_spec.mkdir()
        (dot_spec / "eidos.yaml").write_text("version: 1\nportal:\n  serve:\n    port: 4444\n", encoding="utf-8")
        captured.clear()
        res_rc2b = _RUNNER.invoke(app, ["portal", "serve", "-p", str(dot_spec)])
        assert res_rc2b.exit_code == 0, res_rc2b.output
        assert captured["port"] == 4444
        assert captured["eidos_dir"] == dot_spec.resolve()

        # RC-2c: Non-git standalone empty dir under unrelated ancestor eidos/ symlink is NOT falsely rejected
        ws_parent = tmp_path / "ws_parent"
        ws_parent.mkdir()
        _make_symlink(ws_parent / "eidos", outside_eidos, target_is_directory=True)
        standalone = ws_parent / "sandbox" / "empty_target"
        standalone.mkdir(parents=True)
        rc2c_out = tmp_path / "rc2c_out"
        res_rc2c = _RUNNER.invoke(app, ["portal", "build", "-p", str(standalone), "-o", str(rc2c_out), "--single-file"])
        assert res_rc2c.exit_code == 0, res_rc2c.output

        # RC-3: Both -p and -o under a benign symlinked mount parent succeed
        real_mount = tmp_path / "rc3_real_mount"
        proj = real_mount / "proj"
        _scaffold_minimal_repo(proj)
        link_mount = tmp_path / "rc3_link_mount"
        _make_symlink(link_mount, real_mount, target_is_directory=True)
        res_rc3 = _RUNNER.invoke(
            app,
            [
                "portal",
                "build",
                "-p",
                str(link_mount / "proj" / "eidos"),
                "-o",
                str(link_mount / "proj" / "site"),
                "--single-file",
            ],
        )
        assert res_rc3.exit_code == 0, res_rc3.output
        assert (real_mount / "proj" / "site" / "index.html").is_file()

    def test_rc4_rc5_rc6_rc7_builder_and_hatch_hardening(self, tmp_path: Path) -> None:
        # RC-4: `..` output path escaping repo does NOT falsely disable ambient mount exemptions
        repo = tmp_path / "rc4_repo"
        (repo / ".git").mkdir(parents=True)
        eidos_dir = _scaffold_minimal_repo(repo)
        built_dotdot = build_static_portal(eidos_dir, repo / ".." / "rc4_sibling_site", single_file=True)
        assert (built_dotdot / "index.html").is_file()

        # RC-5: build_static_portal rejects symlinked eidos_dir and symlink loops before creating out_dir
        outside = tmp_path / "rc5_outside"
        _write_spec(
            outside / "system.adoc",
            {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"},
        )
        sym_eidos = tmp_path / "rc5_sym_eidos"
        _make_symlink(sym_eidos, outside, target_is_directory=True)
        out_rc5 = tmp_path / "rc5_out"
        with pytest.raises(ValueError, match="symbolic link"):
            build_static_portal(sym_eidos, out_rc5)
        assert not out_rc5.exists()

        loop_a = tmp_path / "rc5_loop_a"
        loop_b = tmp_path / "rc5_loop_b"
        _make_symlink(loop_a, loop_b, target_is_directory=True)
        _make_symlink(loop_b, loop_a, target_is_directory=True)
        with pytest.raises(ValueError, match="symbolic link"):
            build_static_portal(loop_a, out_rc5)
        assert not out_rc5.exists()

        # RC-5b: In-repo symlinked ancestor of eidos_dir also fails closed before creating out_dir
        rc5_git = tmp_path / "rc5_git"
        (rc5_git / ".git").mkdir(parents=True)
        _make_symlink(rc5_git / "linked_sub", outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            build_static_portal(rc5_git / "linked_sub" / "eidos", out_rc5)
        assert not out_rc5.exists()

        # RC-6: File-vs-dir collisions and pre-existing symlink inside specs/ leave ZERO partial writes
        out_file_assets = tmp_path / "rc6_file_assets"
        out_file_assets.mkdir()
        (out_file_assets / "assets").write_text("file", encoding="utf-8")
        with pytest.raises(ValueError, match="not a directory"):
            build_static_portal(eidos_dir, out_file_assets, single_file=False)
        assert not (out_file_assets / "data.json").exists()

        out_dir_index = tmp_path / "rc6_dir_index"
        (out_dir_index / "index.html").mkdir(parents=True)
        with pytest.raises(ValueError, match="is a directory"):
            build_static_portal(eidos_dir, out_dir_index, single_file=True)
        assert not (out_dir_index / "data.json").exists()

        out_sym_spec = tmp_path / "rc6_sym_spec"
        (out_sym_spec / "specs").mkdir(parents=True)
        ext_target = tmp_path / "rc6_ext.json"
        ext_target.write_text("KEEP", encoding="utf-8")
        _make_symlink(out_sym_spec / "specs" / "SYS-DEMO.json", ext_target)
        with pytest.raises(ValueError, match="symlink"):
            build_static_portal(eidos_dir, out_sym_spec, single_file=False)
        assert ext_target.read_text(encoding="utf-8") == "KEEP"
        assert not (out_sym_spec / "data.json").exists()
        assert not (out_sym_spec / "assets").exists()

        # RC-7: hatch_build raises descriptive RuntimeError when favicon is missing everywhere instead of CalledProcessError
        hook_path = (
            Path(__file__).resolve().parents[1] / "src" / "eidos" / "portal" / "frontend" / "scripts" / "hatch_build.py"
        )
        spec = importlib.util.spec_from_file_location("test_hatch_build_rc7", hook_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        root_nofav = tmp_path / "root_nofav"
        fe_nf = root_nofav / "src" / "eidos" / "portal" / "frontend"
        (fe_nf / "dist").mkdir(parents=True)
        (fe_nf / "scripts").mkdir(parents=True)
        (fe_nf / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
        (fe_nf / "scripts" / "build_assets.py").write_text("# stub\n", encoding="utf-8")
        hook_nf = mod.PortalAssetsBuildHook()
        hook_nf.root = str(root_nofav)
        with (
            patch.object(mod.shutil, "which", return_value=None),
            pytest.raises(RuntimeError, match="Portal bundle assets missing"),
        ):
            hook_nf.initialize("1.0.0", {})
