"""Regression tests for Python 3.11/3.12 symlink-loop resolution and CI coverage for workspace/index/audit/vcs."""

from __future__ import annotations

import builtins
import os
import sqlite3
import subprocess
import tarfile
from pathlib import Path
from typing import Any, cast

import pytest

import eidos.core.lifecycle.audit as audit_mod
import eidos.core.workspace.project_paths as project_paths_mod
import eidos.vcs.snapshot as snapshot_mod
from eidos.core.index.context.globs import (
    _choose_head_seg,
    _expand_single_context_file_pattern,
    _glob_with_literal_brackets,
    _is_char_class_bracket_segment,
    _normalize_glob_char_class_negation,
    _segment_aware_bracket_escape,
)
from eidos.core.lifecycle.audit import (
    AuditEngine,
    GraphViolation,
    _tombstone_pattern_matches,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import EidosConfig
from eidos.core.workspace.project import find_repo_root, resolve_spec_and_repo_roots
from eidos.core.workspace.project_paths import (
    _glob_fragment_to_regex,
    _has_eidos_markers_local,
    _is_dir_excluded_by_patterns,
    _is_test_dir_segment,
    _is_under_nested_subproject_on_disk,
    _match_exclude_pattern,
    discover_container_package_paths,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
    is_test_binding_path_allowed,
    match_path_pattern,
)
from eidos.vcs.snapshot import (
    _head_tree_has_symlink,
    _is_available_symlink_placeholder,
    _load_head_commit_config,
    _materialize_head_snapshot,
    _remap_snapshot_str,
    _safe_extract_member,
    _symlink_needs_neutralization,
    _validate_onboarding_governance,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)


# ---------------------------------------------------------------------------
# Task 1: Python 3.11/3.12 Symlink Loop Fix in project.py
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_project_resolve_spec_and_repo_roots_handles_py311_py312_symlink_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """resolve_spec_and_repo_roots, find_repo_root, and SpecValidator never crash on Py 3.11/3.12 RuntimeError ELOOP."""
    repo_loop = tmp_path / "repo_loop"
    (repo_loop / ".git").mkdir(parents=True)
    loop_eidos = repo_loop / "eidos"
    loop_eidos.symlink_to(loop_eidos)
    loop_other = repo_loop / "loop_other"
    loop_other.symlink_to(loop_other)

    # 1. Real symlink loop on current Python (3.11-3.15)
    spec_root, repo_root = resolve_spec_and_repo_roots(loop_eidos)
    assert spec_root == Path(os.path.normpath(str(loop_eidos)))
    assert repo_root == Path(os.path.normpath(str(repo_loop)))

    other_spec, other_repo = resolve_spec_and_repo_roots(loop_other)
    assert other_spec == Path(os.path.normpath(str(loop_other)))
    assert other_repo == Path(os.path.normpath(str(loop_other)))

    # Relative path pointing at symlink loop
    monkeypatch.chdir(repo_loop)
    rel_spec, rel_repo = resolve_spec_and_repo_roots(Path("eidos"))
    assert rel_spec == Path(os.path.normpath(str(Path.cwd() / "eidos")))
    assert rel_repo == Path(os.path.normpath(str(Path.cwd())))

    # find_repo_root on symlink loop falls back lexically and locates enclosing .git
    assert find_repo_root(loop_eidos) == Path(os.path.normpath(str(repo_loop)))
    assert find_repo_root(Path("eidos")) == Path(os.path.normpath(str(Path.cwd())))

    # 2. Simulate Python 3.11/3.12 Path.resolve() raising RuntimeError("Symlink loop ...")
    real_resolve = Path.resolve

    def _py311_resolve(self: Path, strict: bool = False) -> Path:
        if self.name in ("eidos", "loop_other", "loop.adoc") and self.is_symlink():
            raise RuntimeError(f"Symlink loop from {str(self)!r}")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _py311_resolve)

    # Also prove even if _has_symlink_loop did not preempt resolve(), RuntimeError is still handled safely
    monkeypatch.setattr(project_paths_mod, "_has_symlink_loop", lambda _p: False)
    spec_sim, repo_sim = resolve_spec_and_repo_roots(loop_eidos)
    assert spec_sim == Path(os.path.normpath(str(loop_eidos)))
    assert repo_sim == Path(os.path.normpath(str(repo_loop)))
    assert find_repo_root(loop_eidos) == Path(os.path.normpath(str(repo_loop)))
    monkeypatch.undo()

    # Non-git symlink loop named 'eidos' (and subpath beneath it) never calls _is_inside_plugin_or_assets/find_git_root on loop
    nogit_dir = tmp_path / "nogit_loop_root"
    nogit_dir.mkdir()
    nogit_loop_eidos = nogit_dir / "eidos"
    nogit_loop_eidos.symlink_to(nogit_loop_eidos)
    monkeypatch.setattr(Path, "resolve", _py311_resolve)
    assert find_repo_root(nogit_loop_eidos) == Path(os.path.normpath(str(nogit_loop_eidos)))
    assert find_repo_root(nogit_loop_eidos / "sub") == Path(os.path.normpath(str(nogit_loop_eidos / "sub")))
    monkeypatch.undo()

    # Verify SpecValidator.validate_directory fails closed on real symlink loop (both with & without repo_config)
    validator = SpecValidator()
    for target in (loop_eidos, repo_loop):
        rep = validator.validate_directory(target)
        assert not rep.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep.schema_errors.values() for msg in msgs)
        rep_explicit = validator.validate_directory(target, repo_config=EidosConfig())
        assert not rep_explicit.is_clean
        assert any("symbolic link" in msg.lower() for msgs in rep_explicit.schema_errors.values() for msg in msgs)

    # Also verify resolve_spec_and_repo_roots with doc_path symlink loop under simulated Py 3.11/3.12 RuntimeError
    # (Section 3 below runs with _py311_resolve active for resolve_spec_and_repo_roots calls.)

    # 3. Cover all remaining safe-resolve branches in resolve_spec_and_repo_roots
    repo = tmp_path / "normal_repo"
    (repo / ".git").mkdir(parents=True)
    _write(
        repo / "eidos" / "system.adoc",
        "---\ntype: product/system\nid: SYS-NORM\ntitle: Norm\nstatus: active\n---\n= Norm\n",
    )
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / ".agents" / "skills" / "eidos").mkdir(parents=True)

    # No-arg resolution via cwd
    monkeypatch.chdir(repo)
    noarg_spec, noarg_repo = resolve_spec_and_repo_roots()
    assert noarg_spec == (repo / "eidos").resolve()
    assert noarg_repo == repo.resolve()

    # Inside plugin/assets directory
    plug_spec, plug_repo = resolve_spec_and_repo_roots(repo / ".agents" / "skills" / "eidos")
    assert plug_spec == (repo / "eidos").resolve()
    assert plug_repo == repo.resolve()

    # Repo root with child eidos markers
    child_spec, child_repo = resolve_spec_and_repo_roots(repo)
    assert child_spec == (repo / "eidos").resolve()
    assert child_repo == repo.resolve()

    # Nested src/pkg walks up to cand/eidos
    src_spec, src_repo = resolve_spec_and_repo_roots(repo / "src" / "pkg")
    assert src_spec == (repo / "eidos").resolve()
    assert src_repo == repo.resolve()

    # doc_path symlink loop (leaf and looping parent) alongside valid root_dir under simulated Py 3.11/3.12 RuntimeError
    loop_doc = repo / "src" / "loop.adoc"
    loop_doc.symlink_to(loop_doc)
    monkeypatch.setattr(Path, "resolve", _py311_resolve)
    doc_spec, doc_repo = resolve_spec_and_repo_roots(repo / "src", doc_path=loop_doc)
    doc_parent_loop_spec, doc_parent_loop_repo = resolve_spec_and_repo_roots(
        repo / "src", doc_path=loop_other / "nested.adoc"
    )
    monkeypatch.undo()
    assert doc_spec == (repo / "eidos").resolve()
    assert doc_repo == repo.resolve()
    assert doc_parent_loop_spec == (repo / "eidos").resolve()
    assert doc_parent_loop_repo == repo.resolve()

    # Named repo root with .git and empty eidos/ (no markers)
    named_repo = tmp_path / "named_repo"
    (named_repo / ".git").mkdir(parents=True)
    (named_repo / "eidos").mkdir(parents=True)
    named_spec, named_root = resolve_spec_and_repo_roots(named_repo)
    assert named_spec == (named_repo / "eidos").resolve()
    assert named_root == named_repo.resolve()

    # Ancestor with _REPO_MARKERS (pyproject.toml) and custom spec dir
    marker_repo = tmp_path / "marker_repo"
    _write(marker_repo / "pyproject.toml", "[project]\nname = 'demo'\n")
    custom_sub = marker_repo / "custom_docs" / "nested"
    custom_sub.mkdir(parents=True)
    marker_spec, marker_root = resolve_spec_and_repo_roots(custom_sub)
    assert marker_spec == (marker_repo / "custom_docs").resolve()
    assert marker_root == marker_repo.resolve()


