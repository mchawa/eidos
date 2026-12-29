"""Wave 2 regression tests for Group D: LANG-1..11, VCS-4/LANG-8, VCS-2 label dedup, and Mini-Refactor #4c."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from eidos.core.index.ast_diff import (
    classify_design_changes,
    diff_public_symbols,
)
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.languages import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
    get_language_adapter,
    get_language_adapter_by_name,
    summarize_language_capabilities,
)
from eidos.core.index.languages import dotnet as dotnet_lang
from eidos.core.index.languages import go as go_lang
from eidos.core.index.languages import js_ts as js_ts_lang
from eidos.core.index.languages import jvm as jvm_lang
from eidos.core.index.languages import rust as rust_lang
from eidos.core.index.sync import sync_index
from eidos.core.index.sync.analysis_coverage import (
    _check_php,
    _derive_local_ns_prefixes,
    collect_analysis_coverage,
)
from eidos.core.index.sync.polyglot_imports import (
    PolyglotImportContext,
    collect_unresolved_js_ts_imports,
)
from eidos.core.lifecycle.initializer import init_repository
from tests.test_phase2_equivalence_invariants import _snapshot_index_tables


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _git(repo: Path, *args: str, ts: int | None = None) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Wave2 Test",
        "GIT_AUTHOR_EMAIL": "wave2@eidos.dev",
        "GIT_COMMITTER_NAME": "Wave2 Test",
        "GIT_COMMITTER_EMAIL": "wave2@eidos.dev",
    }
    if ts is not None:
        stamp = f"{ts} +0000"
        env["GIT_AUTHOR_DATE"] = stamp
        env["GIT_COMMITTER_DATE"] = stamp
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_git_eidos_repo(repo: Path, title: str = "Wave2 Repo") -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Wave2 Test")
    _git(repo, "config", "user.email", "wave2@eidos.dev")
    _git(repo, "config", "commit.gpgsign", "false")
    init_repository(repo, title=title)
    ed = repo / "eidos"
    _write(
        ed / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
    )
    return ed


def _container_md(cid: str, title: str, source_paths: list[str]) -> str:
    sp = "\n".join(f'  - "{p}"' for p in source_paths)
    return (
        "---\n"
        "type: tech/container\n"
        f"id: {cid}\n"
        f"title: {title}\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: Polyglot\n"
        "domain: DOM-CORE\n"
        "source_path:\n"
        f"{sp}\n"
        "---\n"
        f"# {title}\n"
    )


# ---------------------------------------------------------------------------
# VCS-4 + LANG-8: Cross-language structural-member scope/visibility + Rust tuple visibility
# ---------------------------------------------------------------------------


def test_vcs4_lang8_go_local_and_unexported_structs_do_not_shadow_top_level() -> None:
    old = (
        "package cfg\n\n"
        "type Config struct {\n"
        "    Port int\n"
        "}\n\n"
        "type unexported struct {\n"
        "    Hidden int\n"
        "}\n\n"
        "func helper() {\n"
        "    type Config struct {\n"
        "        LocalOnly string\n"
        "    }\n"
        "    _ = Config{}\n"
        "}\n"
    )
    new_pub = old.replace("    Port int\n", "    Port int\n    Host string\n")
    diff_pub = diff_public_symbols(old, new_pub, "cfg.go")
    assert ("struct", "", "Config") in diff_pub.changed

    new_local_only = old.replace("LocalOnly string", "LocalChanged int")
    diff_local = diff_public_symbols(old, new_local_only, "cfg.go")
    assert not diff_local

    members = go_lang.extract_go_structural_members(old, ".go")
    assert members == {("struct", "", "Config"): "Port int"}


def test_vcs4_lang8_rust_scope_test_mod_and_tuple_struct_visibility() -> None:
    old = (
        "pub struct Config {\n"
        "    pub port: u16,\n"
        "}\n\n"
        "pub enum Mode {\n"
        "    Fast,\n"
        "    Slow,\n"
        "}\n\n"
        "struct PrivateOnly {\n"
        "    pub ignored: u8,\n"
        "}\n\n"
        "fn local_helper() {\n"
        "    pub struct Config { pub x: i32 }\n"
        "}\n\n"
        "mod private_mod {\n"
        "    pub struct Config { pub y: i32 }\n"
        "    pub enum Mode { Hidden }\n"
        "}\n\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    pub struct Config { pub mock: bool }\n"
        "    pub enum Mode { Mock }\n"
        "}\n\n"
        "pub mod nested_pub {\n"
        "    pub struct Config { pub nested: bool }\n"
        "    pub enum Mode { Nested }\n"
        "}\n"
    )
    new_pub = old.replace("pub port: u16,", "pub port: u16,\n    pub host: String,")
    assert ("struct", "", "Config") in diff_public_symbols(old, new_pub, "src/lib.rs").changed

    new_enum = old.replace("    Slow,\n", "    Slow,\n    Turbo,\n")
    assert ("enum", "", "Mode") in diff_public_symbols(old, new_enum, "src/lib.rs").changed

    new_test_only = old.replace("pub mock: bool", "pub mock: String")
    assert not diff_public_symbols(old, new_test_only, "src/lib.rs")

    # Tuple struct field visibility (LANG-8): pub -> pub(crate) -> private MUST produce structural diff
    t_pub = "pub struct Token(pub String);\n"
    t_crate = "pub struct Token(pub(/* restricted */ crate) String);\n"
    t_priv = "pub struct Token(String);\n"
    assert rust_lang.extract_rust_structural_members(t_pub, ".rs") == {("struct", "", "Token"): "0: pub String"}
    assert rust_lang.extract_rust_structural_members(t_crate, ".rs") == {
        ("struct", "", "Token"): "0: pub(crate) String"
    }
    assert rust_lang.extract_rust_structural_members(t_priv, ".rs") == {}
    assert ("struct", "", "Token") in diff_public_symbols(t_pub, t_crate, "src/lib.rs").changed
    assert ("struct", "", "Token") in diff_public_symbols(t_crate, t_priv, "src/lib.rs").changed


def test_vcs4_lang8_ts_local_and_non_exported_classes_do_not_shadow() -> None:
    old = (
        "export class Config {\n"
        "  port: number = 80;\n"
        "}\n\n"
        "export enum Status { Active, Paused }\n\n"
        "class ConfigLocal {\n"
        "  secret: string = 'x';\n"
        "}\n\n"
        "function testHelper() {\n"
        "  class Config {\n"
        "    mock: boolean = true;\n"
        "  }\n"
        "  enum Status { Mock }\n"
        "  return { Config, Status };\n"
        "}\n\n"
        "namespace HiddenNs {\n"
        "  export enum Status { Hidden }\n"
        "}\n"
    )
    new_pub = old.replace("  port: number = 80;\n", "  port: number = 80;\n  host: string = 'localhost';\n")
    assert ("class", "", "Config") in diff_public_symbols(old, new_pub, "src/cfg.ts").changed

    new_enum = old.replace("Active, Paused", "Active, Paused, Retired")
    assert ("enum", "", "Status") in diff_public_symbols(old, new_enum, "src/cfg.ts").changed

    new_local_only = old.replace("mock: boolean = true;", "mock: string = 'changed';")
    assert not diff_public_symbols(old, new_local_only, "src/cfg.ts")

    members = js_ts_lang.extract_js_ts_structural_members(old, ".ts")
    assert ("class", "", "ConfigLocal") not in members
    assert ("enum", "HiddenNs", "Status") not in members
    assert members[("class", "", "Config")] == "port: number"
    assert members[("enum", "", "Status")] == "Active; Paused"


def test_vcs4_lang8_csharp_and_java_nested_private_enums_do_not_shadow() -> None:
    cs_old = (
        "public enum Mode { Fast, Slow }\n"
        "internal class InternalWrap {\n"
        "    public enum Mode { Hidden }\n"
        "    private enum InnerPrivate { A }\n"
        "}\n"
        "public class PublicWrap {\n"
        "    private enum Mode { Secret }\n"
        "    public enum Mode { NestedPublic }\n"
        "    public enum NestedExposed { On, Off }\n"
        "    public void Run() { }\n"
        "}\n"
    )
    cs_new = cs_old.replace("Fast, Slow", "Fast, Turbo, Ultra")
    assert ("enum", "", "Mode") in diff_public_symbols(cs_old, cs_new, "Mode.cs").changed
    cs_members = dotnet_lang.extract_dotnet_structural_members(cs_old, ".cs")
    assert cs_members[("enum", "", "Mode")] == "Fast; Slow"
    assert cs_members[("enum", "", "NestedExposed")] == "On; Off"
    assert ("enum", "", "InnerPrivate") not in cs_members

    java_old = (
        "public enum Mode { Fast, Slow }\n"
        "class PkgHelper {\n"
        "    private enum Mode { X }\n"
        "    public enum Mode { HiddenPkg }\n"
        "}\n"
        "public class PubHelper {\n"
        "    private enum Mode { Priv }\n"
        "    protected enum ProtEnum { P }\n"
        "    enum PkgNested { Q }\n"
        "    public enum Mode { NestedPub }\n"
        "    public enum NestedExposed { Alpha, Beta }\n"
        "    void f() {\n"
        "        enum LocalOnly { L }\n"
        "    }\n"
        "}\n"
        "public interface PubApi {\n"
        "    enum IfaceEnum { Yes, No }\n"
        "}\n"
    )
    java_new = java_old.replace("Fast, Slow", "Fast, Turbo, Ultra")
    assert ("enum", "", "Mode") in diff_public_symbols(java_old, java_new, "Mode.java").changed
    java_members = jvm_lang.extract_jvm_structural_members(java_old, ".java")
    assert java_members[("enum", "", "Mode")] == "Fast; Slow"
    assert java_members[("enum", "", "NestedExposed")] == "Alpha; Beta"
    assert java_members[("enum", "", "IfaceEnum")] == "Yes; No"
    assert ("enum", "", "ProtEnum") not in java_members
    assert ("enum", "", "PkgNested") not in java_members
    assert ("enum", "", "LocalOnly") not in java_members


def test_vcs2_classify_design_changes_deduplicates_labels() -> None:
    old_tsx = (
        "export interface ButtonProps { label: string; }\nexport function Button(p: ButtonProps) { return p.label; }\n"
    )
    new_tsx = "export interface ButtonProps { label: string; size: 'sm' | 'lg'; }\nexport function Button(p: ButtonProps) { return p.label + p.size; }\n"
    cat, reasons = classify_design_changes(old_tsx, new_tsx, "src/Button.tsx")
    assert cat == "ui_contract"
    assert reasons == ["component Props contracts changed: ButtonProps"]

    cat_css, reasons_css = classify_design_changes(
        ":root { --color-bg: #fff; }\n",
        ":root { --color-bg: #000; }\n",
        "src/tokens.css",
    )
    assert cat_css == "token"
    assert reasons_css == ["design token declarations changed: prop:--color-bg"]


# ---------------------------------------------------------------------------
# LANG-9: LanguageAdapter capability truth & zero overlap with unanalyzed_owned_files
# ---------------------------------------------------------------------------


def test_lang9_adapter_capability_truth_and_per_extension_effective_capabilities(tmp_path: Path) -> None:
    """INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH (LANG-9): LanguageAdapterSpec extensions and effective_capabilities stay truthful with zero covered/unanalyzed overlap."""
    # Unanalyzed extensions (.sql, .pyi, .csx) are not mapped to AST-symbol adapters
    for ext in (".sql", ".pyi", ".csx"):
        assert get_language_adapter(ext) is None

    # Synthetic adapter with structural_members=True but extractor=None normalizes honestly via effective_capabilities()
    bad_spec = LanguageAdapterSpec(
        name="synthetic",
        display_name="Synthetic",
        tier=CapabilityTier.TIER_2_SYNTACTIC,
        extensions=frozenset({".syn"}),
        capabilities=LanguageCapabilities(ast_symbols=True, structural_members=True),
        structural_member_extractor=None,
    )
    assert bad_spec.effective_capabilities().structural_members is False

    # Kotlin-only vs Java structural_members honesty
    kt_only = summarize_language_capabilities(["src/App.kt", "src/Build.kts"])
    assert kt_only["languages"][0]["name"] == "jvm"
    assert kt_only["languages"][0]["capabilities"]["structural_members"] is False
    assert kt_only["languages"][0]["capabilities"]["unresolved_import_diagnostics"] is True

    java_summary = summarize_language_capabilities(["src/Order.java"])
    assert java_summary["languages"][0]["capabilities"]["structural_members"] is True

    # JS-only vs TS structural_members honesty
    js_only = summarize_language_capabilities(["src/index.js", "src/util.mjs"])
    assert js_only["languages"][0]["capabilities"]["structural_members"] is False
    ts_summary = summarize_language_capabilities(["src/index.ts"])
    assert ts_summary["languages"][0]["capabilities"]["structural_members"] is True

    # IaC adapter honesty + non-opted-in YAML never double-counted as covered & unanalyzed
    iac_ad = get_language_adapter_by_name("iac")
    assert iac_ad is not None and iac_ad.capabilities.structural_members is False
    ruby_ad = get_language_adapter_by_name("ruby")
    assert ruby_ad is not None and ruby_ad.capabilities.unresolved_import_diagnostics is True

    repo = tmp_path / "lang9_repo"
    ed = _init_git_eidos_repo(repo)
    _write(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")
    _write(repo / "src" / "stubs.pyi", "def run() -> int: ...\n")
    _write(repo / "scripts" / "tool.csx", 'Console.WriteLine("hi");\n')
    _write(repo / "db" / "001.sql", "CREATE TABLE t (id INT);\n")
    _write(repo / "configs" / "plain.yaml", "foo: bar\n")
    _write(repo / "infra" / "main.tf", 'resource "aws_s3_bucket" "b" {}\n')
    _write(
        ed / "architecture" / "containers" / "cnt-app.md",
        _container_md("CNT-APP", "App", ["src", "scripts", "db", "configs", "infra"]),
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init lang9")

    idx = ArchitecturalIndex(db_path=ed / ".cache" / "index.db", repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        cov = collect_analysis_coverage(repo, conn=idx._get_connection(), eidos_dir=ed)
    finally:
        idx.close()

    # Covered: src/app.py (.py) + infra/main.tf (.tf) + configs/plain.yaml (indexed .yaml) = 3
    # Unanalyzed: db/001.sql, scripts/tool.csx, src/stubs.pyi = 3 (ZERO overlap!)
    lct = cov["language_capability_tiers"]
    uof = cov["unanalyzed_owned_files"]
    assert lct["covered_files"] == 3
    assert uof["count"] == 3
    assert lct["covered_files"] + lct["unmapped_file_count"] == lct["total_files"]
    assert uof["by_extension"] == {".csx": 1, ".pyi": 1, ".sql": 1}
    assert lct["unmapped_extensions"] == {".csx": 1, ".pyi": 1, ".sql": 1}

    # Explicit unindexed YAML is excluded from covered_files so covered & unanalyzed never contradict
    cov_unindexed_yaml = collect_analysis_coverage(
        repo,
        owned_files=["src/app.py", "configs/unindexed.yaml", "db/001.sql"],
    )
    assert cov_unindexed_yaml["language_capability_tiers"]["covered_files"] == 1
    assert cov_unindexed_yaml["language_capability_tiers"]["unmapped_extensions"] == {".sql": 1, ".yaml": 1}
    assert cov_unindexed_yaml["unanalyzed_owned_files"]["by_extension"] == {".sql": 1, ".yaml": 1}


# ---------------------------------------------------------------------------
# LANG-1..5: Incremental-vs-Force Sync Equivalence
# ---------------------------------------------------------------------------


def test_lang1_non_head_ref_marks_cochange_dirty_and_updates_last_head_sha(tmp_path: Path) -> None:
    repo = tmp_path / "lang1_repo"
    ed = _init_git_eidos_repo(repo)
    _write(ed / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/a/**"]))
    _write(ed / "architecture" / "containers" / "cnt-b.md", _container_md("CNT-B", "B", ["src/b/**"]))
    _write(repo / "src" / "a" / "x.py", "def x(): return 0\n")
    _write(repo / "src" / "b" / "y.py", "def y(): return 0\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init", ts=1_760_000_000)

    # Build >=5 commits so co-change status == 'ok'
    ts = 1_760_000_000
    for i in range(1, 6):
        ts += 3600
        _write(repo / "src" / "a" / "x.py", f"def x(): return {i}\n")
        _write(repo / "src" / "b" / "y.py", f"def y(): return {i}\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", f"c{i}", ts=ts)
    c1 = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # Create commit c2 on a side branch, then checkout c1 so working HEAD == c1 != c2
    _git(repo, "checkout", "-q", "-b", "feature")
    ts += 3600
    _write(repo / "src" / "a" / "x.py", "def x(): return 99\n")
    _write(repo / "src" / "b" / "y.py", "def y(): return 99\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "c2", ts=ts)
    c2 = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "-q", "main")
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == c1

    idx = ArchitecturalIndex(db_path=ed / ".cache" / "index.db", repo_root=repo, eidos_dir=ed)
    try:
        sync_index(idx, force=True, git_repo_root=repo, head_ref=c1)
        st1 = sync_index(idx, force=False, git_repo_root=repo, head_ref=c2)
        assert st1.was_clean is False
        last_sha = (
            idx._get_connection()
            .execute("SELECT value FROM git_cochange_state WHERE key = 'last_head_sha';")
            .fetchone()[0]
        )
        assert last_sha == c2
        # Repeat with same head_ref=c2 -> clean!
        st2 = sync_index(idx, force=False, git_repo_root=repo, head_ref=c2)
        assert st2.was_clean is True
    finally:
        idx.close()


def test_lang2_cochange_window_rollover_evicts_expired_commits(tmp_path: Path) -> None:
    repo = tmp_path / "lang2_repo"
    ed = _init_git_eidos_repo(repo)
    _write(ed / "eidos.yaml", "version: 1\ncontext:\n  cochange:\n    window_commits: 8\n")
    _write(ed / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/a/**"]))
    _write(ed / "architecture" / "containers" / "cnt-b.md", _container_md("CNT-B", "B", ["src/b/**"]))
    _write(ed / "architecture" / "containers" / "cnt-c.md", _container_md("CNT-C", "C", ["src/c/**"]))
    _write(ed / "architecture" / "containers" / "cnt-d.md", _container_md("CNT-D", "D", ["src/d/**"]))

    # 4 co-change commits (a, b) + 4 unrelated commits (d) -> lift = 2.0 >= 1.5, count = 4 >= 3 -> projected edge!
    ts = 1_760_000_000
    for i in range(1, 5):
        ts += 3600
        _write(repo / "src" / "a" / "x.py", f"def x(): return {i}\n")
        _write(repo / "src" / "b" / "y.py", f"def y(): return {i}\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", f"pair {i}", ts=ts)
    for k in range(1, 5):
        ts += 3600
        _write(repo / "src" / "d" / "w.py", f"def w(): return {k}\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", f"base filler {k}", ts=ts)

    idx_inc = ArchitecturalIndex(db_path=tmp_path / "inc.db", repo_root=repo, eidos_dir=ed)
    try:
        idx_inc.sync(force=True)
        # Verify cochange edge exists before rollover
        edges_before = (
            idx_inc._get_connection()
            .execute("SELECT source_id, target_id FROM edges WHERE provenance = 'git_cochange';")
            .fetchall()
        )
        assert len(edges_before) >= 1

        # Push 2 commits touching only src/c/z.py so the 2 oldest (a, b) commits roll out (count 4 -> 2 < min_support=3)
        for j in range(1, 3):
            ts += 3600
            _write(repo / "src" / "c" / "z.py", f"def z(): return {j}\n")
            _git(repo, "add", ".")
            _git(repo, "commit", "-q", "-m", f"filler {j}", ts=ts)

        idx_inc.sync(force=False)
        inc_snap = _snapshot_index_tables(idx_inc._get_connection())
    finally:
        idx_inc.close()

    idx_force = ArchitecturalIndex(db_path=tmp_path / "force.db", repo_root=repo, eidos_dir=ed)
    try:
        idx_force.sync(force=True)
        force_snap = _snapshot_index_tables(idx_force._get_connection())
    finally:
        idx_force.close()

    assert inc_snap["git_cochange_pairs"] == force_snap["git_cochange_pairs"]
    assert inc_snap["edges"] == force_snap["edges"]
    assert not any(e[3] == "git_cochange" for e in inc_snap["edges"])
    pair_counts = {(r[0], r[1]): r[2] for r in inc_snap["git_cochange_pairs"]}
    assert pair_counts[("src/a/x.py", "src/b/y.py")] == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks required")
def test_lang3_symlinked_test_file_edit_does_not_leak_duplicate_row(tmp_path: Path) -> None:
    repo = tmp_path / "lang3_repo"
    ed = _init_git_eidos_repo(repo)
    _write(ed / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/**"]))
    _write(repo / "src" / "app.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
    real_test = _write(repo / "other" / "test_real.py", "def test_one():\n    assert 1 == 1\n")
    link_test = repo / "tests" / "test_link.py"
    link_test.parent.mkdir(parents=True, exist_ok=True)
    link_test.symlink_to(Path("..") / "other" / "test_real.py")

    idx_inc = ArchitecturalIndex(db_path=tmp_path / "inc.db", repo_root=repo, eidos_dir=ed)
    try:
        idx_inc.sync(force=True)
        prev_m = real_test.stat().st_mtime
        _write(real_test, "def test_one():\n    assert 2 == 2\n")
        os.utime(real_test, (prev_m + 5.0, prev_m + 5.0))
        idx_inc.sync(force=False)
        inc_snap = _snapshot_index_tables(idx_inc._get_connection())
    finally:
        idx_inc.close()

    idx_force = ArchitecturalIndex(db_path=tmp_path / "force.db", repo_root=repo, eidos_dir=ed)
    try:
        idx_force.sync(force=True)
        force_snap = _snapshot_index_tables(idx_force._get_connection())
    finally:
        idx_force.close()

    assert ("other/test_real.py", "code/test") not in inc_snap["indexed_files"]
    assert ("tests/test_link.py", "code/test") in inc_snap["indexed_files"]
    assert inc_snap == force_snap


def test_lang4_spec_only_parametrized_test_binding_edit_prunes_stale_edge(tmp_path: Path) -> None:
    repo = tmp_path / "lang4_repo"
    ed = _init_git_eidos_repo(repo)
    _write(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")
    _write(
        repo / "tests" / "test_app.py",
        "import pytest\n\n"
        '@pytest.mark.parametrize("case", ["case1", "case2"])\n'
        "def test_bar(case):\n"
        '    """INV-W2-APP-001"""\n'  # eidos:fixture
        '    assert case in ("case1", "case2")\n\n'
        "def test_baz():\n"
        '    """INV-W2-APP-001"""\n'  # eidos:fixture
        "    assert True\n",
    )

    def _write_spec(binding: str | None) -> None:
        tb = f"    test_binding: {binding}\n" if binding else ""
        _write(
            ed / "architecture" / "containers" / "cnt-app.md",
            "---\n"
            "type: tech/container\n"
            "id: CNT-APP\n"
            "title: App\n"
            "status: active\n"
            "container_type: library\n"
            "runtime: Python\n"
            "domain: DOM-CORE\n"
            "source_path:\n"
            '  - "src/**"\n'
            "invariants:\n"
            "  - id: INV-W2-APP-001\n"  # eidos:fixture
            "    rule: App invariant remains covered.\n"
            f"{tb}"
            "---\n"
            "# App\n",
        )

    _write_spec("tests/test_app.py::test_bar[case1]")
    idx_inc = ArchitecturalIndex(db_path=tmp_path / "inc.db", repo_root=repo, eidos_dir=ed)
    try:
        idx_inc.sync(force=True)
        for idx_i, next_binding in enumerate(("tests/test_app.py::test_baz", "tests/test_app.py::test_missing", None)):
            _write_spec(next_binding)
            idx_inc.sync(force=False)
            inc_snap = _snapshot_index_tables(idx_inc._get_connection())

            idx_force = ArchitecturalIndex(db_path=tmp_path / f"force_{idx_i}.db", repo_root=repo, eidos_dir=ed)
            try:
                idx_force.sync(force=True)
                force_snap = _snapshot_index_tables(idx_force._get_connection())
            finally:
                idx_force.close()

            assert inc_snap == force_snap
            assert not any(
                e[0] == "tests/test_app.py::test_bar[case1]" and e[2] == "asserts" for e in inc_snap["edges"]
            )
    finally:
        idx_inc.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks required")
def test_lang5_symlink_retarget_with_equal_mtime_triggers_incremental_resync(tmp_path: Path) -> None:
    repo = tmp_path / "lang5_repo"
    ed = _init_git_eidos_repo(repo)
    _write(ed / "architecture" / "containers" / "cnt-a.md", _container_md("CNT-A", "A", ["src/**"]))
    fa = _write(repo / "other" / "a.py", "def func_a() -> int:\n    return 1\n")
    fb = _write(repo / "other" / "b.py", "def func_b() -> int:\n    return 2\n")
    equal_ts = 1_760_000_123.0
    os.utime(fa, (equal_ts, equal_ts))
    os.utime(fb, (equal_ts, equal_ts))

    link = repo / "src" / "link.py"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(Path("..") / "other" / "a.py")

    idx_inc = ArchitecturalIndex(db_path=tmp_path / "inc.db", repo_root=repo, eidos_dir=ed)
    try:
        idx_inc.sync(force=True)
        # Retarget symlink to b.py which has the EXACT SAME mtime
        link.unlink()
        link.symlink_to(Path("..") / "other" / "b.py")
        dirty, updates, _ = idx_inc.is_dirty()
        assert dirty is True
        assert any(p.name == "link.py" for p in updates)

        idx_inc.sync(force=False)
        assert idx_inc.is_dirty() == (False, [], [])
        inc_snap = _snapshot_index_tables(idx_inc._get_connection())
    finally:
        idx_inc.close()

    idx_force = ArchitecturalIndex(db_path=tmp_path / "force.db", repo_root=repo, eidos_dir=ed)
    try:
        idx_force.sync(force=True)
        force_snap = _snapshot_index_tables(idx_force._get_connection())
    finally:
        idx_force.close()

    syms = {r[1] for r in inc_snap["code_symbols"] if r[0] == "src/link.py"}
    assert "func_b" in syms and "func_a" not in syms
    assert inc_snap == force_snap


# ---------------------------------------------------------------------------
# LANG-6, 7, 10, 11: Analysis Coverage & Unresolved Import Accuracy
# ---------------------------------------------------------------------------


def test_lang6_rust_self_super_jvm_wildcards_and_python_pep420_no_false_positives(tmp_path: Path) -> None:
    repo = tmp_path / "lang6_repo"
    ed = _init_git_eidos_repo(repo)

    # 1. Rust non-root self::Helper + inline mod super::Helper + genuine unresolved self::missing::X
    _write(repo / "crates" / "app" / "Cargo.toml", '[package]\nname = "app"\nversion = "0.1.0"\n')
    _write(repo / "crates" / "app" / "src" / "lib.rs", "pub mod handler;\n")
    _write(
        repo / "crates" / "app" / "src" / "handler.rs",
        "pub struct Helper;\n"
        "use self::Helper;\n"
        "mod inner {\n"
        "    use super::Helper;\n"
        "    pub fn run(_h: Helper) {}\n"
        "}\n",
    )

    # 2. Java static wildcard + Kotlin class wildcard
    _write(
        repo / "jvm" / "com" / "acme" / "MathUtil.java",
        "package com.acme;\npublic class MathUtil { public static int add(int a, int b) { return a + b; } }\n",
    )
    _write(
        repo / "jvm" / "com" / "acme" / "Caller.java",
        "package com.acme;\nimport static com.acme.MathUtil.*;\npublic class Caller {}\n",
    )
    _write(
        repo / "jvm" / "com" / "acme" / "KtUtil.kt",
        "package com.acme\nobject KtUtil { fun go() = 1 }\n",
    )
    _write(
        repo / "jvm" / "com" / "acme" / "KtCaller.kt",
        "package com.acme\nimport com.acme.KtUtil.*\nclass KtCaller\n",
    )

    # 3. Python PEP 420 implicit namespace package (NO __init__.py)
    _write(repo / "src" / "ns_pkg" / "alpha.py", "def f() -> int:\n    return 1\n")
    _write(repo / "src" / "ns_pkg" / "beta.py", "from . import alpha\ndef g() -> int:\n    return alpha.f()\n")
    _write(
        repo / "src" / "ns_pkg" / "sub" / "gamma.py",
        "from .. import alpha\ndef h() -> int:\n    return alpha.f()\n",
    )

    _write(
        ed / "architecture" / "containers" / "cnt-all.md",
        _container_md("CNT-ALL", "All", ["crates/app/src", "jvm", "src/ns_pkg"]),
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init lang6")

    idx = ArchitecturalIndex(db_path=ed / ".cache" / "index.db", repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        cov = collect_analysis_coverage(repo, conn=idx._get_connection(), eidos_dir=ed)
    finally:
        idx.close()

    ulib = cov["unresolved_local_imports_by_lang"]
    assert ulib["rust"]["unresolved_count"] == 0, ulib["rust"]
    assert ulib["jvm"]["unresolved_count"] == 0, ulib["jvm"]
    assert ulib["python"]["unresolved_count"] == 0, ulib["python"]


def test_lang7_jvm_and_dotnet_shared_umbrella_roots_no_third_party_false_positives(tmp_path: Path) -> None:
    repo = tmp_path / "lang7_repo"
    ed = _init_git_eidos_repo(repo)

    # Java under org.apache.myproj, com.google.mytool, io.github.alice.myapp importing 3P libs sharing root
    _write(
        repo / "jvm" / "org" / "apache" / "myproj" / "App.java",
        "package org.apache.myproj;\n"
        "import org.apache.commons.lang3.StringUtils;\n"
        "import org.apache.myproj.missing.Ghost;\n"
        "public class App {}\n",
    )
    _write(
        repo / "jvm" / "com" / "google" / "mytool" / "Tool.java",
        "package com.google.mytool;\nimport com.google.gson.Gson;\npublic class Tool {}\n",
    )
    _write(
        repo / "jvm" / "io" / "github" / "alice" / "myapp" / "Main.java",
        "package io.github.alice.myapp;\n"
        "import io.github.bob.OtherLib;\n"
        "import io.github.alice.otherproj.Util;\n"
        "public class Main {}\n",
    )

    # C# under Microsoft.MyApp, Azure.MySvc, Google.MyTool importing 3P libs sharing vendor root
    _write(
        repo / "dotnet" / "App.cs",
        "using Microsoft.AspNetCore.Mvc;\n"
        "using Microsoft.Extensions.Logging;\n"
        "using Microsoft.MyApp.Missing;\n"
        "namespace Microsoft.MyApp;\n"
        "public class App {}\n",
    )
    _write(
        repo / "dotnet" / "Cloud.cs",
        "using Azure.Storage.Blobs;\nusing Google.Protobuf;\nnamespace Azure.MySvc;\npublic class Cloud {}\n",
    )

    _write(
        ed / "architecture" / "containers" / "cnt-all.md",
        _container_md("CNT-ALL", "All", ["jvm", "dotnet"]),
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init lang7")

    idx = ArchitecturalIndex(db_path=ed / ".cache" / "index.db", repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        cov = collect_analysis_coverage(repo, conn=idx._get_connection(), eidos_dir=ed)
    finally:
        idx.close()

    ulib = cov["unresolved_local_imports_by_lang"]
    assert ulib["jvm"]["unresolved_count"] == 1
    assert ulib["jvm"]["sample_prefixes"] == ["org.apache.myproj."]
    assert "org.apache.myproj.missing.Ghost" in ulib["jvm"]["sample_locations"][0]

    assert ulib["dotnet"]["unresolved_count"] == 1
    assert ulib["dotnet"]["sample_prefixes"] == ["Microsoft.MyApp."]
    assert "Microsoft.MyApp.Missing" in ulib["dotnet"]["sample_locations"][0]

    # Direct unit test of bare umbrella root skipping & unlisted vendor single-package depth
    assert _derive_local_ns_prefixes({"org.apache": {"A.java"}}, "jvm", (".java",)) == frozenset()
    assert _derive_local_ns_prefixes({"Microsoft": {"A.cs"}}, "dotnet", (".cs",)) == frozenset()
    assert _derive_local_ns_prefixes({"com.vendor.onlyone": {"A.java"}}, "jvm", (".java",)) == frozenset(
        {"com.vendor.onlyone"}
    )


def test_lang10_explicit_owned_files_drives_unanalyzed_owned_files(tmp_path: Path) -> None:
    repo = tmp_path / "lang10_repo"
    ed = _init_git_eidos_repo(repo)
    _write(repo / "src" / "ok.py", "def ok() -> int:\n    return 1\n")
    _write(repo / "src" / "notes.txt", "hello\n")
    _write(repo / "other" / "raw.txt", "other\n")
    _write(ed / "architecture" / "containers" / "cnt-src.md", _container_md("CNT-SRC", "Src", ["src"]))
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init lang10")

    idx = ArchitecturalIndex(db_path=ed / ".cache" / "index.db", repo_root=repo, eidos_dir=ed)
    try:
        idx.sync(force=True)
        cov = collect_analysis_coverage(
            repo,
            conn=idx._get_connection(),
            eidos_dir=ed,
            owned_files=["other/raw.txt"],
        )
    finally:
        idx.close()

    assert cov["language_capability_tiers"]["total_files"] == 1
    assert cov["unanalyzed_owned_files"] == {
        "count": 1,
        "by_extension": {".txt": 1},
        "sample_files": ["other/raw.txt"],
    }


def test_lang11_php_psr0_empty_psr4_and_nuxt_virtual_imports(tmp_path: Path) -> None:
    repo = tmp_path / "lang11_repo"
    _write(repo / "lib" / "Legacy" / "Foo" / "Bar.php", "<?php\nclass Legacy_Foo_Bar {}\n")
    _write(repo / "lib" / "Vendor" / "Pkg" / "Sub" / "Cls.php", "<?php\nnamespace Vendor\\Pkg;\nclass Sub_Cls {}\n")
    _write(repo / "src" / "LocalOnly.php", "<?php\nclass LocalOnly {}\n")

    ctx = PolyglotImportContext(
        repo_root=repo,
        known_files=set(),
        module_to_file={},
        go_modules=[],
        go_files_by_dir={},
        rust_crates={},
        php_context={
            "declarations": {"app\\declared": {"src/Declared.php"}},
            "mappings": [
                ("Legacy_", "lib", "psr-0", repo),
                ("Vendor\\", "lib", "psr-0", repo),
                ("", "src", "psr-4", repo),
            ],
        },
        ns_to_files={},
        file_declared_ns={},
    )

    # PSR-0 underscore-to-slash (flat & namespaced)
    assert _check_php("app.php", "Legacy_Foo_Bar", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) is None
    assert _check_php("app.php", "Vendor\\Pkg\\Sub_Cls", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) is None
    assert _check_php("app.php", "Legacy_Missing_Cls", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) == "Legacy_"

    # Empty PSR-4 prefix resolves local files without flagging 3P packages
    assert _check_php("app.php", "LocalOnly", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) is None
    assert (
        _check_php(
            "app.php", "Symfony\\Component\\HttpFoundation\\Request", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})
        )
        is None
    )
    assert _check_php("app.php", "App\\Missing", ImportKind.PACKAGE, ctx, repo, frozenset({"app"})) == "App\\"

    # Nuxt virtual imports exempted identically in js_ts adapter & collect_unresolved_js_ts_imports
    for vspec in ("#imports", "#build/app.config", "#components", "#app", "#app/composables"):
        assert js_ts_lang.ADAPTER.classify_import_specifier(vspec) is ImportKind.VIRTUAL

    summary = collect_unresolved_js_ts_imports(
        repo,
        imports=[
            ("src/page.ts", "#imports", 1),
            ("src/page.ts", "#build/app.config", 2),
            ("src/page.ts", "#components", 3),
            ("src/page.ts", "#app", 4),
            ("src/page.ts", "#app/composables", 5),
            ("src/page.ts", "#utils/missing", 6),
        ],
        known_files=["src/page.ts"],
    )
    assert summary.unresolved_count == 1
    assert summary.sample_prefixes == ("#",)
    assert summary.sample_locations == ("src/page.ts:6 -> #utils/missing",)


def test_wave2_edge_branches_for_diff_coverage(tmp_path: Path) -> None:
    """Exercise remaining diff branches: PEP 420 known_files fallback, malformed/uncached asserts pruning, and Phase 6 symlink test retarget."""
    import sqlite3

    from eidos.core.index.sync.analysis_coverage import _check_python
    from eidos.core.index.sync.test_bindings_index import _prune_stale_synthetic_assert_edges

    # 1. PEP 420 relative import fallback via ctx.known_files when root is None
    ctx = PolyglotImportContext(
        repo_root=None,
        known_files={"src/ns_pkg/alpha.py", "src/ns_pkg/beta.py"},
        module_to_file={},
        go_modules=[],
        go_files_by_dir={},
        rust_crates={},
        php_context=None,
        ns_to_files={},
        file_declared_ns={},
    )
    assert (
        _check_python("src/ns_pkg/beta.py", ".", ImportKind.RELATIVE, ctx, None, frozenset(), {".", ".alpha"}) is None
    )

    # 2. _prune_stale_synthetic_assert_edges handles malformed asserts source_id & uncached test files cleanly
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(
            """
            CREATE TABLE test_binding_cache (file_path TEXT PRIMARY KEY, functions_json TEXT);
            CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT, data_json TEXT);
            CREATE TABLE edges (source_id TEXT, target_id TEXT, rel_type TEXT);
            """
        )
        conn.execute("INSERT INTO test_binding_cache VALUES ('tests/test_cached.py', '{\"test_ok\": [\"INV-1\"]}');")
        conn.execute("INSERT INTO entities VALUES ('INV-1', 'invariant', '{}');")
        conn.execute("INSERT INTO edges VALUES ('::bad_edge', 'INV-1', 'asserts');")
        conn.execute("INSERT INTO edges VALUES ('tests/test_uncached.py::test_x', 'INV-1', 'asserts');")
        _prune_stale_synthetic_assert_edges(conn)
        remaining = conn.execute("SELECT source_id FROM edges;").fetchall()
        assert remaining == [("tests/test_uncached.py::test_x",)]
    finally:
        conn.close()

    # 3. Phase 6 symlinked test file retargeted with equal mtime during a spec-only update re-indexes cleanly
    if os.name != "nt":
        repo = tmp_path / "phase6_sym_repo"
        ed = _init_git_eidos_repo(repo)
        _write(repo / "src" / "app.py", "def run() -> int:\n    return 1\n")
        _write(ed / "architecture" / "containers" / "cnt-app.md", _container_md("CNT-APP", "App", ["src/**"]))
        ta = _write(repo / "other" / "test_a.py", "def test_alpha():\n    assert 1 == 1\n")
        tb = _write(repo / "other" / "test_b.py", "def test_beta():\n    assert 2 == 2\n")
        eq_ts = 1_760_000_777.0
        os.utime(ta, (eq_ts, eq_ts))
        os.utime(tb, (eq_ts, eq_ts))
        tlink = repo / "tests" / "test_linked.py"
        tlink.parent.mkdir(parents=True, exist_ok=True)
        tlink.symlink_to(Path("..") / "other" / "test_a.py")

        idx = ArchitecturalIndex(db_path=tmp_path / "sym.db", repo_root=repo, eidos_dir=ed)
        try:
            idx.sync(force=True)
            tlink.unlink()
            tlink.symlink_to(Path("..") / "other" / "test_b.py")
            # Edit spec only AND pass explicit dirty_state containing only the spec so Phase 6 walk hits tp.is_symlink()
            spec_p = ed / "architecture" / "containers" / "cnt-app.md"
            _write(spec_p, _container_md("CNT-APP", "App Updated", ["src/**"]))
            sync_index(idx, force=False, dirty_state=(True, [spec_p], []))
            syms = {
                r[0]
                for r in idx._get_connection()
                .execute("SELECT symbol FROM code_symbols WHERE file_path = 'tests/test_linked.py';")
                .fetchall()
            }
            assert "test_beta" in syms and "test_alpha" not in syms
        finally:
            idx.close()
