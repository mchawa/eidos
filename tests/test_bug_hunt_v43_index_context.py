"""Regression tests for v43 Track 2 bug fixes (Bugs 4, 6, 7, 37, 38, 40-44)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.context.globs import (
    _expand_context_file_pattern,
    _glob_with_literal_brackets,
)
from eidos.core.index.context.memories import _check_target_paths, evaluate_memory_freshness
from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import ensure_cache_schema
from eidos.core.index.graph.traversal import (
    _resolve_php_fqcn_query,
    compute_governance_health,
    execute_k_hop_traversal,
    resolve_blast_radius_targets,
    resolve_symbol_or_path_in_db,
)
from eidos.core.index.sync.cochange import (
    _is_static_ignored_cochange_path,
    _resolve_eidos_rel_prefix,
    sync_git_cochange,
)
from eidos.core.index.sync.spec_edges import (
    _declared_invariant_test_binding_files,
    _resolve_contained_code_file,
    _validate_contained_spec_path,
)
from eidos.core.workspace.project_paths import (
    is_test_binding_path_allowed,
    parse_test_binding,
)


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _bootstrap_minimal_repo(root: Path, *, eidos_subdir: str = "eidos") -> Path:
    eidos_dir = root / eidos_subdir
    _write(
        eidos_dir / "system.adoc",
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\n---\n= Test System\n",
    )
    _write(
        eidos_dir / "domains" / "core" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\n---\n= Core Domain\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "app.adoc",
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App Container\n"
        "container_type: service\n"
        "runtime: python\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src\n"
        "---\n"
        "= App Container\n",
    )
    return eidos_dir


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@eidos.dev", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )


# ---------------------------------------------------------------------------
# Bug 4: Symlink containment, broken symlinks, loops, and excluded/nested targets
# ---------------------------------------------------------------------------


def test_bug_4_symlink_containment_broken_loops_and_excluded_nested_targets(tmp_path: Path) -> None:
    outside_file = _write(tmp_path / "outside_secret.py", "SECRET_KEY = 'do-not-index'\n")
    repo = tmp_path / "repo_b4_symlinks"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(eidos_dir / "eidos.yaml", "workspace:\n  exclude:\n    - generated/**\n")

    valid_src = _write(repo / "src" / "app.py", "def run_app() -> int:\n    return 1\n")
    real_shared = _write(repo / "shared" / "util.py", "def shared_util() -> int:\n    return 2\n")
    gen_file = _write(repo / "generated" / "gen_mod.py", "def gen_fn() -> int:\n    return 3\n")
    nested_file = _write(repo / "subproj" / "nested_mod.py", "def nested_fn() -> int:\n    return 4\n")
    _write(
        repo / "subproj" / "eidos" / "system.adoc",
        "---\ntype: product/system\nid: SYS-SUB\ntitle: Nested Subproj\nstatus: active\n---\n= Nested\n",
    )
    _write(repo / "tests" / "test_ok.py", "def test_ok():\n    assert True\n")

    # Symlinks inside src/ and tests/
    valid_alias = repo / "src" / "valid_alias.py"
    valid_alias.symlink_to(real_shared)

    escape_link = repo / "src" / "escape_link.py"
    escape_link.symlink_to(outside_file)

    broken_link = repo / "src" / "broken_link.py"
    broken_link.symlink_to(repo / "src" / "nonexistent_target.py")

    loop_a = repo / "src" / "loop_a.py"
    loop_b = repo / "src" / "loop_b.py"
    os.symlink("loop_b.py", loop_a)
    os.symlink("loop_a.py", loop_b)

    excl_target_link = repo / "src" / "excl_target_link.py"
    excl_target_link.symlink_to(gen_file)

    nested_target_link = repo / "src" / "nested_target_link.py"
    nested_target_link.symlink_to(nested_file)

    broken_test_link = repo / "tests" / "test_broken_link.py"
    broken_test_link.symlink_to(repo / "tests" / "missing_test_target.py")

    # Direct unit tests for _resolve_contained_code_file
    root_res = repo.resolve()
    ws_excl = ("generated/**",)
    nested_prefs = ("subproj/",)
    assert _resolve_contained_code_file(valid_src, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) == (
        valid_src.resolve(),
        "src/app.py",
    )
    assert _resolve_contained_code_file(valid_alias, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) == (
        real_shared.resolve(),
        "shared/util.py",
    )
    assert _resolve_contained_code_file(escape_link, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) is None
    assert _resolve_contained_code_file(broken_link, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) is None
    assert _resolve_contained_code_file(loop_a, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs) is None
    assert (
        _resolve_contained_code_file(excl_target_link, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs)
        is None
    )
    assert (
        _resolve_contained_code_file(nested_target_link, root_res, ws_exclude=ws_excl, nested_prefixes=nested_prefs)
        is None
    )

    comp_spec = _write(
        eidos_dir / "architecture" / "components" / "core.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE\n"
        "title: Core\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src\n"
        "---\n"
        "= Core\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}

        assert "src/app.py" in indexed_paths
        assert "src/valid_alias.py" in indexed_paths
        assert "tests/test_ok.py" in indexed_paths
        for forbidden in (
            "src/escape_link.py",
            "src/broken_link.py",
            "src/loop_a.py",
            "src/loop_b.py",
            "src/excl_target_link.py",
            "src/nested_target_link.py",
            "tests/test_broken_link.py",
            "generated/gen_mod.py",
            "subproj/nested_mod.py",
        ):
            assert forbidden not in indexed_paths, indexed_paths

        # No infinite dirty loop on escaping/broken/excluded/nested symlinks
        assert idx.is_dirty() == (False, [], [])

        # Incremental spec update triggers reconcile_code_ownership without crashing on broken/looping symlinks
        _write(
            comp_spec,
            comp_spec.read_text(encoding="utf-8") + "\nAdditional note.\n",
        )
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        indexed_reconciled = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert "src/valid_alias.py" in indexed_reconciled
        assert "shared/util.py" not in indexed_reconciled

        # Even if sync_index is fed excluded/nested-target symlinks directly in dirty_state, sync.py skips them
        idx.sync(dirty_state=(True, [excl_target_link, nested_target_link, escape_link, broken_link], []))
        indexed_after = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert "src/excl_target_link.py" not in indexed_after
        assert "src/nested_target_link.py" not in indexed_after
        assert "src/escape_link.py" not in indexed_after
        assert "src/broken_link.py" not in indexed_after
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 6: Absolute, UNC, drive, and escaping test_binding paths rejected everywhere
# ---------------------------------------------------------------------------


def test_bug_6_parse_test_binding_and_governance_health_reject_abs_unc_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b6_tb"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(
        eidos_dir / "eidos.yaml",
        "workspace:\n  tests:\n    exclude:\n      - tests/excluded_test.py\n",
    )
    _write(repo / "src" / "prod.py", "def critical_logic() -> int:\n    return 42\n")
    inv_valid = _inv("TB-VALID-001")
    _write(
        repo / "tests" / "test_valid.py",
        f"def test_ok():\n    # {inv_valid}\n    assert True\n",
    )
    _write(repo / "tests" / "excluded_test.py", "def test_excl():\n    assert True\n")

    # 1. Unit checks on parse_test_binding
    for bad_tb in (
        "/etc/passwd::test_foo",
        "/tests/test_valid.py::test_ok",
        "/src/prod.py::test_hijack",
        r"\\server\share\test.py::test_unc",
        "//server/share/test.py::test_unc_posix",
        r"C:\tests\test_win.py::test_win",
        "C:/tests/test_win.py::test_win",
        ".//etc/passwd::test_dot_slash",
        "TBD",
        "N/A",
        "None",
    ):
        assert parse_test_binding(bad_tb) is None, bad_tb
        assert parse_test_binding(bad_tb, allow_bare_file=True) is None, bad_tb

    assert parse_test_binding("/etc/passwd", allow_bare_file=True) is None
    assert parse_test_binding(r"\\server\share\test.py", allow_bare_file=True) is None
    assert parse_test_binding("C:/tests/test_win.py", allow_bare_file=True) is None

    assert parse_test_binding("tests/test_valid.py::test_ok") == ("tests/test_valid.py", "test_ok")
    assert parse_test_binding("./tests/test_valid.py::test_ok") == ("tests/test_valid.py", "test_ok")
    assert parse_test_binding(r"tests\sub\test_valid.py::TestCls::test_m") == (
        "tests/sub/test_valid.py",
        "TestCls::test_m",
    )
    assert parse_test_binding("./tests/test_valid.py", allow_bare_file=True) == ("tests/test_valid.py", "")

    # 2. Unit checks on is_test_binding_path_allowed
    assert is_test_binding_path_allowed(".//etc/passwd", repo, eidos_dir=eidos_dir)[0] is False
    assert is_test_binding_path_allowed("../outside.py", repo, eidos_dir=eidos_dir)[0] is False
    assert is_test_binding_path_allowed("tests/excluded_test.py", repo, eidos_dir=eidos_dir)[0] is False
    assert is_test_binding_path_allowed("tests/test_valid.py", repo, eidos_dir=eidos_dir)[0] is True

    # 3. End-to-end sync + _declared_invariant_test_binding_files + compute_governance_health
    _write(
        eidos_dir / "domains" / "core" / "capabilities" / "cap_tb.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-TB-SEC\n"
        "title: Test Binding Security\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-APP]\n"
        "  invariants:\n"
        f"    - id: {_inv('TB-HIJACK')}\n"
        "      rule: Absolute path targeting in-repo prod file must not hijack classification\n"
        "      test_binding: /src/prod.py::test_hijack\n"
        f"    - id: {_inv('TB-ABS')}\n"
        "      rule: Reject POSIX absolute binding\n"
        "      test_binding: /etc/passwd::test_abs\n"
        f"    - id: {_inv('TB-UNC')}\n"
        "      rule: Reject UNC binding\n"
        '      test_binding: "\\\\\\\\server\\\\share\\\\test.py::test_unc"\n'
        f"    - id: {_inv('TB-WIN')}\n"
        "      rule: Reject Windows drive binding\n"
        '      test_binding: "C:/tests/test_win.py::test_win"\n'
        f"    - id: {_inv('TB-ESC')}\n"
        "      rule: Reject parent escape binding\n"
        "      test_binding: ../outside.py::test_rel_escape\n"
        f"    - id: {_inv('TB-EXCL')}\n"
        "      rule: Reject excluded test file binding\n"
        "      test_binding: tests/excluded_test.py::test_excl\n"
        f"    - id: {inv_valid}\n"
        "      rule: Accept valid repo-relative test binding\n"
        "      test_binding: ./tests/test_valid.py::test_ok\n"
        "---\n"
        "= Test Binding Security\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # src/prod.py must remain code/source (not reclassified to code/test by /src/prod.py::test_hijack!)
        prod_row = conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'src/prod.py';").fetchone()
        assert prod_row is not None and prod_row[0] == "code/source"

        declared_tbs = _declared_invariant_test_binding_files(conn, repo, eidos_dir=eidos_dir)
        assert declared_tbs == {"tests/test_valid.py"}

        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 7
        assert health["capabilities"]["bound_invariants"] == 1
        assert health["capabilities"]["with_bound_invariants"] == 1
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 7: _validate_contained_spec_path step-wise symlink validation & canonical collapse
# ---------------------------------------------------------------------------


def test_bug_7_validate_contained_spec_path_stepwise_symlink_and_normalization(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside_dir"
    _write(outside_dir / "secret.py", "SECRET = 1\n")

    repo = tmp_path / "repo_b7_spec_paths"
    _write(repo / "src" / "core" / "app.py", "def app() -> None:\n    pass\n")
    _write(repo / "src" / "app" / "[locale]" / "page.tsx", "export default function Page() { return null; }\n")
    _write(repo / "generated" / "gen.py", "X = 1\n")
    _write(repo / "subproj" / "mod.py", "Y = 2\n")

    # Symlink to parent of repo (escape-and-reenter vector: src/parent_link/<repo.name>/src/core/app.py)
    parent_link = repo / "src" / "parent_link"
    parent_link.symlink_to(tmp_path)

    escape_link = repo / "src" / "escape_link"
    escape_link.symlink_to(outside_dir)

    loop_link = repo / "src" / "loop_dir"
    os.symlink("loop_dir", loop_link)

    root_res = repo.resolve()

    # Rejects all .. segments, direct symlink escapes, symlink loops, and escape-and-reenter paths
    assert _validate_contained_spec_path("src/escape_link/../outside_dir/*.py", root_res, allow_glob=True) is None
    assert _validate_contained_spec_path("src/escape_link/*.py", root_res, allow_glob=True) is None
    assert _validate_contained_spec_path("src/*/../../etc/passwd", root_res, allow_glob=True) is None
    assert _validate_contained_spec_path("src/sub/../core/*.py", root_res, allow_glob=True) is None
    assert _validate_contained_spec_path("src/loop_dir/*.py", root_res, allow_glob=True) is None
    assert (
        _validate_contained_spec_path(f"src/parent_link/{repo.name}/src/core/*.py", root_res, allow_glob=True) is None
    )
    assert (
        _validate_contained_spec_path(f"src/parent_link/{repo.name}/src/core/app.py", root_res, allow_glob=False)
        is None
    )

    # Collapses redundant '.' and '//' segments cleanly while preserving literal [segment] routes and globs
    assert _validate_contained_spec_path("src/./core/*.py", root_res, allow_glob=True) == "src/core/*.py"
    assert (
        _validate_contained_spec_path("src//app/[locale]/*.tsx", root_res, allow_glob=True) == "src/app/[locale]/*.tsx"
    )
    assert (
        _validate_contained_spec_path("src/app/[[...slug]]/page.tsx", root_res, allow_glob=True)
        == "src/app/[[...slug]]/page.tsx"
    )

    # Enforces nested_prefixes (with or without trailing slash) and ws_exclude without false prefix collisions
    assert (
        _validate_contained_spec_path("subproj/mod.py", root_res, allow_glob=True, nested_prefixes=("subproj",)) is None
    )
    assert (
        _validate_contained_spec_path("subproj2/mod.py", root_res, allow_glob=True, nested_prefixes=("subproj",))
        == "subproj2/mod.py"
    )
    assert (
        _validate_contained_spec_path("generated/*.py", root_res, allow_glob=True, ws_exclude=("generated/**",)) is None
    )


# ---------------------------------------------------------------------------
# Bug 37: Literal [segment] Next.js/SvelteKit routes in context_globs.py
# ---------------------------------------------------------------------------


def test_bug_37_context_globs_preserve_literal_bracket_route_segments(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b37_brackets"

    web_locale = _write(repo / "apps" / "web" / "[locale]" / "page.tsx", "export const Locale = 1;\n")
    _write(repo / "apps" / "web" / "a" / "page.tsx", "export const A = 1;\n")
    _write(repo / "apps" / "web" / "e" / "page.tsx", "export const E = 1;\n")
    docs_slug = _write(repo / "apps" / "docs" / "[...slug]" / "page.tsx", "export const Slug = 1;\n")
    _write(repo / "apps" / "docs" / "s" / "page.tsx", "export const S = 1;\n")
    shop_opt = _write(repo / "apps" / "shop" / "[[...opt]]" / "page.tsx", "export const Opt = 1;\n")
    _write(repo / "apps" / "shop" / "o" / "page.tsx", "export const O = 1;\n")
    _write(repo / "app" / "a" / "page.tsx", "export const AppA = 1;\n")
    mod_x = _write(repo / "src" / "mod_x.py", "X = 1\n")
    mixed_locale_mod = _write(repo / "mixed" / "[locale]" / "mod_x.tsx", "export const Mixed = 1;\n")
    _write(repo / "mixed" / "a" / "mod_x.tsx", "export const MixedA = 1;\n")

    root_res = repo.resolve()

    # 1. _glob_with_literal_brackets escapes [locale], [...slug], [[...opt]] AFTER wildcards (* / **)
    hits_locale, eff_locale = _glob_with_literal_brackets(root_res, "apps/*/[locale]/page.tsx")
    assert hits_locale == [web_locale.resolve()]
    assert "[[]locale[]]" in eff_locale

    hits_slug, _ = _glob_with_literal_brackets(root_res, "apps/**/[...slug]/page.tsx")
    assert hits_slug == [docs_slug.resolve()]

    hits_opt, _ = _glob_with_literal_brackets(root_res, "apps/*/[[...opt]]/page.tsx")
    assert hits_opt == [shop_opt.resolve()]

    # Genuine glob character class still matches, and existing [locale] dir + char-class leaf does not double-escape
    hits_cc, _ = _glob_with_literal_brackets(root_res, "src/mod_[a-z].py")
    assert hits_cc == [mod_x.resolve()]

    hits_mixed, eff_mixed = _glob_with_literal_brackets(root_res, "mixed/[locale]/mod_[a-z].tsx")
    assert hits_mixed == [mixed_locale_mod.resolve()]
    assert eff_mixed == "mixed/[[]locale[]]/mod_[a-z].tsx"

    # 2. Planned-file expansion and deleted literal route never fall back to single-char [locale] matches
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        with conn:
            conn.executemany(
                "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
                [
                    ("app/a/page.tsx", "CMP-APP-A", "source_path"),
                    ("app/a", "CMP-APP-A", "owned_path"),
                    ("app/[locale]", "CMP-APP-LOCALE", "owned_path"),
                    ("apps/web/a/page.tsx", "CMP-WEB-A", "source_path"),
                ],
            )

        # Planned literal route app/[locale]/page.tsx preserves [locale] and never matches app/a/page.tsx
        planned_lit = _expand_context_file_pattern(repo, conn, "app/[locale]/page.tsx")
        assert planned_lit == ["app/[locale]/page.tsx"], planned_lit

        # Unrelated planned file under app/a/new.tsx does not cross-match app/[locale]
        planned_a = _expand_context_file_pattern(repo, conn, "app/a/new.tsx")
        assert planned_a == ["app/a/new.tsx"], planned_a

        # Delete apps/web/[locale]/page.tsx -> neither glob nor planned expansion matches a/ or e/
        web_locale.unlink()
        web_locale.parent.rmdir()
        assert _glob_with_literal_brackets(root_res, "apps/*/[locale]/page.tsx")[0] == []
        planned_wild = _expand_context_file_pattern(repo, conn, "apps/*/[locale]/page.tsx")
        assert "apps/web/[locale]/page.tsx" in planned_wild
        assert "apps/web/a/page.tsx" not in planned_wild
        assert "apps/web/e/page.tsx" not in planned_wild
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Bug 38: _check_target_paths does not mask deleted literal [segment] memory paths
# ---------------------------------------------------------------------------


def test_bug_38_memory_freshness_detects_deleted_literal_bracket_route(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b38_mem"
    locale_page = _write(repo / "app" / "[locale]" / "page.tsx", "export default 1;\n")
    _write(repo / "app" / "a" / "page.tsx", "export default 'a';\n")
    wild_layout = _write(repo / "apps" / "web" / "[locale]" / "layout.tsx", "export default 2;\n")
    _write(repo / "apps" / "web" / "e" / "layout.tsx", "export default 'e';\n")

    # Existing literal [locale] path -> not missing, emits :(literal) git pathspec (NOT :(glob))
    missing_ok, specs_ok = _check_target_paths(repo, ["app/[locale]/page.tsx"])
    assert missing_ok == []
    assert specs_ok == [":(literal)app/[locale]/page.tsx"]

    # Delete app/[locale]/page.tsx while app/a/page.tsx still exists -> MUST report missing & stale!
    locale_page.unlink()
    missing_del, specs_del = _check_target_paths(repo, ["app/[locale]/page.tsx"])
    assert missing_del == ["app/[locale]/page.tsx"]
    assert specs_del == []

    freshness, reason = evaluate_memory_freshness(
        repo,
        {
            "targets": {"paths": ["app/[locale]/page.tsx"]},
            "verified_at": "2026-12-01",
        },
        catalog_ids=set(),
        today=date(2026, 12, 10),
    )
    assert freshness == "stale"
    assert "app/[locale]/page.tsx" in reason

    # Wildcard pattern with literal [locale] segment -> fresh when present, stale when deleted even if e/ exists
    missing_w_ok, specs_w_ok = _check_target_paths(repo, ["apps/*/[locale]/layout.tsx"])
    assert missing_w_ok == []
    assert specs_w_ok == [":(glob)apps/*/[[]locale[]]/layout.tsx"]

    wild_layout.unlink()
    missing_w_del, specs_w_del = _check_target_paths(repo, ["apps/*/[locale]/layout.tsx"])
    assert missing_w_del == ["apps/*/[locale]/layout.tsx"]
    assert specs_w_del == []


# ---------------------------------------------------------------------------
# Bugs 40 & 41: Partial PHP namespace matching in context.py and traversal.py
# ---------------------------------------------------------------------------


def test_bug_40_41_php_partial_namespace_context_and_traversal_callers(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b40_41_php"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "composer.json", '{"autoload": {"psr-4": {"App\\\\": "src/"}}}\n')
    _write(
        repo / "src" / "Billing" / "InvoiceService.php",
        "<?php\n"
        "namespace App\\Billing;\n"
        "class InvoiceService {\n"
        "    public function charge(int $cents): int {\n"
        "        return $cents;\n"
        "    }\n"
        "}\n",
    )
    _write(
        repo / "src" / "Checkout" / "UseCaller.php",
        "<?php\n"
        "namespace App\\Checkout;\n"
        "use App\\Billing\\InvoiceService;\n"
        "class UseCaller {\n"
        "    public function pay(int $cents): int {\n"
        "        $svc = new InvoiceService();\n"
        "        return $svc->charge($cents);\n"
        "    }\n"
        "}\n",
    )
    _write(
        repo / "src" / "Webhooks" / "FqcnCaller.php",
        "<?php\n"
        "namespace App\\Webhooks;\n"
        "class FqcnCaller {\n"
        "    public function handle(int $cents): int {\n"
        "        $svc = new \\App\\Billing\\InvoiceService();\n"
        "        return $svc->charge($cents);\n"
        "    }\n"
        "}\n",
    )
    for cid, slug, sp in (
        ("CMP-BILLING", "billing", "src/Billing/InvoiceService.php"),
        ("CMP-USE-CALLER", "use_caller", "src/Checkout/UseCaller.php"),
        ("CMP-FQCN-CALLER", "fqcn_caller", "src/Webhooks/FqcnCaller.php"),
    ):
        _write(
            eidos_dir / "architecture" / "components" / f"{slug}.adoc",
            "---\n"
            "type: tech/component\n"
            f"id: {cid}\n"
            f"title: {cid}\n"
            "container: CNT-APP\n"
            "domain: DOM-CORE\n"
            "status: active\n"
            f"source_path: {sp}\n"
            "---\n"
            f"= {cid}\n",
        )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # Ensure a full-FQCN symbol_reference row exists for CMP-FQCN-CALLER and remove static import edges
        # so both context and traversal rely purely on AST symbol/reference suffix resolution.
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO symbol_references "
                "(source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test) "
                "VALUES (?, 'CMP-FQCN-CALLER', 'handle', ?, 'call', 5, 0);",
                ("src/Webhooks/FqcnCaller.php", "App\\Billing\\InvoiceService"),
            )
            conn.execute("DELETE FROM edges WHERE provenance = 'ast_import';")
            conn.execute("DELETE FROM code_couplings;")

        # Bug 41: _resolve_php_fqcn_query preserves backslashes on partial PHP namespace & method queries
        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService") == "Billing\\InvoiceService"
        assert _resolve_php_fqcn_query(conn, "billing\\invoiceservice") == "billing\\invoiceservice"
        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService::charge") == "Billing\\InvoiceService::charge"
        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService::CHARGE") == "Billing\\InvoiceService::CHARGE"
        assert _resolve_php_fqcn_query(conn, "Billing\\InvoiceService::") is None
        assert _resolve_php_fqcn_query(conn, "\\::charge") is None

        for q in ("Billing\\InvoiceService", "Billing\\InvoiceService::charge"):
            assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, q)] == ["CMP-BILLING"], q
            assert resolve_blast_radius_targets(conn, q) == ["CMP-BILLING"], q
            nbrs = execute_k_hop_traversal(conn, q, max_depth=1, min_confidence="derived")
            ref_ids = {n["id"] for n in nbrs if n["provenance"] == "ast_reference"}
            assert {"CMP-USE-CALLER", "CMP-FQCN-CALLER"} <= ref_ids, (q, nbrs)

        # Bug 40: context task resolution finds defining component AND both bare-leaf & full-FQCN callers
        for task_text in (
            "Refactor Billing\\InvoiceService settlement",
            "Refactor billing\\invoiceservice settlement",
        ):
            sl = idx.get_tiered_context_slice(task=task_text, tier="guardrails", use_semantic=False)
            cids = {c["id"] for c in sl.components}
            assert {"CMP-BILLING", "CMP-USE-CALLER", "CMP-FQCN-CALLER"} <= cids, (task_text, cids)
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 42: Active entities strictly outrank deprecated/inactive entities in pattern matching
# ---------------------------------------------------------------------------


def test_bug_42_resolve_symbol_or_path_active_beats_deprecated_patterns() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES (?, ?, ?, ?, 'DOM-CORE', ?, '{}');",
                [
                    (
                        "CNT-BILLING",
                        "tech/container",
                        "Billing",
                        "active",
                        "eidos/architecture/containers/billing.adoc",
                    ),
                    (
                        "CMP-OLD-DEEP",
                        "tech/component",
                        "Old Deep Legacy",
                        "deprecated",
                        "eidos/architecture/components/old_deep.adoc",
                    ),
                    (
                        "CMP-RETIRED-EXACT",
                        "tech/component",
                        "Retired Exact",
                        "retired",
                        "eidos/architecture/components/retired_exact.adoc",
                    ),
                    ("CMP-PAY-V2", "tech/component", "Pay V2", "active", "eidos/architecture/components/pay_v2.adoc"),
                    (
                        "CMP-PAY-V1",
                        "tech/component",
                        "Pay V1",
                        "deprecated",
                        "eidos/architecture/components/pay_v1.adoc",
                    ),
                    (
                        "CMP-LEGACY-ONLY",
                        "tech/component",
                        "Legacy Only",
                        "retired",
                        "eidos/architecture/components/legacy_only.adoc",
                    ),
                ],
            )
            conn.executemany(
                "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
                [
                    ("src/billing", "CNT-BILLING", "package_path"),
                    ("src/billing", "CNT-BILLING", "owned_path"),
                    ("src/billing/legacy", "CMP-OLD-DEEP", "package_path"),
                    ("src/billing/legacy/**", "CMP-OLD-DEEP", "owned_path"),
                    ("src/billing/exact.py", "CMP-RETIRED-EXACT", "source_path"),
                    ("src/billing/exact.py", "CMP-RETIRED-EXACT", "owned_path"),
                    ("src/payments/**", "CMP-PAY-V2", "owned_path"),
                    ("src/payments/**", "CMP-PAY-V1", "owned_path"),
                    ("legacy/archive/**", "CMP-LEGACY-ONLY", "owned_path"),
                ],
            )

        # Deeper deprecated package_path / owned_path never drops active parent container
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/billing/legacy/invoice.py")] == [
            "CNT-BILLING"
        ]
        assert resolve_blast_radius_targets(conn, "src/billing/legacy/invoice.py") == ["CNT-BILLING"]

        # Retired exact source_path never outranks active parent container
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/billing/exact.py")] == ["CNT-BILLING"]
        assert resolve_blast_radius_targets(conn, "src/billing/exact.py") == ["CNT-BILLING"]

        # Identical owned_path glob pattern resolves active component over deprecated component
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/payments/checkout.py")] == [
            "CMP-PAY-V2"
        ]

        # Fallback to inactive entity when no active entity owns the path
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "legacy/archive/old.py")] == [
            "CMP-LEGACY-ONLY"
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Bug 43: TieredContextSlice._pop_item cleans matched_reasons on early returns & anchor file_path md_ub
# ---------------------------------------------------------------------------


def test_bug_43_pop_item_cleans_reasons_on_early_returns_and_anchor_file_path_md_ub() -> None:
    def _make_comp(i: int) -> dict[str, Any]:
        return {
            "id": f"CMP-{i}",
            "title": f"Component {i}",
            "type": "tech/component",
            "container": "CNT-APP",
            "source_path": f"src/comp_{i}.py",
            "file_path": f"eidos/architecture/components/deeply/nested/path/component_spec_document_{i}.adoc",
        }

    # 1. Early cache-invalidation return paths in _pop_item must pop matched_reasons & provenance_tags
    sl = TieredContextSlice(
        query={"task": "early pop cleanup"},
        tier="guardrails",
        components=[_make_comp(i) for i in range(5)],
        capabilities=[
            {"id": "CAP-0", "title": "Cap 0", "domain": "DOM-CORE", "status": "active"},
            {"id": "CAP-1", "title": "Cap 1", "domain": "DOM-CORE", "status": "active"},
        ],
        memories=[
            {"id": "MEM-1", "category": "feedback", "summary": "Remember X", "freshness": "fresh"},
        ],
        matched_reasons={
            **{f"CMP-{i}": [f"Reason {i}"] for i in range(5)},
            "CAP-0": ["Cap reason 0"],
            "CAP-1": ["Cap reason 1"],
            "MEM-1": ["Memory reason"],
            "DOM-CORE": ["Expanded domain reason"],
            "DS-WEB": ["Expanded design system reason"],
        },
        provenance_tags={
            **{
                f"CMP-{i}": {"provenance": "declared_spec", "confidence": "observed", "evidence": f"src/comp_{i}.py"}
                for i in range(5)
            },
            "CAP-0": {"provenance": "declared_spec", "confidence": "observed", "evidence": "cap0"},
            "MEM-1": {"provenance": "declared_spec", "confidence": "observed", "evidence": "mem1"},
        },
    )

    # Branch A: popping the last memory triggers early return (not self.memories)
    sl._pop_item(sl.memories)
    assert "MEM-1" not in sl.matched_reasons
    assert "MEM-1" not in sl.provenance_tags

    # Branch B: popping capability at idx=0 when another capability remains triggers early return
    sl._pop_item(sl.capabilities, 0)
    assert "CAP-0" not in sl.matched_reasons
    assert "CAP-0" not in sl.provenance_tags
    assert "CAP-1" in sl.matched_reasons

    # Branch C: popping components across len 5->4, 4->3, and idx < 2 all trigger early return
    sl._pop_item(sl.components)  # pops CMP-4 (len becomes 4)
    assert "CMP-4" not in sl.matched_reasons and "CMP-4" not in sl.provenance_tags
    sl._pop_item(sl.components)  # pops CMP-3 (len becomes 3)
    assert "CMP-3" not in sl.matched_reasons and "CMP-3" not in sl.provenance_tags
    sl._pop_item(sl.components, 1)  # pops CMP-1 (norm_idx == 1)
    assert "CMP-1" not in sl.matched_reasons and "CMP-1" not in sl.provenance_tags
    sl._pop_item(sl.components, 0)  # pops CMP-0 (norm_idx == 0)
    assert "CMP-0" not in sl.matched_reasons and "CMP-0" not in sl.provenance_tags

    # Expanded-prefix reasons are preserved
    assert "DOM-CORE" in sl.matched_reasons
    assert "DS-WEB" in sl.matched_reasons

    # 2. Anchor-tier md_ub accounts for file_path rendered in Markdown even though anchor JSON omits file_path
    anchor_sl = TieredContextSlice(
        query={"task": "anchor file_path ub"},
        tier="anchor",
        components=[_make_comp(i) for i in range(7)],
        matched_reasons={f"CMP-{i}": [f"Matched {i}"] for i in range(7)},
    )
    anchor_sl._exceeds_budget(10)  # seed _md_char_lb, _md_tok_lb, _json_char_lb
    assert "file_path" not in anchor_sl._project_component(anchor_sl.components[-1], 6)
    assert "Specification:" in anchor_sl.to_markdown()

    md_before = len(anchor_sl.to_markdown())
    md_ub, _json_ub = anchor_sl._item_md_and_json_upper_bounds(anchor_sl.components, anchor_sl.components[-1], 6)
    anchor_sl._pop_item(anchor_sl.components)  # pops CMP-6 (len becomes 6 -> incremental cache update)
    md_after = len(anchor_sl.to_markdown())
    assert md_ub >= (md_before - md_after)
    assert anchor_sl.__dict__.get("_md_char_lb", 0) <= md_after
    assert anchor_sl.__dict__.get("_json_char_lb", 0) <= (
        len(orjson.dumps(anchor_sl.to_dict(), option=orjson.OPT_INDENT_2)) + 24
    )


# ---------------------------------------------------------------------------
# Bug 44: _is_static_ignored_cochange_path respects custom eidos_dir
# ---------------------------------------------------------------------------


def test_bug_44_cochange_ignores_custom_eidos_dir(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b44_cochange"
    specs_dir = _bootstrap_minimal_repo(repo, eidos_subdir="specs")
    dot_spec_dir = repo / ".spec"
    dot_spec_dir.mkdir(parents=True, exist_ok=True)
    outside_specs = tmp_path / "external_specs"
    outside_specs.mkdir(parents=True, exist_ok=True)

    # 1. Direct unit checks on _resolve_eidos_rel_prefix and _is_static_ignored_cochange_path
    assert _resolve_eidos_rel_prefix(repo, specs_dir) == "specs/"
    assert _resolve_eidos_rel_prefix(repo, dot_spec_dir) == ".spec/"
    assert _resolve_eidos_rel_prefix(repo, Path("docs/specs")) == "docs/specs/"
    assert _resolve_eidos_rel_prefix(repo, outside_specs) is None
    assert _resolve_eidos_rel_prefix(repo, repo) is None
    assert _resolve_eidos_rel_prefix(repo, None) is None

    assert (
        _is_static_ignored_cochange_path(
            "specs/architecture/components/a.adoc",
            repo,
            eidos_dir=specs_dir,
            repo_config=None,
            ws_exclude=(),
            nested_prefixes=(),
        )
        is True
    )
    assert (
        _is_static_ignored_cochange_path(
            ".spec/system.adoc",
            repo,
            eidos_dir=dot_spec_dir,
            repo_config=None,
            ws_exclude=(),
            nested_prefixes=(),
        )
        is True
    )
    # Must not falsely ignore sibling paths sharing prefix without slash or real source files
    assert (
        _is_static_ignored_cochange_path(
            "specs_helper.py",
            repo,
            eidos_dir=specs_dir,
            repo_config=None,
            ws_exclude=(),
            nested_prefixes=(),
        )
        is False
    )
    assert (
        _is_static_ignored_cochange_path(
            "src/a.py",
            repo,
            eidos_dir=specs_dir,
            repo_config=None,
            ws_exclude=(),
            nested_prefixes=(),
        )
        is False
    )
    # Standard eidos/ remains ignored even with a custom eidos_dir
    assert (
        _is_static_ignored_cochange_path(
            "eidos/system.adoc",
            repo,
            eidos_dir=specs_dir,
            repo_config=None,
            ws_exclude=(),
            nested_prefixes=(),
        )
        is True
    )

    # 2. End-to-end Git co-change sync with custom specs/ eidos_dir excludes specs/* from co-change tables
    _git(repo, "init", "-b", "main")
    _write(
        specs_dir / "architecture" / "components" / "comp_a.adoc",
        "---\ntype: tech/component\nid: CMP-A\ntitle: Comp A\ncontainer: CNT-APP\ndomain: DOM-CORE\n"
        "status: active\nsource_path: src/a.py\n---\n= Comp A\n",
    )
    _write(
        specs_dir / "architecture" / "components" / "comp_b.adoc",
        "---\ntype: tech/component\nid: CMP-B\ntitle: Comp B\ncontainer: CNT-APP\ndomain: DOM-CORE\n"
        "status: active\nsource_path: src/b.py\n---\n= Comp B\n",
    )
    for i in range(6):
        _write(repo / "src" / "a.py", f"def fn_a_{i}() -> int:\n    return {i}\n")
        _write(repo / "src" / "b.py", f"def fn_b_{i}() -> int:\n    return {i}\n")
        _write(
            specs_dir / "architecture" / "components" / "comp_a.adoc",
            "---\ntype: tech/component\nid: CMP-A\ntitle: Comp A\ncontainer: CNT-APP\ndomain: DOM-CORE\n"
            f"status: active\nsource_path: src/a.py\n---\n= Comp A\n\nRevision {i}.\n",
        )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"coedit {i}", "--quiet")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        res = sync_git_cochange(conn, repo, eidos_dir=specs_dir, min_commits_floor=2)
        assert res["mode"] == "full_rebuild"
        file_commits = {r[0] for r in conn.execute("SELECT file_path FROM git_file_commits;").fetchall()}
        pairs = {(r[0], r[1]) for r in conn.execute("SELECT file_a, file_b FROM git_cochange_pairs;").fetchall()}

        assert {"src/a.py", "src/b.py"} <= file_commits
        assert not any(fp.startswith("specs/") for fp in file_commits), file_commits
        assert ("src/a.py", "src/b.py") in pairs
        assert not any(a.startswith("specs/") or b.startswith("specs/") for a, b in pairs), pairs
    finally:
        conn.close()