# ---------------------------------------------------------------------------
# Task 2.1: src/eidos/core/index/context/globs.py coverage
# ---------------------------------------------------------------------------


def test_context_globs_bracket_helpers_and_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover bracket escaping, negation, char-class detection, head selection, and planned-walk edge cases."""
    # _normalize_glob_char_class_negation: escaped [[]/[]], leading ], non-negated class alongside [^...]
    assert _normalize_glob_char_class_negation("[[]a[]][^0-9]") == "[[]a[]][!0-9]"
    assert _normalize_glob_char_class_negation("[^]a]") == "[!]a]"
    assert _normalize_glob_char_class_negation("[abc][^0-9]") == "[abc][!0-9]"

    # _is_char_class_bracket_segment: unclosed trailing '[' and reversed ']...[' (no groups)
    assert _is_char_class_bracket_segment("[a]tail[") is True
    assert _is_char_class_bracket_segment("]no_group[") is False

    # _segment_aware_bracket_escape: no brackets, existing literal [id] dir + wildcard tail, missing segment
    assert _segment_aware_bracket_escape(tmp_path, "src/app.py") == "src/app.py"
    _write(tmp_path / "app" / "[id]" / "page.tsx", "export default 1;\n")
    assert _segment_aware_bracket_escape(tmp_path, "app/[id]/*.tsx") == "app/[[]id[]]/*.tsx"
    assert _segment_aware_bracket_escape(tmp_path, "app/[missing]/page.tsx") == "app/[missing]/page.tsx"

    # _glob_with_literal_brackets: literal directory named '[0-9]' after wildcard hits full_escaped fallback
    _write(tmp_path / "routes" / "v1" / "[0-9]" / "page.tsx", "export default 2;\n")
    hits, used_pat = _glob_with_literal_brackets(tmp_path, "routes/*/[0-9]/page.tsx")
    assert hits == [tmp_path / "routes" / "v1" / "[0-9]" / "page.tsx"]
    assert used_pat == "routes/*/[[]0-9[]]/page.tsx"

    # _choose_head_seg: literal route bracket vs char class, reverse, and two wildcards
    assert _choose_head_seg("[id]", "[a-z]") == "[id]"
    assert _choose_head_seg("[a-z]", "[slug]") == "[slug]"
    assert _choose_head_seg("[a-z]", "foo*") == "foo_planned"

    # _expand_single_context_file_pattern: Windows absolute path outside root, OSError in walk, blank/slash symbols
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE symbol_mappings (symbol TEXT, kind TEXT);")
    conn.execute("INSERT INTO symbol_mappings (symbol, kind) VALUES ('   ', 'source_path');")
    conn.execute("INSERT INTO symbol_mappings (symbol, kind) VALUES ('{/,src/api}', 'source_path');")
    conn.commit()

    # Windows absolute path outside POSIX tmp_path
    assert _expand_single_context_file_pattern(tmp_path, conn, "C:/outside/other.py") == []

    # Valid symbol_mappings fallback skips whitespace-only and empty brace-expanded '/' entries
    planned_syms = _expand_single_context_file_pattern(tmp_path, conn, "src/api/new_handler.py")
    assert "src/api/new_handler.py" in planned_syms

    # Trigger OSError in _can_descend_dir (stat failure) and _walk_dirs ('**' iterdir failure)
    walk_dir = tmp_path / "walk_area"
    unreadable_dir = walk_dir / "unreadable"
    ok_dir = walk_dir / "ok_sub"
    unreadable_dir.mkdir(parents=True)
    ok_dir.mkdir(parents=True)

    unreadable_resolved = unreadable_dir.resolve()
    ok_resolved = ok_dir.resolve()
    real_stat = Path.stat
    real_iterdir = Path.iterdir

    def _flaky_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self in (unreadable_dir, unreadable_resolved):
            raise PermissionError("simulated stat error")
        return real_stat(self, *args, **kwargs)

    def _flaky_iterdir(self: Path) -> Any:
        if self in (ok_dir, ok_resolved):
            raise PermissionError("simulated iterdir error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "stat", _flaky_stat)
    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    res_walk = _expand_single_context_file_pattern(tmp_path, conn, "walk_area/**/future.py")
    assert "walk_area/ok_sub/future.py" in res_walk
    conn.close()


# ---------------------------------------------------------------------------
# Task 2.2: src/eidos/core/workspace/project_paths.py coverage
# ---------------------------------------------------------------------------


def test_project_paths_classification_exclusion_and_glob_edges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover project_paths.py edge branches for .NET bins, exclusions, polyglot tests, bindings, and globs."""
    # is_dotnet_bin_dir with sibling .csproj (no obj/ dir)
    proj_dir = tmp_path / "MyApp"
    bin_dir = proj_dir / "bin"
    bin_dir.mkdir(parents=True)
    _write(proj_dir / "MyApp.csproj", "<Project />\n")
    assert is_dotnet_bin_dir(bin_dir) is True

    # _is_test_dir_segment empty/whitespace
    assert _is_test_dir_segment("   ") is False

    # _match_exclude_pattern empty, blank brace branch, slash-only pattern
    assert _match_exclude_pattern("src/a.py", "   ") is False
    assert _match_exclude_pattern("src/a.py", "{foo, }") is False
    assert _match_exclude_pattern("src/a.py", "/") is False

    # _is_dir_excluded_by_patterns empty patterns & empty normalized dir
    assert _is_dir_excluded_by_patterns("src", ()) is False
    assert _is_dir_excluded_by_patterns("/", ("src/**",)) is False

    # is_excluded_by_config: None without roots, loading from eidos.yaml, absolute inside/outside, empty norm
    assert is_excluded_by_config("src/a.py", None) is False
    repo = tmp_path / "excl_repo"
    _write(repo / "eidos" / "eidos.yaml", "version: 1\nworkspace:\n  exclude:\n    - gen/**\n")
    _write(repo / "gen" / "out.py", "x = 1\n")
    outside_file = _write(tmp_path / "outside_file.py", "x = 2\n")
    assert is_excluded_by_config("gen/out.py", None, eidos_dir=repo / "eidos", repo_root=repo) is True
    assert is_excluded_by_config(repo / "gen" / "out.py", ["gen/**"], repo_root=repo) is True
    assert is_excluded_by_config(outside_file, ["gen/**"], repo_root=repo) is False
    assert is_excluded_by_config("/", ["gen/**"]) is False

    # is_polyglot_test_file: absolute outside path, absolute symlink escaping repo_root, package_paths with '.'
    outside_test = _write(tmp_path / "ext_tests" / "test_external.py", "def test_x(): pass\n")
    assert is_polyglot_test_file(outside_test, repo_root=repo) is True
    if os.name != "nt":
        esc_link = repo / "tests" / "test_escape.py"
        esc_link.parent.mkdir(parents=True, exist_ok=True)
        esc_link.symlink_to(outside_test)
        assert is_polyglot_test_file(esc_link, repo_root=repo) is False
    assert is_polyglot_test_file("pkg/tests/test_item.py", package_paths=[".", "pkg"]) is True

    # discover_container_package_paths: unreadable .adoc dir (OSError) and missing frontmatter
    cnt_dir = repo / "eidos" / "architecture" / "containers"
    (cnt_dir / "unreadable.adoc").mkdir(parents=True)
    _write(cnt_dir / "no_fm.adoc", "= Just a heading without frontmatter\n")
    _write(
        cnt_dir / "ok.adoc",
        "---\ntype: tech/container\nid: CNT-OK\ntitle: OK\nstatus: active\nsource_path: src/ok/**\n---\n= OK\n",
    )
    assert discover_container_package_paths(repo / "eidos") == ["src/ok"]

    # _has_eidos_markers_local when glob raises OSError
    empty_dir = tmp_path / "empty_markers"
    empty_dir.mkdir()
    real_glob = Path.glob

    def _err_glob(self: Path, pattern: str) -> Any:
        if self == empty_dir:
            raise PermissionError("glob blocked")
        return real_glob(self, pattern)

    monkeypatch.setattr(Path, "glob", _err_glob)
    assert _has_eidos_markers_local(empty_dir) is False
    monkeypatch.undo()

    # _is_under_nested_subproject_on_disk: single segment, dir-excluded subproj, eidos-excluded subproj, active_eidos
    mono = tmp_path / "mono"
    _write(mono / "packages" / "svc" / "eidos" / "system.adoc", "= Svc\n")
    _write(mono / "packages" / "svc" / "tests" / "test_svc.py", "def test_a(): pass\n")
    assert _is_under_nested_subproject_on_disk("test_root.py", mono.resolve(), ()) is False
    assert (
        _is_under_nested_subproject_on_disk("packages/svc/tests/test_svc.py", mono.resolve(), ("packages/**",)) is False
    )
    assert (
        _is_under_nested_subproject_on_disk("packages/svc/tests/test_svc.py", mono.resolve(), ("packages/svc/eidos",))
        is False
    )
    assert (
        _is_under_nested_subproject_on_disk(
            "packages/svc/tests/test_svc.py",
            mono.resolve(),
            (),
            active_eidos_res=(mono / "packages" / "svc" / "eidos").resolve(),
        )
        is False
    )

    # is_test_binding_path_allowed: './/.' empty parts and symlink resolving back to repo_root
    assert is_test_binding_path_allowed(".//.", mono) == (False, None)
    if os.name != "nt":
        self_link = mono / "self_root_link"
        self_link.symlink_to(mono)
        assert is_test_binding_path_allowed("self_root_link", mono) == (False, None)

    # _glob_fragment_to_regex: unclosed '{' and negated char class containing '/'
    assert _glob_fragment_to_regex("src/{unclosed.py") == r"src/\{unclosed\.py"
    assert _glob_fragment_to_regex("src/[!a/b].py") == r"src/[^a/b]\.py"

    # match_path_pattern: invalid regex range [z-a] -> re.error fallback, and >256 brace expansions with [z-a] & [id]
    assert match_path_pattern("src/x.py", "src/[z-a].py") == 0
    big_brace = "{a,b}" * 9  # 512 expansions > _MATCH_BRACE_EXPANSION_LIMIT (256)
    assert match_path_pattern("aaaaaaaaa/x/file.py", f"{big_brace}/[z-a]") == 0
    assert match_path_pattern("aaaaaaaaa/[id]/page.tsx", f"{big_brace}/[id]") > 0


# ---------------------------------------------------------------------------
# Task 2.3: src/eidos/core/lifecycle/audit.py coverage
# ---------------------------------------------------------------------------


def test_audit_engine_edge_paths_and_classifications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover audit.py missing branches: tombstone invalid regex, containment helpers, details extraction, and scan errors."""
    # _tombstone_pattern_matches: invalid regex mentioning a different entity ID returns False
    assert _tombstone_pattern_matches("[invalid(CNT-OLD", "CNT-OTHER", "uses CNT-OTHER") is False

    # GraphViolation.to_dict()
    gv = GraphViolation(
        source_id="CMP-A",
        target_id="CNT-OLD",
        rel_type="depends_on",
        source_file="eidos/architecture/components/cmp-a.adoc",
        source_type="tech/component",
        message="dangling ref",
    )
    assert gv.to_dict()["source_id"] == "CMP-A"

    repo = tmp_path / "audit_repo"
    eidos_dir = repo / "eidos"
    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-AUD\ntitle: Aud\nstatus: active\n---\n= Aud\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-old.adoc",
        "---\ntype: tech/container\nid: CNT-OLD\ntitle: Old\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n= Old\n",
    )
    bad_delta = _write(eidos_dir / "deltas" / "dlt-no-fm.adoc", "= No Frontmatter Here\n")

    engine = AuditEngine(repo_root=repo, eidos_dir=eidos_dir)

    # audit_delta: missing frontmatter error path
    res_no_fm = engine.audit_delta(str(bad_delta))
    assert res_no_fm.status == "ERROR"
    assert res_no_fm.is_clean is False

    # audit_delta: parse_spec_file raises exception
    monkeypatch.setattr(
        audit_mod,
        "parse_spec_file",
        lambda _p: (_ for _ in ()).throw(OSError("simulated read error")),
    )
    res_exc = engine.audit_delta(str(bad_delta))
    assert res_exc.status == "ERROR"
    assert "simulated read error" in (res_exc.error_message or "")
    monkeypatch.undo()

    # _resolve_contained_non_symlink_file edge cases
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    _write(repo / "README.md", "# Readme\n")
    assert AuditEngine._resolve_contained_non_symlink_file(outside_dir, "a.txt", repo) is None
    assert (
        AuditEngine._resolve_contained_non_symlink_file(eidos_dir, "./architecture//containers/cnt-old.adoc", repo)
        == (eidos_dir / "architecture" / "containers" / "cnt-old.adoc").resolve()
    )
    # File valid inside walk_boundary (repo) but outside final_boundaries (eidos_dir)
    assert AuditEngine._resolve_contained_non_symlink_file(repo, "README.md", repo, eidos_dir) is None
    if os.name != "nt":
        loop_bound = tmp_path / "loop_bound"
        loop_bound.symlink_to(loop_bound)
        assert AuditEngine._resolve_contained_non_symlink_file(repo, "README.md", repo, loop_bound) is None

    # is_symlink raising OSError in _resolve_contained_non_symlink_file and _lexical_contained_rel_posix
    real_is_symlink = Path.is_symlink

    def _err_is_symlink(self: Path) -> bool:
        if self.name == "README.md":
            raise PermissionError("stat blocked")
        return real_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", _err_is_symlink)
    assert AuditEngine._resolve_contained_non_symlink_file(repo, "README.md", repo) is None
    assert AuditEngine._lexical_contained_rel_posix(repo, "README.md", repo) is None
    monkeypatch.undo()

    # _safe_resolve_or_none returning None on final resolved_cand check
    real_safe_res = audit_mod._safe_resolve_or_none
    call_count = {"n": 0}

    def _third_none(p: Path) -> Path | None:
        call_count["n"] += 1
        if call_count["n"] >= 3:
            return None
        return real_safe_res(p)

    monkeypatch.setattr(audit_mod, "_safe_resolve_or_none", _third_none)
    assert AuditEngine._resolve_contained_non_symlink_file(repo, "README.md", repo) is None
    monkeypatch.undo()

    # _lexical_contained_rel_posix edge cases
    assert AuditEngine._lexical_contained_rel_posix(eidos_dir, "/etc/passwd", eidos_dir) is None
    assert AuditEngine._lexical_contained_rel_posix(outside_dir, "a.adoc", eidos_dir) is None
    assert (
        AuditEngine._lexical_contained_rel_posix(
            eidos_dir / "deltas", ".././architecture//containers/cnt-old.adoc", eidos_dir
        )
        == "architecture/containers/cnt-old.adoc"
    )
    assert AuditEngine._lexical_contained_rel_posix(eidos_dir / "deltas", "..", eidos_dir) is None
    if os.name != "nt":
        sym_seg = eidos_dir / "sym_seg"
        sym_seg.symlink_to(eidos_dir / "architecture")
        assert AuditEngine._lexical_contained_rel_posix(eidos_dir, "sym_seg/containers/cnt-old.adoc", eidos_dir) is None

    # _extract_targets_and_tokens: './' stripping, parse_spec_file ValueError fallback, child details + replacement skip
    delta_doc = SpecDocument(
        file_path=eidos_dir / "deltas" / "dlt-test.adoc",
        doc_id="DLT-2026-999",
        doc_type="delta/mutation",
        frontmatter={
            "type": "delta/mutation",
            "id": "DLT-2026-999",
            "title": "Remove Old",
            "status": "proposed",
            "mutations": [
                {
                    "operation": "remove",
                    "target": "./architecture/containers/cnt-old.adoc",
                    "details": "Remove old container and child CMP-OLD-CHILD; migrated into CMP-NEW-KEEP",
                }
            ],
        },
        body="",
    )
    monkeypatch.setattr(
        audit_mod,
        "parse_spec_file",
        lambda _p: (_ for _ in ()).throw(ValueError("bad yaml")),
    )
    targets, search_tokens, _tombstone = engine._extract_targets_and_tokens(delta_doc)
    monkeypatch.undo()
    assert "architecture/containers/cnt-old.adoc" in search_tokens
    assert "CNT-OLD" in targets
    assert "CMP-OLD-CHILD" in targets
    assert "CMP-NEW-KEEP" not in targets

    # _scan_and_classify_references: index=None, unindexed delta_file, allowed_reasons unindexed + .lock skip + open OSError
    live_delta = _write(
        eidos_dir / "deltas" / "dlt-live.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-998\ntitle: Live\nstatus: proposed\n"
        "mutations:\n  - operation: remove\n    target: CNT-OLD\n---\n= Live\n",
    )
    extra_src = _write(repo / "src" / "extra.py", "REF = 'CNT-OLD'\n")
    lock_file = _write(repo / "poetry.lock", "CNT-OLD\n")
    gone_file = _write(repo / "src" / "ephemeral.py", "CNT-OLD\n")

    # Call with index=None first so index sync runs cleanly
    approved_1, unack_1 = engine._scan_and_classify_references(
        targets={"CNT-OLD"},
        search_tokens=set(),
        delta_file=live_delta,
        tombstone={"allowed_reasons": [{"path": "poetry.lock", "reason": "lockfile"}]},
        index=None,
    )
    assert any(f.file_path == "eidos/deltas/dlt-live.adoc" for f in approved_1)
    assert any(f.file_path == "src/extra.py" for f in unack_1)

    # Now delete ephemeral.py after indexing, create a brand-new unindexed delta + unindexed allowed file,
    # and simulate OSError when opening extra.py
    from eidos.core.index.graph.graph_index import get_architectural_index

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync()
    gone_file.unlink()
    unindexed_delta = _write(
        eidos_dir / "deltas" / "dlt-unindexed.adoc",
        "---\ntype: delta/mutation\nid: DLT-2026-997\ntitle: Unindexed\nstatus: proposed\n---\nCNT-OLD\n",
    )
    unindexed_allowed = _write(repo / "src" / "unindexed_allowed.py", "LEGACY = 'CNT-OLD'\n")
    real_open = builtins.open

    def _flaky_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, Path) and file == extra_src.resolve():
            raise PermissionError("cannot open")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _flaky_open)
    approved_2, _unack_2 = engine._scan_and_classify_references(
        targets={"CNT-OLD"},
        search_tokens=set(),
        delta_file=unindexed_delta,
        tombstone={
            "allowed_reasons": [
                {"path": "src/unindexed_allowed.py", "reason": "exempt"},
                {"path": "poetry.lock", "reason": "ignored ext"},
            ]
        },
        index=idx,
    )
    monkeypatch.undo()
    assert any(f.file_path == "eidos/deltas/dlt-unindexed.adoc" for f in approved_2)
    assert any(f.file_path == "src/unindexed_allowed.py" for f in approved_2)
    assert lock_file.exists() and unindexed_allowed.exists()

    # _classify_occurrence direct edge classifications: historical fallback (no entity_meta), test comment, docs rationale
    hist_finding = engine._classify_occurrence(
        rel_path=Path("eidos/explorations/exp-001.adoc"),
        line_number=5,
        line_text="Explored CNT-OLD",
        matched_term="CNT-OLD",
        delta_rel=Path("eidos/deltas/dlt-live.adoc"),
        allowed_reasons=[],
        prev_line="",
        entity_meta_by_file=None,
    )
    assert hist_finding.classification == "historical_ledger" and hist_finding.is_approved

    test_comment_finding = engine._classify_occurrence(
        rel_path=Path("tests/test_legacy.py"),
        line_number=10,
        line_text="# Regression note about CNT-OLD",
        matched_term="CNT-OLD",
        delta_rel=Path("eidos/deltas/dlt-live.adoc"),
        allowed_reasons=[],
        prev_line="",
    )
    assert test_comment_finding.classification == "documentation_rationale" and test_comment_finding.is_approved

    doc_rationale_finding = engine._classify_occurrence(
        rel_path=Path("docs/migration.md"),
        line_number=12,
        line_text="CNT-OLD was decommissioned in v3.",
        matched_term="CNT-OLD",
        delta_rel=Path("eidos/deltas/dlt-live.adoc"),
        allowed_reasons=[],
        prev_line="",
    )
    assert doc_rationale_finding.classification == "documentation_rationale" and doc_rationale_finding.is_approved


# ---------------------------------------------------------------------------
# Task 2.4: src/eidos/vcs/snapshot.py coverage
# ---------------------------------------------------------------------------


def test_snapshot_edge_cases_and_onboarding_governance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover snapshot.py error handlers, tar/symlink fallbacks, Windows remap, and onboarding edge cases."""
    # _is_available_symlink_placeholder: OSError from sibling.exists()
    dest = tmp_path / "dest_link"
    real_exists = Path.exists

    def _err_exists(self: Path, *args: Any, **kwargs: Any) -> bool:
        if self.name == "__eidos_outside_symlink__":
            raise OSError("stat failed")
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", _err_exists)
    assert _is_available_symlink_placeholder(dest, "__eidos_outside_symlink__", frozenset()) is False
    monkeypatch.undo()

    # _symlink_needs_neutralization: os.readlink raises OSError when is_neutralized=True
    if os.name != "nt":
        snap_root = tmp_path / "snap_readlink"
        snap_root.mkdir()
        target_f = _write(snap_root / "a.txt", "hi\n")
        sym_f = snap_root / "link_a"
        sym_f.symlink_to("a.txt")
        monkeypatch.setattr(os, "readlink", lambda _p: (_ for _ in ()).throw(OSError("readlink err")))
        assert _symlink_needs_neutralization(sym_f, snap_root.resolve(), is_neutralized=True) is True
        monkeypatch.undo()
        assert target_f.exists()

    # _safe_extract_member: traversal member name and symlinked parent dir re-raise
    class _StubTar:
        def extract(self, member: tarfile.TarInfo, path: Path, filter: str = "data") -> None:
            raise tarfile.LinkOutsideDestinationError(member, "/etc/passwd")

    extract_root = tmp_path / "extract_root"
    extract_root.mkdir()
    trav_member = tarfile.TarInfo("../bad_link")
    trav_member.type = tarfile.SYMTYPE
    trav_member.linkname = "/etc/passwd"
    with pytest.raises(tarfile.LinkOutsideDestinationError):
        _safe_extract_member(cast(tarfile.TarFile, _StubTar()), trav_member, extract_root, extract_root.resolve())

    if os.name != "nt":
        real_dir = extract_root / "real_dir"
        real_dir.mkdir()
        (extract_root / "sym_parent").symlink_to(real_dir)
        sym_parent_member = tarfile.TarInfo("sym_parent/bad_link")
        sym_parent_member.type = tarfile.SYMTYPE
        sym_parent_member.linkname = "/etc/passwd"
        with pytest.raises(tarfile.LinkOutsideDestinationError):
            _safe_extract_member(
                cast(tarfile.TarFile, _StubTar()), sym_parent_member, extract_root, extract_root.resolve()
            )

    # _materialize_head_snapshot: newline in sub_rel, subprocess OSError, checkout failure, bad ls-tree path,
    # final verification pass (symlink still-bad + os.symlink OSError), and outer OSError cleanup
    git_repo = tmp_path / "snap_git"
    _init_git_repo(git_repo)
    _write(
        git_repo / "eidos" / "system.adoc", "---\ntype: product/system\nid: SYS-S\ntitle: S\nstatus: active\n---\n= S\n"
    )
    if os.name != "nt":
        (git_repo / "out_sym").symlink_to("/etc/passwd")
    subprocess.run(["git", "add", "."], cwd=git_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=git_repo, check=True)

    # Newline in repo_root relative to git_root
    if os.name != "nt":
        bad_sub = git_repo / "sub\nline"
        assert _materialize_head_snapshot(git_repo, bad_sub, bad_sub / "eidos", "eidos", "HEAD") is None

    # subprocess.run raising OSError on rev-parse / _head_tree_has_symlink / _load_head_commit_config
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))
    assert _materialize_head_snapshot(git_repo, git_repo, git_repo / "eidos", "eidos", "HEAD") is None
    assert _head_tree_has_symlink(git_repo, "HEAD", "", "out_sym") is False
    cfg_oserr = _load_head_commit_config(git_repo, git_repo, "eidos", "HEAD")
    assert cfg_oserr is not None
    monkeypatch.undo()

    # _load_head_commit_config when git show returns str stdout
    real_run = subprocess.run

    def _str_show_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if "ls-tree" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"100644 blob abcdef\teidos/eidos.yaml\0", stderr=b"")
        if "show" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="version: 1\n", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _str_show_run)
    cfg_str = _load_head_commit_config(git_repo, git_repo, "eidos", "HEAD")
    assert cfg_str is not None
    monkeypatch.undo()

    # checkout-index failing -> cleans up tmp_dir and returns None
    def _fail_checkout_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if "checkout-index" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"checkout fail")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fail_checkout_run)
    assert _materialize_head_snapshot(git_repo, git_repo, git_repo / "eidos", "eidos", "HEAD") is None
    monkeypatch.undo()

    # Final verification pass in _materialize_head_snapshot (and skipping '../bad' symlink record from ls-tree)
    if os.name != "nt":

        def _inject_bad_sym_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
            if "update-index" in cmd and isinstance(kwargs.get("input"), bytes):
                kwargs = {**kwargs, "input": kwargs["input"].replace(b"../bad_sym\0", b"")}
            res = real_run(cmd, *args, **kwargs)
            if "ls-tree" in cmd and res.returncode == 0:
                extra = b"120000 blob 0000000000000000000000000000000000000000\t../bad_sym\0"
                return subprocess.CompletedProcess(cmd, 0, stdout=res.stdout + extra, stderr=res.stderr)
            return res

        # Case A: final pass os.symlink succeeds, then _symlink_needs_neutralization still returns True -> write_text
        call_idx = {"n": 0}

        def _always_need_on_final(_sym: Path, _snap: Path, *, is_neutralized: bool) -> bool:
            call_idx["n"] += 1
            # First call is inside loop (return False to exit loop immediately), subsequent calls are final pass!
            return call_idx["n"] >= 2

        monkeypatch.setattr(subprocess, "run", _inject_bad_sym_run)
        monkeypatch.setattr(snapshot_mod, "_symlink_needs_neutralization", _always_need_on_final)
        td_a = _materialize_head_snapshot(git_repo, git_repo, git_repo / "eidos", "eidos", "HEAD")
        assert td_a is not None
        assert (Path(td_a.name) / "out_sym").read_text(encoding="utf-8") == "__eidos_outside_symlink__\n"
        td_a.cleanup()

        # Case B: final pass os.symlink raises OSError -> write_text fallback
        call_idx["n"] = 0
        real_symlink = os.symlink
        sym_calls = {"n": 0}

        def _fail_second_symlink(src: str, dst: Any, *args: Any, **kwargs: Any) -> None:
            sym_calls["n"] += 1
            if sym_calls["n"] >= 2:
                raise OSError("symlink denied")
            return real_symlink(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "symlink", _fail_second_symlink)
        td_b = _materialize_head_snapshot(git_repo, git_repo, git_repo / "eidos", "eidos", "HEAD")
        assert td_b is not None
        assert (Path(td_b.name) / "out_sym").read_text(encoding="utf-8") == "__eidos_outside_symlink__\n"
        td_b.cleanup()

        # Case C: outer OSError inside try block -> cleanup and return None
        monkeypatch.setattr(os, "symlink", real_symlink)
        monkeypatch.setattr(
            snapshot_mod,
            "_symlink_needs_neutralization",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("outer boom")),
        )
        assert _materialize_head_snapshot(git_repo, git_repo, git_repo / "eidos", "eidos", "HEAD") is None
        monkeypatch.undo()

    # _remap_snapshot_str with Windows-style backslash path representation
    class _WinStylePath:
        def resolve(self) -> _WinStylePath:
            return self

        def as_posix(self) -> str:
            return "C:/tmp/snap"

        def __str__(self) -> str:
            return r"C:\tmp\snap"

    remapped = _remap_snapshot_str(
        r"Error in C:\tmp\snap\eidos\system.adoc at C:\tmp\snap", cast(Path, _WinStylePath())
    )
    assert remapped == r"Error in eidos\system.adoc at ."

    # _validate_onboarding_governance: absolute paths inside & outside repo_root, disk fallback, find_managed_block,
    # and malformed incomplete CLAUDE.md marker
    ob_repo = tmp_path / "ob_repo"
    _write(ob_repo / ".agents" / "skills" / "eidos" / "SKILL.md", "---\nname: eidos\ndescription: Eidos\n---\n")
    _write(ob_repo / ".claude" / "skills" / "eidos" / "SKILL.md", "---\nname: eidos\ndescription: Eidos\n---\n")
    _write(
        ob_repo / "AGENTS.md",
        "<!-- eidos:begin agents-md -->\nManaged\n<!-- eidos:end agents-md -->\n",
    )
    _write(ob_repo / "CLAUDE.md", "<!-- eidos:begin claude-import\n")
    outside_agents = _write(tmp_path / "outside_ob" / "AGENTS.md", "# outside\n")

    def _fetch_versions(path_str: str) -> tuple[str | None, str | None]:
        low = path_str.lower()
        if low.endswith("claude.md"):
            # new_ob is None + effective_uncommitted=True triggers disk_text fallback (line 588)
            return ("<!-- eidos:begin claude-import -->\n@AGENTS.md\n<!-- eidos:end claude-import -->\n", None)
        if path_str == str(ob_repo / "AGENTS.md"):
            # new_ob differs from disk_text -> triggers find_managed_block (line 610)
            return (
                "<!-- eidos:begin agents-md -->\nOld\n<!-- eidos:end agents-md -->\n",
                "<!-- eidos:begin agents-md -->\nUpdated\n<!-- eidos:end agents-md -->\n",
            )
        return (None, "# outside\n")

    rep = ValidationReport()
    drifted = _validate_onboarding_governance(
        onboarding_files=[str(ob_repo / "AGENTS.md"), str(outside_agents), "CLAUDE.md"],
        repo_root=ob_repo.resolve(),
        eval_root=ob_repo.resolve(),
        effective_uncommitted=True,
        fetch_versions_fn=_fetch_versions,
        validation_report=rep,
    )
    assert drifted is True
    assert "CLAUDE.md" in rep.schema_errors
    assert any("incomplete or unclosed" in msg for msg in rep.schema_errors["CLAUDE.md"])
