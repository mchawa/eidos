"""Index sync, storage, tsconfig/polyglot manifest, co-change, and context hardening invariant tests.

Consolidates:
- Polyglot AST extraction, incremental sync, SQLite transactions, and context budget hardening
  (INV-INDEX-SYNC-AND-CONTEXT-HARDENING)
- Active-status propagation, solution tsconfig isolation, polyglot manifests, and Git co-change
  (INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION)
- Unified polyglot imports/storage (INV-INDEX-UNIFIED-POLYGLOT-IMPORTS-AND-STORAGE) and
  unified VCS test discovery & ownership (INV-VCS-UNIFIED-TEST-DISCOVERY-AND-OWNERSHIP)
"""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path, PureWindowsPath
from typing import Any, cast

import orjson
import pytest

from eidos.core.index.ast.indexer import (
    AstGrepIndexer,
    _has_function_level_fixture,
    extract_test_file_cache_payload,
    get_ast_indexer,
)
from eidos.core.index.ast.php import _php_literal, extract_php_imports
from eidos.core.index.ast.preprocess import (
    _blank_disabled_preproc_blocks,
    _extract_python_dunder_all_from_source,
    _strip_commented_out_code_blocks,
    _strip_leading_decorators_from_signature,
    blank_comments_outside_strings,
    collect_ast_non_comment_idents,
    matches_bound_test_symbol,
)
from eidos.core.index.ast_diff import diff_public_symbols, has_structural_changes, public_symbol_map
from eidos.core.index.context import (
    _has_glob_magic as ctx_has_glob_magic,
)
from eidos.core.index.context import (
    build_tiered_context_slice,
    get_context_slice,
    split_brace_aware_csv,
)
from eidos.core.index.context import (
    expand_brace_globs as ctx_expand_brace_globs,
)
from eidos.core.index.context.globs import (
    _GLOB_EXCLUDED_DIRS,
    _expand_context_file_pattern,
    _has_glob_magic,
    expand_brace_globs,
)
from eidos.core.index.context.memories import (
    _resolve_git_head_sha,
    _scan_memory_h2_sections,
    evaluate_memory_freshness,
    extract_memory_sections,
)
from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.eval_harness import evaluate_retrieval_from_git_history
from eidos.core.index.graph.affected_tests import (
    TIER_AST_TEST_CONSUMER,
    TIER_DIRECT_INVARIANT,
    TIER_GIT_COCHANGE_SIBLING_TESTS,
    _normalize_test_binding,
    compute_affected_tests,
)
from eidos.core.index.graph.fts_query import execute_fts_query, find_symbol_in_db
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.hotspots import _normalize_bound_test_file, compute_architectural_hotspots
from eidos.core.index.graph.storage import (
    SQLITE_IN_CHUNK,
    _acquire_os_file_lock,
    _immediate_write_transaction,
    _release_os_file_lock,
    ensure_cache_schema,
    escape_sql_like,
    get_cached_spec_document,
    is_active_entity_status,
    is_conn_read_only,
    iter_sqlite_chunks,
    json_dumps,
    load_memory_freshness_cache,
    load_mermaid_validation_cache,
    load_public_surface_cache,
    load_spec_validation_cache,
    load_test_binding_cache,
    open_cache_connection,
    parse_json_dict,
    resolve_repo_root_from_conn,
    save_memory_freshness_cache,
    save_mermaid_validation_cache,
    save_public_surface_cache,
    save_spec_validation_cache,
    save_test_binding_cache,
)
from eidos.core.index.graph.traversal import (
    compute_governance_health,
    execute_k_hop_traversal,
    query_spec_catalog_in_db,
)
from eidos.core.index.http.ast_http import (
    _blank_comments_outside_strings,
    _eval_url_expr,
    _expand_template_text,
    _unquote_str_token,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.http.linker import _extract_contract_http_routes
from eidos.core.index.semantic import _semantic_sync_lock, pack_embedding_f32, query_semantic_embeddings
from eidos.core.index.sync import _check_php_composer_dirty, _compute_php_composer_manifests_sha256
from eidos.core.index.sync.cochange import (
    _parse_git_log_name_only,
    _read_git_shallow_signature,
    _resolve_git_dirs,
    get_git_cochange_status,
    is_cochange_dirty,
    read_git_head_sha,
    sync_git_cochange,
)
from eidos.core.index.sync.code_graph import (
    _CodeOwnershipResolver,
    _normalize_rel_path,
    build_php_composer_context_from_db,
    build_polyglot_import_context,
    build_reverse_test_import_map,
    load_component_to_container_map,
    resolve_unindexed_file_owners,
)
from eidos.core.index.sync.polyglot_imports import (
    _resolve_php_import_files,
    build_module_to_file_map,
    collect_unresolved_js_ts_imports,
    resolve_import_target_file,
    resolve_import_target_files,
)
from eidos.core.index.sync.polyglot_manifests import (
    _check_polyglot_manifests_dirty,
    _discover_package_json_imports,
    _is_external_pkg_import_for_file,
    _lookup_pkg_imports_for_file,
    _resolve_local_php_rel,
    _resolve_nearest_pkg_imports_lazy,
    _resolves_pkg_import_on_disk,
    discover_php_composer_context,
)
from eidos.core.index.sync.spec_edges import index_test_bindings
from eidos.core.index.sync.ts_config import (
    TsConfigContext,
    _extract_pkg_export_target,
    _extract_pkg_export_targets,
    _resolve_nearest_ts_config_lazy,
    _resolves_js_ts_import_on_disk,
    _strip_js_ts_spec_query_hash,
    discover_ts_config_context,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.project import STANDARD_EXCLUDED_DIRS
from eidos.vcs.consumers import _load_file_tokens, find_untouched_consumers
from eidos.vcs.diff import (
    _discover_container_package_paths,
    _is_shallow_repository,
    _scope_git_paths_to_subproject,
    collect_polyglot_test_files,
    map_code_to_components,
)
from eidos.vcs.drift import classify_changed_files, extract_invariants_and_verify
from eidos.vcs.invariants import _CachedTestFile, _load_or_update_test_binding_cache, _verify_single_invariant
from eidos.vcs.structural import _SymbolMapCache
from tests._helpers import commit_all, init_git_repo, write_minimal_eidos, write_text
from tests._helpers import run_git as _git

# ---------------------------------------------------------------------------
# SQLite storage, polyglot AST/HTTP, incremental sync & context hardening
# ---------------------------------------------------------------------------


def _init_minimal_repo(repo: Path) -> Path:
    eidos_dir = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", include_arch=False)
    for sub in ("architecture/contracts", "domains/commerce/capabilities", "explorations", "deltas/archive"):
        (eidos_dir / sub).mkdir(parents=True, exist_ok=True)
    write_text(
        eidos_dir / "domains" / "commerce" / "domain.md",
        "---\ntype: product/domain\nid: DOM-COMMERCE\ntitle: Commerce\nstatus: active\n---\n# Domain: Commerce\n",
    )
    return eidos_dir


def test_m3_nested_immediate_write_transaction_savepoint(tmp_path: Path) -> None:
    """Verify nested _immediate_write_transaction uses SAVEPOINT without committing outer transactions prematurely."""
    db_path = tmp_path / "nested.db"
    conn = open_cache_connection(db_path)
    try:
        conn.execute("CREATE TABLE items (name TEXT PRIMARY KEY);")
        conn.commit()

        # 1. Nested success does NOT commit outer transaction; outer rollback reverts both writes
        with pytest.raises(RuntimeError, match="abort outer"), _immediate_write_transaction(conn):
            conn.execute("INSERT INTO items (name) VALUES ('outer_one');")
            with _immediate_write_transaction(conn):
                conn.execute("INSERT INTO items (name) VALUES ('inner_one');")
            assert conn.in_transaction is True
            raise RuntimeError("abort outer")

        rows = [r[0] for r in conn.execute("SELECT name FROM items;").fetchall()]
        assert rows == []

        # 2. Inner failure rolls back to SAVEPOINT while preserving outer write for commit
        with _immediate_write_transaction(conn):
            conn.execute("INSERT INTO items (name) VALUES ('outer_survives');")
            with pytest.raises(ValueError, match="abort inner"), _immediate_write_transaction(conn):
                conn.execute("INSERT INTO items (name) VALUES ('inner_rolled_back');")
                raise ValueError("abort inner")
            assert conn.in_transaction is True

        rows_after = [r[0] for r in conn.execute("SELECT name FROM items;").fetchall()]
        assert rows_after == ["outer_survives"]
    finally:
        conn.close()


def test_h6_m1_http_linker_malformed_yaml_and_container_owner_dedup(tmp_path: Path) -> None:
    """Verify malformed OpenAPI YAML tolerance (H6) and container-granularity HTTP suffix deduplication (M1)."""
    eidos_dir = _init_minimal_repo(tmp_path)
    (tmp_path / "src" / "api").mkdir(parents=True)
    (tmp_path / "src" / "web").mkdir(parents=True)
    (tmp_path / "specs").mkdir(parents=True)

    # Malformed OpenAPI YAML contract (H6)
    (tmp_path / "specs" / "broken.yaml").write_text("openapi: 3.1.0\npaths: [unclosed: {\n", encoding="utf-8")
    # Valid OpenAPI YAML contract documenting /api/v1/users in CNT-API (M1)
    (tmp_path / "specs" / "users.yaml").write_text(
        "openapi: 3.1.0\npaths:\n  /api/v1/users:\n    get:\n      summary: List users\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "domain: DOM-COMMERCE\n"
        "source_path: src/api\n"
        "---\n"
        "# Container: API Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "users.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-USERS\n"
        "title: UsersComponent\n"
        "container: CNT-API\n"
        "status: active\n"
        "source_path: src/api/users.py\n"
        "---\n"
        "# Component: UsersComponent\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "broken.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BROKEN\n"
        "title: Broken OpenAPI\n"
        "status: active\n"
        "protocol: openapi\n"
        "container: CNT-API\n"
        "specification_file: specs/broken.yaml\n"
        "---\n"
        "# Contract: Broken\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "users.md").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-USERS\n"
        "title: Users OpenAPI\n"
        "status: active\n"
        "protocol: openapi\n"
        "container: CNT-API\n"
        "specification_file: specs/users.yaml\n"
        "---\n"
        "# Contract: Users\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "web.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web Frontend\n"
        "status: active\n"
        "container_type: web_app\n"
        "runtime: TypeScript\n"
        "domain: DOM-COMMERCE\n"
        "source_path: src/web\n"
        "---\n"
        "# Container: Web Frontend\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "api" / "users.py").write_text(
        'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/api/v1/users")\ndef list_users():\n    return []\n',
        encoding="utf-8",
    )
    # Suffix client call '/users' matching '/api/v1/users' shared by CMP-USERS (in CNT-API) + CTR-USERS (container: CNT-API)
    (tmp_path / "src" / "web" / "client.ts").write_text(
        'export const loadUsers = () => fetch("/users");\n',
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        http_edges = conn.execute(
            "SELECT source_id, target_id, rel_type FROM edges WHERE provenance = 'ast_http' ORDER BY source_id, target_id;"
        ).fetchall()
        edge_pairs = {(r[0], r[1]) for r in http_edges}
        assert ("CNT-WEB", "CNT-API") in edge_pairs
        assert ("CNT-WEB", "CTR-USERS") in edge_pairs
    finally:
        idx.close()


def test_h7_h8_h10_h11_m2_m4_l2a_sync_and_spec_edges(tmp_path: Path) -> None:
    """Verify PHP composer dirty scope (H7), archived graduated_to (H8), FTS clearing (H10), brace globs (H11), M2, M4, L2a."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    _git(tmp_path, "init")
    eidos_dir = _init_minimal_repo(tmp_path)

    # H7: PHP source + tests/composer.json + tests/FooTest.php + uppercase .PHP test (L2a)
    (tmp_path / "src" / "php").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / "composer.json").write_text(
        '{"autoload": {"psr-4": {"Acme\\\\": "src/php/"}}}\n',
        encoding="utf-8",
    )
    (tmp_path / "tests" / "composer.json").write_text(
        '{"autoload-dev": {"psr-4": {"Acme\\\\Tests\\\\": "."}}}\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "php" / "OrderService.php").write_text(
        "<?php\nnamespace Acme;\nclass OrderService { public function run(): void {} }\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "OrderServiceTest.php").write_text(
        "<?php\nnamespace Acme\\Tests;\nclass OrderServiceTest { public function testRun(): void {} }\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_upper_ext.PY").write_text(
        "def test_upper_py_case():\n    assert True\n",
        encoding="utf-8",
    )

    # H11: Brace globs in source_path (recursive wildcard + literal brace files)
    (tmp_path / "packages" / "api").mkdir(parents=True)
    (tmp_path / "packages" / "worker").mkdir(parents=True)
    (tmp_path / "tools" / "lint").mkdir(parents=True)
    (tmp_path / "tools" / "fmt").mkdir(parents=True)
    (tmp_path / "packages" / "api" / "handler.py").write_text(
        "def brace_api_symbol() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "packages" / "worker" / "job.py").write_text(
        "def brace_worker_symbol() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    (tmp_path / "tools" / "lint" / "run.py").write_text(
        "def brace_lint_runner() -> int:\n    return 3\n",
        encoding="utf-8",
    )
    (tmp_path / "tools" / "fmt" / "run.py").write_text(
        "def brace_fmt_runner() -> int:\n    return 4\n",
        encoding="utf-8",
    )

    # H10: Source files for CMP-BRACE and non-C4 CAP-COMMERCE
    (tmp_path / "cap_src").mkdir(parents=True)
    (tmp_path / "cap_src" / "feature.py").write_text(
        "def ephemeral_cap_ast_symbol() -> str:\n    return 'live'\n",
        encoding="utf-8",
    )

    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-ACME\n"
        "title: Acme Architecture\n"
        "status: active\n"
        "---\n"
        "# Architecture: Acme\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Container\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: PHP 8.4 / Python 3.12\n"
        "domain: DOM-COMMERCE\n"
        "source_path:\n"
        "  - src/php\n"
        "  - packages/{api,worker}\n"
        "---\n"
        "# Container: Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "brace.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BRACE\n"
        "title: BraceWorkers\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path:\n"
        "  - packages/{api,worker}/**/*.py\n"
        "  - tools/{lint,fmt}/run.py\n"
        "---\n"
        "# Component: BraceWorkers\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "commerce" / "capabilities" / "checkout.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-COMMERCE\n"
        "title: Commerce Capability\n"
        "domain: DOM-COMMERCE\n"
        "status: active\n"
        "version: '1.0.0'\n"
        "source_path: cap_src\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-CORE\n"
        "---\n"
        "# Capability: Commerce\n",
        encoding="utf-8",
    )

    # H8: Exploration graduated_to archived SpecDelta targeting CNT-CORE
    (eidos_dir / "explorations" / "exp-001.md").write_text(
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-001\n"
        "title: Core Spike\n"
        "status: graduated\n"
        "decision:\n"
        "  outcome: adopt\n"
        "  summary: Adopt core\n"
        "  resulting_deltas:\n"
        "    - DLT-2026-001-CORE-ABCD\n"
        "---\n"
        "# Exploration: Core Spike\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "archive" / "dlt-2026-001-core-abcd.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-CORE-ABCD\n"
        "title: Init Core\n"
        "status: applied\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Init\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CNT-CORE\n"
        "    details: Init core\n"
        "---\n"
        "# SpecDelta: Init Core\n",
        encoding="utf-8",
    )

    # M4: Colliding duplicate specs dup_a.md and dup_b.md
    dup_a = eidos_dir / "architecture" / "components" / "dup_a.md"
    dup_b = eidos_dir / "architecture" / "components" / "dup_b.md"
    for dup_p, label in ((dup_a, "Dup A"), (dup_b, "Dup B")):
        dup_p.write_text(
            "---\n"
            "type: tech/component\n"
            "id: CMP-COLLIDE\n"
            f"title: {label}\n"
            "container: CNT-CORE\n"
            "status: active\n"
            "source_path: src/php\n"
            "---\n"
            f"# Component: {label}\n",
            encoding="utf-8",
        )

    # M2: Spec with X in filename that must NOT match dangling edge 'foo_bar.md' via '_' wildcard
    (eidos_dir / "architecture" / "components" / "fooXbar.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-FOOXBAR\n"
        "title: FooXBar\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/php\n"
        "---\n"
        "# Component: FooXBar\n",
        encoding="utf-8",
    )

    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "init repo")

    idx = ArchitecturalIndex(repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        stats1 = idx.sync()
        assert stats1.duplicate_id_collisions
        conn = idx._get_connection()

        # H7: Immediately after sync, is_dirty() MUST be False despite tests/composer.json + tests/OrderServiceTest.php
        dirty_after, upd_after, del_after = idx.is_dirty()
        assert (dirty_after, upd_after, del_after) == (False, [], [])

        # L2a: Uppercase .PY test file was indexed as code/test
        upper_row = conn.execute(
            "SELECT doc_type FROM indexed_files WHERE rel_path = 'tests/test_upper_ext.PY';"
        ).fetchone()
        assert upper_row is not None and upper_row[0] == "code/test"

        # H11: All 4 brace-globbed Python files were indexed under CMP-BRACE
        brace_syms = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-BRACE' AND kind = 'function';"
            ).fetchall()
        }
        assert {
            "brace_api_symbol",
            "brace_worker_symbol",
            "brace_lint_runner",
            "brace_fmt_runner",
        } <= brace_syms

        # H8: Incremental edit to ARCH-ACME (which evicts CNT-CORE edges) MUST preserve (EXP-2026-001, CNT-CORE, 'graduated_to')
        grad_before = conn.execute(
            "SELECT 1 FROM edges WHERE source_id = 'EXP-2026-001' AND target_id = 'CNT-CORE' AND rel_type = 'graduated_to';"
        ).fetchone()
        assert grad_before is not None

        arch_p = eidos_dir / "architecture" / "system-architecture.md"
        arch_p.write_text(arch_p.read_text(encoding="utf-8") + "\nUpdated prose.\n", encoding="utf-8")
        os.utime(arch_p, (arch_p.stat().st_atime + 2, arch_p.stat().st_mtime + 2))
        idx.sync()

        # Also directly edit CNT-CORE (evicting CNT-CORE incoming graduated_to edges) and verify archived DLT-2026-001 re-populates it
        cnt_core_p = eidos_dir / "architecture" / "containers" / "core.md"
        cnt_core_p.write_text(cnt_core_p.read_text(encoding="utf-8") + "\nUpdated container prose.\n", encoding="utf-8")
        os.utime(cnt_core_p, (cnt_core_p.stat().st_atime + 3, cnt_core_p.stat().st_mtime + 3))
        idx.sync()

        grad_after = conn.execute(
            "SELECT 1 FROM edges WHERE source_id = 'EXP-2026-001' AND target_id = 'CNT-CORE' AND rel_type = 'graduated_to';"
        ).fetchone()
        assert grad_after is not None

        # H10: Emptying CMP-BRACE's handler.py and deleting CAP-COMMERCE's last file clears stale AST tokens in specs_fts.symbols
        fts_brace_before = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CMP-BRACE';").fetchone()[0]
        fts_cap_before = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CAP-COMMERCE';").fetchone()[0]
        assert "brace_api_symbol" in fts_brace_before
        assert "ephemeral_cap_ast_symbol" in fts_cap_before

        api_handler = tmp_path / "packages" / "api" / "handler.py"
        api_handler.write_text("# emptied module with zero AST symbols\n", encoding="utf-8")
        os.utime(api_handler, (api_handler.stat().st_atime + 5, api_handler.stat().st_mtime + 5))
        idx.sync()
        fts_brace_after = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CMP-BRACE';").fetchone()[0]
        assert "brace_api_symbol" not in fts_brace_after

        (tmp_path / "cap_src" / "feature.py").unlink()
        idx.sync()
        fts_cap_after = conn.execute("SELECT symbols FROM specs_fts WHERE entity_id = 'CAP-COMMERCE';").fetchone()[0]
        assert "ephemeral_cap_ast_symbol" not in fts_cap_after

        # M4: Renaming dup_a.md from CMP-COLLIDE -> CMP-RENAMED automatically indexes surviving dup_b.md as CMP-COLLIDE
        dup_a.write_text(
            dup_a.read_text(encoding="utf-8").replace("id: CMP-COLLIDE", "id: CMP-RENAMED"),
            encoding="utf-8",
        )
        os.utime(dup_a, (dup_a.stat().st_atime + 5, dup_a.stat().st_mtime + 5))
        idx.sync()
        ent_ids = {r[0] for r in conn.execute("SELECT id FROM entities;").fetchall()}
        assert "CMP-RENAMED" in ent_ids
        assert "CMP-COLLIDE" in ent_ids
        collide_fp = conn.execute("SELECT file_path FROM entities WHERE id = 'CMP-COLLIDE';").fetchone()[0]
        assert collide_fp.endswith("dup_b.md")

        # M2: Dangling edge with '_' ('foo_bar.md') must NOT match 'fooXbar.md' or code/test rows
        with _immediate_write_transaction(conn):
            conn.execute(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) "
                "VALUES ('CNT-CORE', 'foo_bar.md', 'depends_on', 'declared_spec', 'test');"
            )
            conn.execute(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) "
                "VALUES ('CNT-CORE', 'OrderServiceTest.php', 'depends_on', 'declared_spec', 'test');"
            )
        # Touch arch_p to run sync's dangling-edge resolution
        arch_p.write_text(arch_p.read_text(encoding="utf-8") + "\nSecond note.\n", encoding="utf-8")
        os.utime(arch_p, (arch_p.stat().st_atime + 10, arch_p.stat().st_mtime + 10))
        idx.sync()
        bad_rewire = conn.execute(
            "SELECT target_id FROM edges WHERE source_id = 'CNT-CORE' AND rel_type = 'depends_on' AND target_id IN ('CMP-FOOXBAR', 'tests');"
        ).fetchall()
        assert bad_rewire == []

        # H7 cochange fast-path check: editing tests/composer.json marks index dirty and syncs cleanly back to clean
        t_comp = tmp_path / "tests" / "composer.json"
        t_comp.write_text('{"autoload-dev": {"psr-4": {"Acme\\\\Tests2\\\\": "."}}}\n', encoding="utf-8")
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty()[0] is False
    finally:
        idx.close()


def test_h9_polyglot_callback_and_ruby_fixture_header_scans() -> None:
    """Verify _has_function_level_fixture stops at callback '{' and Ruby def/do headers without stripping body INV-*."""
    indexer = get_ast_indexer()

    # 1. TypeScript / Vitest arrow callback with inline eidos:fixture inside body
    ts_src = (
        'import { it, expect } from "vitest";\n'
        'it("enforces INV-SYNTH-TS-REAL on #42", () => {\n'  # eidos:fixture
        '  const fake = "INV-SYNTH-TS-FAKE"; // eidos:fixture\n'  # eidos:fixture
        "  expect(fake).toBeTruthy();\n"
        "});\n"
    )
    ts_funcs, ts_tokens, _, _ = extract_test_file_cache_payload("tests/auth.test.ts", ts_src, indexer)
    assert any("INV-SYNTH-TS-REAL" in toks for toks in ts_funcs.values())  # eidos:fixture
    assert all("INV-SYNTH-TS-FAKE" not in toks for toks in ts_funcs.values())  # eidos:fixture
    assert "INV-SYNTH-TS-REAL" in ts_tokens  # eidos:fixture
    assert "INV-SYNTH-TS-FAKE" not in ts_tokens  # eidos:fixture

    # 2. Go t.Run subtest + function-keyword JS test + Deno.test
    go_slice = (
        "func TestSub(t *testing.T) {\n"
        '\tt.Run("checks INV-SYNTH-GO-REAL", func(t *testing.T) {\n'  # eidos:fixture
        '\t\t_ = "INV-SYNTH-GO-FAKE" // eidos:fixture\n'  # eidos:fixture
        "\t})\n"
        "}\n"
    )
    assert _has_function_level_fixture(go_slice) is False
    go_funcs, _, _, _ = extract_test_file_cache_payload("pkg/sub_test.go", go_slice, indexer)
    assert any("INV-SYNTH-GO-REAL" in toks for toks in go_funcs.values())  # eidos:fixture
    assert all("INV-SYNTH-GO-FAKE" not in toks for toks in go_funcs.values())  # eidos:fixture

    js_fn_slice = (
        'test("checks \\"quoted\\" INV-SYNTH-JS-REAL", function () { // header note\n'  # eidos:fixture
        '  const s = "INV-SYNTH-JS-FAKE"; // eidos:fixture\n'  # eidos:fixture
        "});\n"
    )
    assert _has_function_level_fixture(js_fn_slice) is False

    py_hdr_cmt_slice = (
        "def test_py_hdr_cmt():  # trailing header comment\n"
        '    x = "INV-SYNTH-PY-CMT"  # eidos:fixture\n'  # eidos:fixture
        "    assert x\n"
    )
    assert _has_function_level_fixture(py_hdr_cmt_slice) is False

    # 3. Ruby def test_* and RSpec do-block with inline # eidos:fixture
    rb_src = (
        "class OrderTest\n"
        "  def test_order_rule\n"
        '    real = "INV-SYNTH-RB-REAL"\n'  # eidos:fixture
        '    fake = "INV-SYNTH-RB-FAKE" # eidos:fixture\n'  # eidos:fixture
        "  end\n"
        "end\n"
    )
    rb_funcs, _, _, _ = extract_test_file_cache_payload("test/order_test.rb", rb_src, indexer)
    assert any("INV-SYNTH-RB-REAL" in toks for toks in rb_funcs.values())  # eidos:fixture
    assert all("INV-SYNTH-RB-FAKE" not in toks for toks in rb_funcs.values())  # eidos:fixture

    rb_do_slice = (
        'it "enforces INV-SYNTH-RSPEC" do |ctx|\n'  # eidos:fixture
        '  x = "INV-SYNTH-RSPEC-FAKE" # eidos:fixture\n'  # eidos:fixture
        "end\n"
    )
    assert _has_function_level_fixture(rb_do_slice) is False

    # 4. Python multiline def with default dict = {} still checks docstring for function-level eidos:fixture!
    py_doc_fixture = (
        "def test_py_multiline(\n"
        "    a: dict = {},\n"
        ") -> None:\n"
        '    """Synthetic helper docstring. eidos:fixture"""\n'
        '    assert "INV-SYNTH-PY-DOC"\n'  # eidos:fixture
    )
    assert _has_function_level_fixture(py_doc_fixture) is True

    py_body_only_fixture = (
        "def test_py_multiline_body(\n"
        "    a: dict = {},\n"
        "):\n"
        '    """Real test docstring for INV-SYNTH-PY-REAL."""\n'  # eidos:fixture
        '    x = "INV-SYNTH-PY-FAKE"  # eidos:fixture\n'  # eidos:fixture
        "    assert x\n"
    )
    assert _has_function_level_fixture(py_body_only_fixture) is False

    # 5. Adversarial edge cases: unbalanced '(' in parametrize / callback title, Rust lifetime + '//', and multiline '-> dict[...]:'
    py_param_paren = (
        '@pytest.mark.parametrize("expr", ["foo("])\n'
        "def test_parser(expr: str) -> None:\n"
        '    real = "INV-SYNTH-PARAM-REAL"\n'  # eidos:fixture
        '    fake = "INV-SYNTH-PARAM-FAKE"  # eidos:fixture\n'  # eidos:fixture
    )
    assert _has_function_level_fixture(py_param_paren, rel_path="tests/test_p.py") is False

    ts_unbalanced_title = (
        'it("handles unclosed ( token for INV-SYNTH-TS-PAREN", () => {\n'  # eidos:fixture
        '  const fake = "INV-SYNTH-TS-FAKE"; // eidos:fixture\n'  # eidos:fixture
        "});\n"
    )
    assert _has_function_level_fixture(ts_unbalanced_title, rel_path="tests/p.test.ts") is False

    rs_lifetime_hdr = (
        "#[test]\n"
        "fn test_static_lifetime() -> &'static str { // header note\n"
        '    let fake = "INV-SYNTH-RS-FAKE"; // eidos:fixture\n'  # eidos:fixture
        '    "INV-SYNTH-RS-REAL"\n'  # eidos:fixture
        "}\n"
    )
    assert _has_function_level_fixture(rs_lifetime_hdr, rel_path="tests/lt_test.rs") is False

    py_subscript_ret = (
        "def test_ret_subscript(a: int) -> dict[\n"
        "    str,\n"
        "    int,\n"
        "]:\n"
        '    """Synthetic docstring. eidos:fixture"""\n'
        "    return {}\n"
    )
    assert _has_function_level_fixture(py_subscript_ret, rel_path="tests/test_ret.py") is True


def test_m5_m6_m7_m8_m9_m10_m11_m12_m13_m14_l1_l2b_polyglot_ast_and_http(tmp_path: Path) -> None:
    """Verify Spring/NestJS braces, axios( {..} ), Rust lifetimes/cfg/impl, CRLF, __all__, #ifdef, PHP, Ruby, and overloads."""
    indexer = AstGrepIndexer()

    # M5 + M8: Spring @Secured({"ROLE_ADMIN"}) / @RolesAllowed({"ADMIN"}) + CRLF class @RequestMapping
    java_crlf = (
        "\r\n".join(
            [f"// header line {i}" for i in range(35)]
            + [
                "@RestController",
                '@Secured({"ROLE_OPERATOR"})',
                '@RequestMapping("/api/v2")',
                "public class AdminController {",
                '    @RolesAllowed({"ROLE_ADMIN"})',
                '    @GetMapping("/users")',
                "    public List<String> users() { return List.of(); }",
                "}",
            ]
        )
        + "\r\n"
    )
    spring_eps = extract_http_endpoints_with_metadata(indexer, Path("AdminController.java"), java_crlf)
    assert len(spring_eps) == 1
    assert spring_eps[0].path == "/api/v2/users"
    assert spring_eps[0].auth_mode == "authorize"
    assert "ADMIN" in spring_eps[0].auth_roles
    assert "OPERATOR" in spring_eps[0].auth_roles

    # M5 + M8: NestJS @ApiResponse({ status: 200 }) + CRLF @Controller('orders')
    nest_crlf = (
        "\r\n".join(
            [f"// ts header {i}" for i in range(35)]
            + [
                "@ApiTags({ group: 'sales' })",
                "@UseGuards(JwtAuthGuard)",
                "@Controller('orders')",
                "export class OrdersController {",
                "  @UseGuards(AdminGuard)",
                "  @ApiResponse({ status: 200 })",
                "  @Post('submit')",
                "  submit() { return {}; }",
                "}",
            ]
        )
        + "\r\n"
    )
    nest_eps = extract_http_endpoints_with_metadata(indexer, Path("orders.controller.ts"), nest_crlf)
    assert len(nest_eps) == 1
    assert nest_eps[0].method == "POST"
    assert nest_eps[0].path == "/orders/submit"
    assert nest_eps[0].auth_mode == "authorize"
    assert {"JwtAuthGuard", "AdminGuard"} <= set(nest_eps[0].auth_policies)

    # M6: axios(\n  { url: "/api/orders", method: "POST" }\n) + single-quoted https:// URL safety
    ts_req_src = (
        "export async function sendOrder() {\n"
        "  await axios(\n"
        '    { url: "/api/orders", method: "POST" }\n'
        "  );\n"
        "  await fetch('https://api.example.com/v1/catalog');\n"
        "}\n"
    )
    ts_reqs = indexer.extract_http_requests(Path("client.ts"), ts_req_src)
    req_names = {s.name for s in ts_reqs}
    assert "POST /api/orders" in req_names
    assert "GET /v1/catalog" in req_names

    # M7: Rust lifetimes ('a, 'static) do not disable comment blanking for commented-out routes
    rust_http_src = (
        "pub fn build_router<'a>(label: &'a str, s: &'static str) {\n"
        '    // app.route("/dead_commented", axum::routing::get(dead_handler));\n'
        '    app.route("/live_endpoint", axum::routing::post(live_handler));\n'
        "}\n"
    )
    assert "/dead_commented" not in _blank_comments_outside_strings(rust_http_src, hash_comments=False)
    rs_eps = indexer.extract_http_endpoints(Path("router.rs"), rust_http_src)
    assert [e.name for e in rs_eps] == ["POST /live_endpoint"]

    # M9: Rust #[cfg(not(test))] and #[doc = "cfg(test)"] preserved while #[cfg(test)] excluded
    rust_imp_src = (
        '#[doc = "mentions cfg(test) in rustdoc"]\n'
        "use crate::doc_client::DocClient;\n"
        '#[cfg(feature = "live" /* not a test gate */)]\n'
        "use crate::feat_client::FeatClient;\n"
        "#[cfg(not(test))]\n"
        "use crate::prod_client::ProdClient;\n"
        "#[cfg(all(unix, not(any(test, doctest))))]\n"
        "mod unix_driver;\n"
        "#[cfg_attr(cfg(unix), allow(test))]\n"
        "use crate::cfg_attr_client::CfgAttrClient;\n"
        "#[cfg(test)]\n"
        "use crate::test_mock::TestMock;\n"
        "#[cfg(all(test, not(windows)))]\n"
        "mod win_test_only;\n"
    )
    rs_imps = indexer.extract_imports(Path("src/lib.rs"), rust_imp_src)
    assert "crate::doc_client::DocClient" in rs_imps
    assert "crate::feat_client::FeatClient" in rs_imps
    assert "crate::prod_client::ProdClient" in rs_imps
    assert "self::unix_driver" in rs_imps
    assert "crate::cfg_attr_client::CfgAttrClient" in rs_imps
    assert "crate::test_mock::TestMock" not in rs_imps
    assert "self::win_test_only" not in rs_imps

    # C# ASP.NET Core base + endpoint metadata smoke check
    cs_base = '[Route("api/[controller]")]\npublic abstract class BaseCtrl {}\n'
    cs_child = "public class ItemsController : BaseCtrl {\n  [HttpGet]\n  public int Get() => 1;\n}\n"
    cs_bases = collect_aspnet_core_controller_bases([(Path("BaseCtrl.cs"), cs_base)])
    cs_eps = extract_http_endpoints_with_metadata(
        indexer, Path("ItemsController.cs"), cs_child, base_controllers=cs_bases
    )
    assert [e.path for e in cs_eps] == ["/api/items"]

    # M13: Ruby require_relative prefixes './' and resolves sibling .rb files
    rb_imp_src = 'require "json"\nrequire_relative "billing_helper"\nrequire_relative "../shared/tax"\n'
    rb_imps = indexer.extract_imports(Path("app/services/order.rb"), rb_imp_src)
    assert rb_imps == ["json", "./billing_helper", "../shared/tax"]
    known_rb = {"app/services/order.rb", "app/services/billing_helper.rb", "app/shared/tax.rb"}
    mod_map_rb = build_module_to_file_map(known_rb)
    assert resolve_import_target_file("app/services/order.rb", "./billing_helper", known_rb, mod_map_rb) == (
        "app/services/billing_helper.rb"
    )
    assert resolve_import_target_file("app/services/order.rb", "../shared/tax", known_rb, mod_map_rb) == (
        "app/shared/tax.rb"
    )

    # M10: Python static vs dynamic __all__
    assert _extract_python_dunder_all_from_source(
        '__all__ = ["Alpha"]\n__all__.extend(["Beta"])\n__all__.append("Gamma")\n'
    ) == {
        "Alpha",
        "Beta",
        "Gamma",
    }
    assert _extract_python_dunder_all_from_source("__all__ = []\n") == set()
    assert (
        _extract_python_dunder_all_from_source('__all__ = [name for name in dir() if not name.startswith("_")]\n')
        is None
    )
    assert _extract_python_dunder_all_from_source('__all__ = ["Alpha"]\n__all__ += dynamic_exports()\n') is None
    assert _extract_python_dunder_all_from_source('__all__ = ["Alpha"]\n__all__.extend(other.__all__)\n') is None
    dyn_py_syms = indexer.extract_symbols(
        Path("pkg/__init__.py"),
        "__all__ = [k for k in globals()]\ndef exported_fn() -> int:\n    return 1\n",
    )
    assert any(s.name == "exported_fn" and s.is_boundary_export for s in dyn_py_syms)

    # M11: C/C++ #ifdef / #ifndef inside #if 0 never pops outer #if 0 early
    cpp_preproc = (
        "#if 0\n"
        "#ifdef ENABLE_EXPERIMENTAL\n"
        "void dead_inside_ifdef() {}\n"
        "#else\n"
        "void dead_inside_else() {}\n"
        "#endif\n"
        "void dead_after_nested_ifdef() {}\n"
        "#endif\n"
        "#ifndef GUARD_MACRO\n"
        "void live_guarded_fn() {}\n"
        "#endif\n"
    )
    blanked_cpp = _blank_disabled_preproc_blocks(cpp_preproc)
    assert "dead_after_nested_ifdef" not in blanked_cpp
    assert "live_guarded_fn" in blanked_cpp

    # M12 + L2b: PHP _php_literal escaped backslashes + case-insensitive use FUNCTION / CONST
    php_src = (
        "<?php\n"
        "namespace App\\Consumer;\n"
        "use FUNCTION App\\Helpers\\format_currency;\n"
        "use App\\Config\\{FUNCTION load_flags, CONST DEFAULT_LOCALE};\n"
        'require_once __DIR__ . "\\\\bootstrap.php";\n'
    )
    php_imps = extract_php_imports(Path("src/Consumer/Runner.php"), php_src)
    assert "App\\Helpers\\format_currency" in php_imps
    assert "App\\Config\\load_flags" in php_imps
    assert "App\\Config\\DEFAULT_LOCALE" in php_imps
    assert "./bootstrap.php" in php_imps

    from ast_grep_py import SgRoot

    str_node_ok = SgRoot('<?php $s = "handles App\\\\Service";', "php").root().find(kind="encapsed_string")
    assert str_node_ok is not None and _php_literal(str_node_ok) == "handles App\\Service"
    str_node_bad = SgRoot('<?php $s = "invalid \\q escape";', "php").root().find(kind="encapsed_string")
    assert str_node_bad is not None and _php_literal(str_node_bad) is None

    # M14: Rust impl MyTrait for MyStruct and impl<T> GenericBox<T> caller_symbol resolution
    rust_ref_src = (
        "pub struct MyStruct;\n"
        "pub struct GenericBox<T>(pub T);\n"
        "impl MyTrait for MyStruct {\n"
        "    fn execute(&self) {\n"
        "        dispatch_target();\n"
        "    }\n"
        "}\n"
        "impl<T> GenericBox<T> {\n"
        "    pub fn unwrap_item(&self) {\n"
        "        decode_payload();\n"
        "    }\n"
        "}\n"
    )
    rs_refs = indexer.extract_references(Path("src/service.rs"), rust_ref_src)
    caller_by_ref = {r.referenced_symbol: r.caller_symbol for r in rs_refs}
    assert caller_by_ref.get("dispatch_target") == "MyStruct.execute"
    assert caller_by_ref.get("decode_payload") == "GenericBox.unwrap_item"

    # L1: Reordering overloaded Java methods produces identical public_symbol_map and non-structural diff
    java_v1 = (
        "public class Formatter {\n"
        "    public String format(String value) { return value; }\n"
        "    public String format(int count) { return Integer.toString(count); }\n"
        "}\n"
    )
    java_v2 = (
        "public class Formatter {\n"
        "    public String format(int count) { return Integer.toString(count); }\n"
        "    public String format(String value) { return value; }\n"
        "}\n"
    )
    assert public_symbol_map(java_v1, "Formatter.java") == public_symbol_map(java_v2, "Formatter.java")
    pub_diff = diff_public_symbols(java_v1, java_v2, "Formatter.java")
    assert (pub_diff.added, pub_diff.removed, pub_diff.changed) == ([], [], [])
    is_struct, struct_reasons = has_structural_changes(java_v1, java_v2, "Formatter.java")
    assert (is_struct, struct_reasons) == (False, [])


def test_h15_h16_m16_m17_l4_l5_traversal_fts_and_affected_tests(tmp_path: Path) -> None:
    """Verify traversal instr/json_each/.eidos/max_imports, FTS IGNORECASE/ESCAPE/json_each, and Tier 4 Go tests."""
    # Guardrail #4: affected_tests.py must never import eidos.vcs
    aff_src = (
        Path(__file__).resolve().parent.parent / "src" / "eidos" / "core" / "index" / "graph" / "affected_tests.py"
    ).read_text(encoding="utf-8")
    aff_tree = ast.parse(aff_src)
    for node in ast.walk(aff_tree):
        if isinstance(node, ast.Import):
            assert all(not alias.name.startswith("eidos.vcs") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("eidos.vcs")

    db_path = tmp_path / "scale.db"
    conn = open_cache_connection(db_path)
    try:
        ensure_cache_schema(conn)
        # H15 + M16a: Insert 605 entities including CMP-FOO1BAR and CMP-FOO_BAR + 1,050 FTS rows matching 'quasar flux'
        with _immediate_write_transaction(conn):
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('CMP-FOO1BAR', 'tech/component', 'Foo1Bar', 'active', 'DOM-A', '.eidos/components/foo1.md', ?);",
                (
                    orjson.dumps(
                        {"id": "CMP-FOO1BAR", "type": "tech/component", "title": "Foo1Bar", "status": "active"}
                    ).decode(),
                ),
            )
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('CMP-FOO_BAR', 'tech/component', 'Foo_Bar', 'active', 'DOM-A', '.eidos/components/foo_u.md', ?);",
                (
                    orjson.dumps(
                        {"id": "CMP-FOO_BAR", "type": "tech/component", "title": "Foo_Bar", "status": "active"}
                    ).decode(),
                ),
            )
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('CMP-FOOXBAR', 'tech/component', 'FooXBar', 'active', 'DOM-A', '.eidos/components/foox.md', ?);",
                (
                    orjson.dumps(
                        {"id": "CMP-FOOXBAR", "type": "tech/component", "title": "FooXBar", "status": "active"}
                    ).decode(),
                ),
            )
            conn.execute(
                "INSERT INTO edges VALUES ('CMP-FOO1BAR', 'CMP-FOO_BAR', 'depends_on', 'declared_spec', 'spec');"
            )
            conn.execute(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) "
                "VALUES ('CMP-FOO_BAR', 'Underscore Target', '', 'quasar flux', 'CMP-FOO_BAR tech/component', '');"
            )
            conn.execute(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) "
                "VALUES ('CMP-FOOXBAR', 'Wildcard Decoy', '', 'quasar flux', 'CMP-FOOXBAR tech/component', '');"
            )
            bulk_entities = []
            bulk_fts = []
            for i in range(1050):
                eid = f"CMP-BULK-{i:04d}"
                bulk_entities.append(
                    (
                        eid,
                        "tech/component",
                        f"Bulk {i}",
                        "active",
                        "DOM-A",
                        f"eidos/components/b{i}.md",
                        orjson.dumps(
                            {"id": eid, "type": "tech/component", "title": f"Bulk {i}", "status": "active"}
                        ).decode(),
                    )
                )
                bulk_fts.append((eid, f"Bulk {i}", "", "quasar flux", f"{eid} tech/component", ""))
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
                bulk_entities,
            )
            conn.executemany(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) VALUES (?, ?, ?, ?, ?, ?);",
                bulk_fts,
            )

        # H15: CMP-FOO_BAR is NOT dropped as a false '_' LIKE cycle when traversing from CMP-FOO1BAR
        walk = execute_k_hop_traversal(conn, "CMP-FOO1BAR", max_depth=1)
        assert {w["id"] for w in walk} == {"CMP-FOO1BAR", "CMP-FOO_BAR"}

        # M16a: >= 600 seed IDs succeed via json_each(?) without compound SELECT crash
        seeds_600 = [f"CMP-BULK-{i:04d}" for i in range(600)]
        walk_600 = execute_k_hop_traversal(conn, seeds_600, max_depth=1)
        assert len(walk_600) == 600

        # M17a: query_spec_catalog_in_db preserves leading dot on '.eidos/components/foo1.md'
        dot_eidos = tmp_path / ".eidos"
        (dot_eidos / "components").mkdir(parents=True)
        (dot_eidos / "components" / "foo1.md").write_text("# Foo1\n", encoding="utf-8")
        specs_by_id, _ = query_spec_catalog_in_db(conn, dot_eidos, repo_root=tmp_path)
        assert specs_by_id["CMP-FOO1BAR"][0] == tmp_path / ".eidos" / "components" / "foo1.md"

        # H16 + M16b: Lowercase 'cmp-foo_bar quasar flux' boosts CMP-FOO_BAR #1 (not CMP-FOOXBAR) across >1,050 AND matches
        fts_hits = execute_fts_query(conn, "cmp-foo_bar quasar flux", limit=5, use_semantic=False)
        assert fts_hits[0]["id"] == "CMP-FOO_BAR"
        if len(fts_hits) > 1 and fts_hits[1]["id"] == "CMP-FOOXBAR":
            assert fts_hits[0]["rank"] < fts_hits[1]["rank"] - 500.0

        # L5: compute_governance_health tolerates non-numeric max_imports in ratchet_baseline
        with _immediate_write_transaction(conn):
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('ARCH-BAD', 'tech/architecture', 'Arch', 'active', 'DOM-A', 'eidos/arch.md', ?);",
                (
                    orjson.dumps(
                        {
                            "id": "ARCH-BAD",
                            "type": "tech/architecture",
                            "title": "Arch",
                            "import_boundaries": {
                                "ratchet_baseline": [{"from": "A", "to": "B", "max_imports": "invalid"}]
                            },
                        }
                    ).decode(),
                ),
            )
        health = compute_governance_health(conn, tmp_path, tmp_path / "eidos")
        assert health["ratchet_debt"] == {"entry_count": 1, "total_max_imports": 0}
    finally:
        conn.close()

    # L4: Tier 4 git_cochange_sibling_tests includes same-package Go *_test.go whitebox tests
    go_repo = tmp_path / "go_repo"
    go_eidos = _init_minimal_repo(go_repo)
    (go_repo / "pkg" / "alpha").mkdir(parents=True)
    (go_repo / "pkg" / "beta").mkdir(parents=True)
    (go_repo / "go.mod").write_text("module example.com/acme\n\ngo 1.22\n", encoding="utf-8")
    (go_repo / "pkg" / "alpha" / "alpha.go").write_text(
        "package alpha\nfunc Alpha() int { return 1 }\n", encoding="utf-8"
    )
    (go_repo / "pkg" / "beta" / "beta.go").write_text("package beta\nfunc Beta() int { return 2 }\n", encoding="utf-8")
    (go_repo / "pkg" / "beta" / "beta_test.go").write_text(
        'package beta\nimport "testing"\nfunc TestBeta(t *testing.T) { _ = Beta() }\n',
        encoding="utf-8",
    )
    (go_eidos / "architecture" / "containers" / "go_svc.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-GO\n"
        "title: Go Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Go 1.22\n"
        "domain: DOM-COMMERCE\n"
        "source_path: pkg\n"
        "---\n"
        "# Container: Go Service\n",
        encoding="utf-8",
    )
    idx_go = ArchitecturalIndex(repo_root=go_repo, eidos_dir=go_eidos)
    try:
        idx_go.sync()
        gconn = idx_go._get_connection()
        with _immediate_write_transaction(gconn):
            gconn.execute("INSERT OR REPLACE INTO git_file_commits VALUES ('pkg/alpha/alpha.go', 5, 5.0, 1700000000);")
            gconn.execute("INSERT OR REPLACE INTO git_file_commits VALUES ('pkg/beta/beta.go', 5, 5.0, 1700000000);")
            gconn.execute(
                "INSERT OR REPLACE INTO git_cochange_pairs VALUES ('pkg/alpha/alpha.go', 'pkg/beta/beta.go', 5, 5.0, 1700000000);"
            )
            gconn.execute("INSERT OR REPLACE INTO git_cochange_state VALUES ('status', 'ok');")
            gconn.execute("INSERT OR REPLACE INTO git_cochange_state VALUES ('total_weighted_commits', '50.0');")
        affected = compute_affected_tests(gconn, go_repo, go_eidos, ["pkg/alpha/alpha.go"], include_cochange=True)
        assert any(
            r["file"] == "pkg/beta/beta_test.go" and r["tier"] == TIER_GIT_COCHANGE_SIBLING_TESTS for r in affected
        )
    finally:
        idx_go.close()


def test_h12_h13_h14_m15_m16c_m17b_m19_context_budgets_globs_and_queries(tmp_path: Path) -> None:
    """Verify TieredContextSlice 5->4 cache invalidation, compact md_ub, anchor pruning, symlinks, and context SQL."""
    # H12(a): 5 -> 4 component transition when _compact_decisions=True must NOT violate token budget
    heavy_decs = [
        {
            "id": f"DEC-HEAVY-{i}",
            "title": f"Heavy Decision {i} With Extended Architectural Context",
            "decision": "Enforce strict deterministic serialization across distributed partitions. " * 4,
            "rationale": "Avoids split-brain state divergence under concurrent writes. " * 4,
        }
        for i in range(6)
    ]
    comps_5: list[dict[str, Any]] = [
        {"id": "CNT-MAIN", "title": "Main Container", "type": "tech/container", "decisions": heavy_decs},
        *[
            {"id": f"CMP-SUB-{i}", "title": f"Sub Component {i}", "type": "tech/component", "container": "CNT-MAIN"}
            for i in range(1, 5)
        ],
    ]
    sl_5_to_4 = TieredContextSlice(
        tier="guardrails",
        query={"component": "CNT-MAIN"},
        components=comps_5,
        matched_reasons={str(c["id"]): ["Direct match"] for c in comps_5},
    )
    sl_5_to_4._compact_decisions = True
    sl_5_to_4._enforce_token_budget(primary_cids={"CNT-MAIN"}, tier_budgets={"guardrails": 260})
    assert sl_5_to_4._estimate_tokens() <= 260
    assert len(sl_5_to_4.to_json()) // 4 <= 260

    # H12(b): Compact component #2 with heavy invariants + contracts must NOT under-bound md_ub and over-evict #1
    tail_invs = [
        {"id": f"RULE-TAIL-{i}", "rule": "Tail component invariant rule prose padding for markdown bounds. " * 3}
        for i in range(6)
    ]
    comps_3: list[dict[str, Any]] = [
        {"id": "CNT-KEEP-0", "title": "Primary Keep", "type": "tech/container"},
        {"id": "CMP-KEEP-1", "title": "Secondary Keep", "type": "tech/component", "container": "CNT-KEEP-0"},
        {
            "id": "CNT-HEAVY-TAIL",
            "title": "Heavy Tail Container",
            "type": "tech/container",
            "contracts": {"provides": ["CTR-A", "CTR-B", "CTR-C"], "consumes": ["CTR-D", "CTR-E"]},
            "invariants": tail_invs,
        },
    ]
    sl_2_only = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/keep.py"]},
        components=[dict(comps_3[0]), dict(comps_3[1])],
        matched_reasons={"CNT-KEEP-0": ["Direct"], "CMP-KEEP-1": ["Direct"]},
    )
    target_budget = max(sl_2_only._estimate_tokens() + 15, len(sl_2_only.to_json()) // 4 + 15)

    sl_3_to_2 = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/keep.py"]},
        components=[dict(c) for c in comps_3],
        matched_reasons={str(c["id"]): ["Direct"] for c in comps_3},
    )
    sl_3_to_2._compact_decisions = True
    assert sl_3_to_2._exceeds_budget(target_budget) is True
    sl_3_to_2._pop_item(sl_3_to_2.components)
    assert sl_3_to_2._exceeds_budget(target_budget) is False
    assert [c["id"] for c in sl_3_to_2.components] == ["CNT-KEEP-0", "CMP-KEEP-1"]

    # Non-tail pop (idx=0) shifting heavy primary component into slot 0 invalidates _md_ok cache
    sl_idx0 = TieredContextSlice(
        tier="guardrails",
        query={"files": ["src/keep.py"]},
        components=[
            {"id": "CMP-LIGHT", "title": "Light", "type": "tech/component"},
            {
                "id": "CMP-HEAVY",
                "title": "Heavy",
                "type": "tech/component",
                "decisions": [
                    {
                        "id": f"DEC-HVY-{k}",
                        "title": f"Heavy Decision {k}",
                        "decision": "Enforce strict validation " * 4,
                        "rationale": "Avoid regression " * 4,
                    }
                    for k in range(3)
                ],
            },
        ],
        matched_reasons={"CMP-LIGHT": ["Pad " * 80], "CMP-HEAVY": ["Direct"]},
    )
    sl_idx0._compact_decisions = True
    md_before_idx0 = sl_idx0._estimate_tokens()
    # Prime _md_ok = True while JSON exceeds mid_budget due to CMP-LIGHT's padded matched_reasons
    mid_budget = md_before_idx0 + 8
    assert sl_idx0._exceeds_budget(mid_budget) is True
    sl_idx0._pop_item(sl_idx0.components, 0)
    assert sl_idx0._estimate_tokens() > mid_budget
    assert sl_idx0._exceeds_budget(mid_budget) is True

    # H13: Anchor tier prunes CAP-*/INV-*/POL-* matched_reasons BEFORE evicting contracts or decisions
    bloated_reasons = {
        "CNT-ANCHOR": ["Source file match on 'src/app.py'"],
        "CTR-ANCHOR": ["Provided contract"],
        **{f"CAP-BLOAT-{i}": [f"Capability reason padding text {i} " * 4] for i in range(15)},
        **{f"POL-BLOAT-{i}": [f"Policy reason padding text {i} " * 4] for i in range(15)},
    }
    sl_anchor = TieredContextSlice(
        tier="anchor",
        query={"files": ["src/app.py"]},
        components=[
            {
                "id": "CNT-ANCHOR",
                "title": "Anchor Service",
                "type": "tech/container",
                "decisions": [{"id": "DEC-KEEP", "title": "Keep Decision", "decision": "Keep concise decision."}],
            }
        ],
        contracts=[{"id": "CTR-ANCHOR", "title": "Anchor API", "protocol": "openapi", "container": "CNT-ANCHOR"}],
        capabilities=[{"id": f"CAP-BLOAT-{i}", "title": f"Cap {i}"} for i in range(15)],
        policies=[{"id": f"POL-BLOAT-{i}", "title": f"Pol {i}"} for i in range(15)],
        matched_reasons=bloated_reasons,
    )
    sl_anchor._enforce_token_budget(primary_cids={"CNT-ANCHOR"}, tier_budgets={"anchor": 220})
    anchor_dict = sl_anchor.to_dict()
    assert [c["id"] for c in anchor_dict["contracts"]] == ["CTR-ANCHOR"]
    assert anchor_dict["components"][0].get("decisions")
    assert all(not k.startswith(("CAP-", "POL-")) for k in anchor_dict["matched_reasons"])

    # M17b: Dotfile co-change projection omits redundant source_file on exact single-file match
    sl_dot = TieredContextSlice(
        tier="guardrails",
        query={"files": ["./.github/workflows/ci.yml"]},
        co_changed_files=[
            {
                "file": "scripts/release.sh",
                "count": 4,
                "confidence": 0.8,
                "lift": 6.0,
                "source_file": ".github/workflows/ci.yml",
            }
        ],
    )
    assert "source_file" not in sl_dot.to_dict()["co_changed_files"][0]

    # H14 + M19: Symlink cycle & workspace escape protection in _walk_dirs + segment-aware symbol_mappings matching
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir(parents=True, exist_ok=True)
    (outside_dir / "leaked_subdir").mkdir()
    ws_root = tmp_path / "ws"
    (ws_root / "src" / "real").mkdir(parents=True)
    os.symlink("..", ws_root / "src" / "cycle_up")
    os.symlink(str(outside_dir), ws_root / "src" / "escape_out")

    glob_conn = sqlite3.connect(":memory:")
    try:
        glob_conn.row_factory = sqlite3.Row
        glob_conn.execute("CREATE TABLE symbol_mappings (symbol TEXT, entity_id TEXT, kind TEXT);")
        glob_conn.execute("INSERT INTO symbol_mappings VALUES ('src/sub/deep/nested.py', 'CMP-DEEP', 'source_path');")
        glob_conn.execute("INSERT INTO symbol_mappings VALUES ('src/top_planned.py', 'CMP-TOP', 'source_path');")

        assert split_brace_aware_csv("") == []
        (ws_root / "src" / "plain_file.txt").write_text("note\n", encoding="utf-8")
        (ws_root / "src" / ".git").mkdir()
        (ws_root / "src" / ".git" / "ignored.py").write_text("x = 1\n", encoding="utf-8")
        os.symlink("missing_target_xyz", ws_root / "src" / "broken_sym")
        planned_recursive = _expand_context_file_pattern(ws_root, glob_conn, "src/**/future_mod.py")
        assert "src/real/future_mod.py" in planned_recursive
        assert all(
            "escape_out" not in p and "leaked_subdir" not in p and "cycle_up" not in p for p in planned_recursive
        )
        planned_single_seg = _expand_context_file_pattern(ws_root, glob_conn, "src/*/future_mod.py")
        assert "src/real/future_mod.py" in planned_single_seg
        assert all(
            "escape_out" not in p and "leaked_subdir" not in p and "cycle_up" not in p for p in planned_single_seg
        )
        planned_brace = _expand_context_file_pattern(ws_root, glob_conn, "src/{real,other}/planned_b.py")
        assert "src/real/planned_b.py" in planned_brace
        assert _expand_context_file_pattern(
            ws_root, glob_conn, f"{ws_root.resolve().as_posix()}/src/real/future_*.py"
        ) == ["src/real/future__planned.py"]
        assert _expand_context_file_pattern(ws_root, glob_conn, "src/../src/real/future_*.py") == [
            "src/real/future__planned.py"
        ]
        assert _expand_context_file_pattern(ws_root, glob_conn, "src/*/../bad.py") == []
        assert _expand_context_file_pattern(ws_root, glob_conn, ".") == []

        shallow_star = _expand_context_file_pattern(ws_root, glob_conn, "src/*.py")
        assert "src/top_planned.py" in shallow_star
        assert "src/sub/deep/nested.py" not in shallow_star

        (ws_root / "src" / "real" / "live.py").write_text("x = 1\n", encoding="utf-8")
        assert _expand_context_file_pattern(ws_root, glob_conn, "src/**/*.py") == ["src/real/live.py"]
    finally:
        glob_conn.close()

    # M15 + M16c: Whitespace component, exact-before-LIKE component lookup, '_' escaping, and >400 scope IDs
    ctx_repo = tmp_path / "ctx_repo"
    ctx_eidos = _init_minimal_repo(ctx_repo)
    (ctx_eidos / "architecture" / "containers" / "api.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: API\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "domain: DOM-COMMERCE\n"
        "source_path: src/api\n"
        "---\n"
        "# API\n",
        encoding="utf-8",
    )
    (ctx_eidos / "architecture" / "containers" / "api_worker.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-API-WORKER\n"
        "title: API Worker\n"
        "status: active\n"
        "container_type: worker\n"
        "runtime: Python 3.12\n"
        "domain: DOM-COMMERCE\n"
        "source_path: src/worker\n"
        "---\n"
        "# API Worker\n",
        encoding="utf-8",
    )
    (ctx_eidos / "architecture" / "components" / "fooxbar.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-FOOXBAR\n"
        "title: FooXBar\n"
        "container: CNT-API-WORKER\n"
        "status: active\n"
        "source_path: src/worker\n"
        "---\n"
        "# FooXBar\n",
        encoding="utf-8",
    )
    idx_ctx = get_architectural_index(repo_root=ctx_repo, eidos_dir=ctx_eidos)
    try:
        idx_ctx.sync()
        # Whitespace-only --component returns honest empty slice (never entire catalog)
        ws_slice = get_context_slice(component="   ", eidos_dir=ctx_eidos, repo_root=ctx_repo)
        assert ws_slice.components == []

        # Exact CNT-API match does NOT pull in CNT-API-WORKER via substring LIKE
        exact_slice = get_context_slice(component="CNT-API", eidos_dir=ctx_eidos, repo_root=ctx_repo)
        assert [c["id"] for c in exact_slice.components] == ["CNT-API"]

        # Underscore in unmatched 'FOO_BAR' does NOT wildcard-match CMP-FOOXBAR
        under_slice = get_context_slice(component="FOO_BAR", eidos_dir=ctx_eidos, repo_root=ctx_repo)
        assert under_slice.components == []

        # M16c: Inject 420 1-hop dependency components on CNT-API so all_scope_ids * 3 > 1,200 SQLite vars
        cconn = idx_ctx._get_connection()
        with _immediate_write_transaction(cconn):
            dep_ents = []
            dep_edges = []
            for i in range(420):
                did = f"CMP-SCALE-DEP-{i:04d}"
                dep_ents.append(
                    (
                        did,
                        "tech/component",
                        f"Scale Dep {i}",
                        "active",
                        "DOM-COMMERCE",
                        f"eidos/architecture/components/sd{i}.md",
                        orjson.dumps(
                            {"id": did, "type": "tech/component", "title": f"Scale Dep {i}", "container": "CNT-API"}
                        ).decode(),
                    )
                )
                dep_edges.append(("CNT-API", did, "depends_on", "declared_spec", "scale"))
            cconn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
                dep_ents,
            )
            cconn.executemany("INSERT INTO edges VALUES (?, ?, ?, ?, ?);", dep_edges)
        large_slice = build_tiered_context_slice(idx_ctx, component="CNT-API", tier="guardrails", use_semantic=False)
        assert any(c["id"] == "CNT-API" for c in large_slice.components)
    finally:
        idx_ctx.close()


def test_m18_l3_eval_small_window_and_semantic_misaligned_blob(tmp_path: Path) -> None:
    """Verify retrieval eval honors window_commits < 5 (M18) and semantic query rejects misaligned blobs (L3)."""
    eval_repo = tmp_path / "eval_repo"
    eval_eidos = _init_minimal_repo(eval_repo)
    (eval_repo / "src" / "billing").mkdir(parents=True)
    (eval_eidos / "architecture" / "containers" / "billing.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "domain: DOM-COMMERCE\n"
        "source_path: src/billing\n"
        "---\n"
        "# Container: Billing Service\n\nProcesses invoice ledger settlements.\n",
        encoding="utf-8",
    )
    _git(eval_repo, "init")
    for step in range(1, 4):
        (eval_repo / "src" / "billing" / "ledger.py").write_text(
            f"def settle_invoice_v{step}() -> int:\n    return {step}\n",
            encoding="utf-8",
        )
        _git(eval_repo, "add", ".")
        _git(eval_repo, "commit", "-qm", f"Update billing invoice ledger settlement step {step}")

    idx_eval = ArchitecturalIndex(repo_root=eval_repo, eidos_dir=eval_eidos)
    try:
        idx_eval.sync()
        # With 3 commits in repo: default window_commits=50 -> insufficient_history, explicit window_commits=3 -> ok!
        rep_default = evaluate_retrieval_from_git_history(idx_eval, window_commits=50, use_semantic=False)
        assert rep_default.status == "insufficient_history"
        rep_three = evaluate_retrieval_from_git_history(idx_eval, window_commits=3, use_semantic=False)
        assert rep_three.status == "ok"
        assert rep_three.commits_scanned == 3

        # L3: Misaligned byte buffers return [] cleanly; aligned <f4 buffer returns exact cosine match
        econn = idx_eval._get_connection()
        valid_blob = pack_embedding_f32([1.0, 0.0, 0.0, 0.0])
        from eidos.core.index.semantic import HARRIER_MODEL_ID

        with _immediate_write_transaction(econn):
            econn.execute(
                "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) "
                "VALUES ('CNT-BILLING', 'sha', ?, ?);",
                (HARRIER_MODEL_ID, valid_blob),
            )
        assert query_semantic_embeddings(econn, b"") == []
        assert query_semantic_embeddings(econn, b"\x01\x02\x03") == []
        assert query_semantic_embeddings(econn, b"\x01\x02\x03\x04\x05") == []
        hits = query_semantic_embeddings(econn, valid_blob, tau_min=0.5)
        assert len(hits) == 1 and hits[0]["id"] == "CNT-BILLING"
    finally:
        idx_eval.close()


def test_inv_index_sync_and_context_hardening(tmp_path: Path) -> None:
    """Verify INV-INDEX-SYNC-AND-CONTEXT-HARDENING across storage, sync, polyglot AST/HTTP, traversal, FTS, and context."""
    test_m3_nested_immediate_write_transaction_savepoint(tmp_path / "p1")
    test_h6_m1_http_linker_malformed_yaml_and_container_owner_dedup(tmp_path / "p2")
    test_h7_h8_h10_h11_m2_m4_l2a_sync_and_spec_edges(tmp_path / "p3")
    test_h9_polyglot_callback_and_ruby_fixture_header_scans()
    test_m5_m6_m7_m8_m9_m10_m11_m12_m13_m14_l1_l2b_polyglot_ast_and_http(tmp_path / "p4")
    test_h15_h16_m16_m17_l4_l5_traversal_fts_and_affected_tests(tmp_path / "p5")
    test_h12_h13_h14_m15_m16c_m17b_m19_context_budgets_globs_and_queries(tmp_path / "p6")
    test_m18_l3_eval_small_window_and_semantic_misaligned_blob(tmp_path / "p7")


# ---------------------------------------------------------------------------
# Active-status propagation, solution tsconfig isolation & Git co-change
# ---------------------------------------------------------------------------


def _write_container(eidos_dir: Path, filename: str, cnt_id: str, title: str, source_path: str | list[str]) -> Path:
    if isinstance(source_path, list):
        sp_block = "source_path:\n" + "".join(f"  - {s}\n" for s in source_path)
    else:
        sp_block = f"source_path: {source_path}\n"
    return write_text(
        eidos_dir / "architecture" / "containers" / filename,
        f"---\ntype: tech/container\nid: {cnt_id}\ntitle: {title}\nstatus: active\n"
        f"container_type: service\nruntime: TypeScript\n{sp_block}---\n# Container: {title}\n",
    )


def test_c2_invariant_inherits_parent_spec_status(tmp_path: Path) -> None:
    """C2: _upsert_spec_invariants propagates normalized parent spec status instead of hardcoding 'active'."""
    repo = tmp_path / "c2_repo"
    init_repository(repo, title="C2 Status Repo")
    eidos_dir = repo / "eidos"

    write_text(
        eidos_dir / "policies" / "pol-active.md",
        "---\ntype: product/policy\nid: POL-ACTIVE\ntitle: Active Policy\nstatus: active\n"
        "category: governance\nseverity: advisory\ninvariants:\n"
        "  - id: INV-C2-ACTIVE-POL\n"  # eidos:fixture
        "    rule: Active policy rule.\n---\n# Active Policy\n",
    )
    write_text(
        eidos_dir / "policies" / "pol-retired.md",
        "---\ntype: product/policy\nid: POL-RETIRED\ntitle: Retired Policy\nstatus: retired\n"
        "category: governance\nseverity: blocking\ninvariants:\n"
        "  - id: INV-C2-RETIRED-POL\n"  # eidos:fixture
        "    rule: Retired policy rule.\n---\n# Retired Policy\n",
    )
    write_text(
        eidos_dir / "policies" / "pol-deprecated.md",
        "---\ntype: product/policy\nid: POL-DEPRECATED\ntitle: Deprecated Policy\nstatus: deprecated\n"
        "category: governance\nseverity: blocking\ninvariants:\n"
        "  - id: INV-C2-DEPRECATED-POL\n"  # eidos:fixture
        "    rule: Deprecated policy rule.\n---\n# Deprecated Policy\n",
    )
    _write_container(eidos_dir, "core.md", "CNT-CORE", "Core", "src/**")
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-retired.md",
        "---\ntype: tech/component\nid: CMP-RETIRED\ntitle: Retired Component\ncontainer: CNT-CORE\n"
        "status: retired\nsource_path: src/legacy.py\ninvariants:\n"
        "  - id: INV-C2-RETIRED-CMP\n"  # eidos:fixture
        "    rule: Retired component rule.\n---\n# Retired Component\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        rows = dict(
            conn.execute(
                "SELECT id, status FROM entities WHERE type = 'invariant' AND id LIKE 'INV-C2-%';"  # eidos:fixture
            ).fetchall()
        )
        assert rows == {
            "INV-C2-ACTIVE-POL": "active",  # eidos:fixture
            "INV-C2-RETIRED-POL": "retired",  # eidos:fixture
            "INV-C2-DEPRECATED-POL": "deprecated",  # eidos:fixture
            "INV-C2-RETIRED-CMP": "retired",  # eidos:fixture
        }

        # Updating parent spec status from active -> deprecated propagates on incremental sync
        pol_active = eidos_dir / "policies" / "pol-active.md"
        pol_active.write_text(
            pol_active.read_text(encoding="utf-8").replace("status: active", "status: deprecated"), encoding="utf-8"
        )
        idx.sync()
        updated_status = conn.execute(
            "SELECT status FROM entities WHERE id = 'INV-C2-ACTIVE-POL';"  # eidos:fixture
        ).fetchone()[0]
        assert updated_status == "deprecated"
    finally:
        idx.close()


def test_c6_solution_tsconfig_isolates_sibling_reference_baseurl_and_rootdirs(tmp_path: Path) -> None:
    """INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION (C6): Solution-style tsconfig.json isolates each referenced config's baseUrl and rootDirs independently."""
    repo = tmp_path / "c6_repo"
    init_repository(repo, title="C6 Solution Repo")
    eidos_dir = repo / "eidos"

    _write_container(eidos_dir, "app.md", "CNT-APP", "App", "src/app.ts")
    _write_container(eidos_dir, "util.md", "CNT-UTIL", "Util", "src/util.ts")
    _write_container(eidos_dir, "scripts.md", "CNT-SCRIPTS", "Scripts", "scripts/**")

    write_text(
        repo / "tsconfig.json",
        json.dumps(
            {
                "files": [],
                "references": [
                    {"path": "./tsconfig.app.json"},
                    {"path": "./tsconfig.node.json"},
                ],
            }
        ),
    )
    write_text(
        repo / "tsconfig.app.json",
        json.dumps(
            {
                "compilerOptions": {
                    "paths": {"@/*": ["./src/*"]},
                    "rootDirs": ["./src", "./generated"],
                }
            }
        ),
    )
    write_text(
        repo / "tsconfig.node.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": "./scripts",
                    "paths": {"@node/*": ["tools/*"]},
                    "rootDirs": ["./scripts", "./scripts_gen"],
                }
            }
        ),
    )

    write_text(repo / "src" / "app.ts", 'import { u } from "@/util";\nexport const x = u;\n')
    write_text(repo / "src" / "util.ts", "export const u = 1;\n")
    write_text(repo / "scripts" / "src" / "util.ts", "export const u = 999;\n")
    write_text(repo / "scripts" / "tools" / "cli.ts", "export const cli = 1;\n")
    write_text(repo / "scripts" / "task.ts", "export const task = 1;\n")

    known = {
        "src/app.ts",
        "src/util.ts",
        "scripts/src/util.ts",
        "scripts/tools/cli.ts",
        "scripts/task.ts",
    }
    ts_ctx = discover_ts_config_context(repo, known)
    root_cfg = ts_ctx.for_file("src/app.ts")
    assert root_cfg is not None
    assert root_cfg.root_dirs == ("src", "generated")

    # tsconfig.node.json's baseUrl ("./scripts") MUST NOT leak into tsconfig.app.json's "@/*" paths
    assert (
        resolve_import_target_file("src/app.ts", "@/util", known, {}, repo_root=repo, ts_context=ts_ctx)
        == "src/util.ts"
    )
    # tsconfig.node.json's own paths STILL resolve using its own baseUrl ("./scripts")
    assert (
        resolve_import_target_file("scripts/task.ts", "@node/cli", known, {}, repo_root=repo, ts_context=ts_ctx)
        == "scripts/tools/cli.ts"
    )

    # Full sync links CNT-APP -> CNT-UTIL (not CNT-SCRIPTS)
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        deps = {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        }
        assert ("CNT-APP", "CNT-UTIL") in deps
        assert ("CNT-APP", "CNT-SCRIPTS") not in deps
    finally:
        idx.close()

    # Reverse direction: first reference has baseUrl, second reference has paths without baseUrl
    rev_repo = tmp_path / "c6_rev_repo"
    write_text(
        rev_repo / "tsconfig.json",
        json.dumps({"files": [], "references": [{"path": "./tsconfig.app.json"}, {"path": "./tsconfig.node.json"}]}),
    )
    write_text(rev_repo / "tsconfig.app.json", json.dumps({"compilerOptions": {"baseUrl": "./src"}}))
    write_text(
        rev_repo / "tsconfig.node.json", json.dumps({"compilerOptions": {"paths": {"@node/*": ["./scripts/*"]}}})
    )
    write_text(rev_repo / "scripts" / "tool.ts", "export const t = 1;\n")
    write_text(rev_repo / "src" / "scripts" / "tool.ts", "export const t = 2;\n")
    rev_known = {"scripts/tool.ts", "src/scripts/tool.ts", "src/main.ts"}
    assert (
        resolve_import_target_file("src/main.ts", "@node/tool", rev_known, {}, repo_root=rev_repo) == "scripts/tool.ts"
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks required")
def test_c7_symlinked_tsconfig_dirty_check_and_cross_dir_lookup(tmp_path: Path) -> None:
    """C7: Repo-contained symlinked tsconfig.json (same-dir & cross-dir) marks dirty and resolves via lexical dir; escaping/excluded symlinks rejected."""
    # 1. Same-dir symlink: tsconfig.json -> tsconfig.base.json
    same_repo = tmp_path / "c7_same"
    init_repository(same_repo, title="C7 Same Dir")
    eidos_same = same_repo / "eidos"
    _write_container(eidos_same, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_same, "v1.md", "CNT-V1", "V1", "src/v1/**")
    _write_container(eidos_same, "v2.md", "CNT-V2", "V2", "src/v2/**")
    base_cfg = write_text(
        same_repo / "tsconfig.base.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/v1/*"]}}})
    )
    (same_repo / "tsconfig.json").symlink_to(base_cfg.name)
    write_text(same_repo / "src" / "v1" / "mod.ts", "export const v = 1;\n")
    write_text(same_repo / "src" / "v2" / "mod.ts", "export const v = 2;\n")
    write_text(same_repo / "src" / "a" / "index.ts", 'import { v } from "@/mod";\nexport const out = v;\n')

    idx_same = ArchitecturalIndex(db_path=eidos_same / ".cache" / "index.db", repo_root=same_repo, eidos_dir=eidos_same)
    try:
        idx_same.sync(force=True)
        assert idx_same.is_dirty() == (False, [], [])
        conn = idx_same._get_connection()
        assert {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        } == {("CNT-A", "CNT-V1")}

        # Editing symlink target marks index dirty and updates couplings incrementally
        write_text(base_cfg, json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/v2/*"]}}}))
        assert idx_same.is_dirty()[0] is True
        idx_same.sync()
        assert idx_same.is_dirty() == (False, [], [])
        assert {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        } == {("CNT-A", "CNT-V2")}
    finally:
        idx_same.close()

    # 2. Cross-dir symlink: tsconfig.json -> configs/tsconfig.shared.json (+ extends & target-relative fallback)
    cross_repo = tmp_path / "c7_cross"
    init_repository(cross_repo, title="C7 Cross Dir")
    eidos_cross = cross_repo / "eidos"
    _write_container(eidos_cross, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_cross, "b.md", "CNT-B", "B", "src/b/**")
    write_text(
        cross_repo / "configs" / "tsconfig.base.json",
        json.dumps({"compilerOptions": {"paths": {"@base/*": ["../src/b/*"]}}}),
    )
    shared_cfg = write_text(
        cross_repo / "configs" / "tsconfig.shared.json",
        json.dumps(
            {
                "extends": "./tsconfig.base.json",
                "compilerOptions": {
                    "baseUrl": "..",
                    "rootDirs": ["../src", "../gen"],
                    "paths": {
                        "@/*": ["./src/*"],
                        "@rel/*": ["../src/*"],
                    },
                },
            }
        ),
    )
    (cross_repo / "tsconfig.json").symlink_to("configs/tsconfig.shared.json")
    write_text(cross_repo / "src" / "b" / "mod.ts", "export const b = 1;\n")
    write_text(
        cross_repo / "src" / "a" / "index.ts",
        'import { b } from "@/b/mod";\nimport { b as br } from "@rel/b/mod";\nexport const out = [b, br];\n',
    )

    known_cross = {"src/a/index.ts", "src/b/mod.ts"}
    ctx_cross = discover_ts_config_context(cross_repo, known_cross)
    assert "" in ctx_cross.configs_by_dir
    assert ctx_cross.for_file("src/a/index.ts") is not None
    assert (
        resolve_import_target_file("src/a/index.ts", "@/b/mod", known_cross, {}, ts_context=ctx_cross) == "src/b/mod.ts"
    )
    assert (
        resolve_import_target_file("src/a/index.ts", "@rel/b/mod", known_cross, {}, ts_context=ctx_cross)
        == "src/b/mod.ts"
    )
    assert (
        resolve_import_target_file("src/a/index.ts", "@base/mod", known_cross, {}, ts_context=ctx_cross)
        == "src/b/mod.ts"
    )
    lazy_cfg = _resolve_nearest_ts_config_lazy(cross_repo, "src/a/index.ts")
    assert lazy_cfg is not None and lazy_cfg.config_dir == ""

    idx_cross = ArchitecturalIndex(
        db_path=eidos_cross / ".cache" / "index.db", repo_root=cross_repo, eidos_dir=eidos_cross
    )
    try:
        idx_cross.sync(force=True)
        assert idx_cross.is_dirty() == (False, [], [])
        conn = idx_cross._get_connection()
        assert {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        } == {("CNT-A", "CNT-B")}

        # Editing cross-dir symlink target marks dirty
        write_text(shared_cfg, json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}))
        assert idx_cross.is_dirty()[0] is True
        idx_cross.sync()
        assert idx_cross.is_dirty() == (False, [], [])
    finally:
        idx_cross.close()

    # 3. Escaping, dangling, nested-subproject, and excluded symlinks are rejected
    esc_repo = tmp_path / "c7_escape"
    init_repository(esc_repo, title="C7 Escape")
    write_text(
        esc_repo / "eidos" / "eidos.yaml",
        "version: 1\nworkspace:\n  exclude:\n    - ignored_dir/**\n",
    )
    nested_sub = esc_repo / "nested_sub"
    init_repository(nested_sub, title="Nested Sub")
    write_text(nested_sub / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
    outside = write_text(
        tmp_path / "outside_tsconfig.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}})
    )
    (esc_repo / "tsconfig.json").symlink_to(outside)
    (esc_repo / "jsconfig.json").symlink_to("does_not_exist.json")
    write_text(esc_repo / "ignored_dir" / "tsconfig.shared.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
    (esc_repo / "sub").mkdir()
    (esc_repo / "sub" / "tsconfig.json").symlink_to("../ignored_dir/tsconfig.shared.json")
    (esc_repo / "sub2").mkdir()
    (esc_repo / "sub2" / "tsconfig.json").symlink_to("../nested_sub/tsconfig.json")
    write_text(esc_repo / "src" / "a.ts", "export const a = 1;\n")

    esc_ctx = discover_ts_config_context(
        esc_repo,
        {"src/a.ts", "sub/b.ts", "sub2/c.ts"},
        nested_roots={nested_sub.resolve()},
        ws_exclude=("ignored_dir/**",),
    )
    assert esc_ctx.configs_by_dir == {}
    idx_esc = ArchitecturalIndex(
        db_path=esc_repo / "eidos" / ".cache" / "index.db", repo_root=esc_repo, eidos_dir=esc_repo / "eidos"
    )
    try:
        idx_esc.sync(force=True)
        dirty_esc, sha_esc = _check_polyglot_manifests_dirty(
            idx_esc._get_connection(), esc_repo.resolve(), ws_exclude=("ignored_dir/**",)
        )
        assert dirty_esc is False and sha_esc == ""
    finally:
        idx_esc.close()

    # 4. Cross-dir symlinked solution tsconfig whose references & extends target lexical root dir
    sym_sol = tmp_path / "c7_sym_solution"
    write_text(
        sym_sol / "configs" / "solution.json",
        json.dumps(
            {"extends": "./tsconfig.rootbase.json", "files": [], "references": [{"path": "./tsconfig.app.json"}]}
        ),
    )
    write_text(
        sym_sol / "tsconfig.rootbase.json",
        json.dumps({"compilerOptions": {"paths": {"@rbase/*": ["./src/base/*"]}}}),
    )
    write_text(
        sym_sol / "tsconfig.app.json",
        json.dumps({"compilerOptions": {"paths": {"@rapp/*": ["./src/app/*"]}}}),
    )
    (sym_sol / "tsconfig.json").symlink_to("configs/solution.json")
    write_text(sym_sol / "src" / "base" / "b.ts", "export const b = 1;\n")
    write_text(sym_sol / "src" / "app" / "a.ts", "export const a = 1;\n")
    sol_known = {"src/main.ts", "src/base/b.ts", "src/app/a.ts"}
    sol_ctx = discover_ts_config_context(sym_sol, sol_known)
    assert resolve_import_target_file("src/main.ts", "@rbase/b", sol_known, {}, ts_context=sol_ctx) == "src/base/b.ts"
    assert resolve_import_target_file("src/main.ts", "@rapp/a", sol_known, {}, ts_context=sol_ctx) == "src/app/a.ts"


def test_c8_cochange_unshallow_deepen_and_git_error_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C8: Co-change tracks .git/shallow signature so git fetch --unshallow / --deepen and transient git_error recover without --force."""
    from eidos.core.index.sync import cochange as cc_mod

    origin = tmp_path / "origin_repo"
    origin.mkdir()
    _git(origin, "init", "-b", "main")
    init_repository(origin, title="C8 Origin")
    eidos_dir = origin / "eidos"
    _write_container(eidos_dir, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_dir, "b.md", "CNT-B", "B", "src/b/**")
    _write_container(eidos_dir, "o.md", "CNT-O", "O", "src/o/**")

    for i in range(6):
        write_text(origin / "src" / "o" / f"f{i % 3}.py", f"O = {i}\n")
        _git(origin, "add", ".")
        _git(origin, "commit", "-m", f"filler {i}", "--quiet")
    for i in range(5):
        write_text(origin / "src" / "a" / "a.py", f"A = {i}\n")
        write_text(origin / "src" / "b" / "b.py", f"B = {i}\n")
        _git(origin, "add", ".")
        _git(origin, "commit", "-m", f"coedit {i}", "--quiet")

    # 1. Shallow clone (--depth=2) -> shallow_or_young, then git fetch --unshallow with UNCHANGED HEAD -> recovers automatically
    shallow = tmp_path / "shallow_clone"
    subprocess.run(["git", "clone", "--depth", "2", origin.as_uri(), str(shallow)], check=True, capture_output=True)
    head_before = _git(shallow, "rev-parse", "HEAD").stdout.strip()
    assert _read_git_shallow_signature(shallow) != ""
    assert _read_git_shallow_signature(tmp_path) == ""

    idx = ArchitecturalIndex(
        db_path=shallow / "eidos" / ".cache" / "index.db", repo_root=shallow, eidos_dir=shallow / "eidos"
    )
    try:
        idx.sync()
        conn = idx._get_connection()
        assert get_git_cochange_status(conn)["status"] == "shallow_or_young"
        assert idx.is_dirty() == (False, [], [])

        _git(shallow, "fetch", "--unshallow", "--quiet")
        assert _git(shallow, "rev-parse", "HEAD").stdout.strip() == head_before
        assert _read_git_shallow_signature(shallow) == ""
        assert is_cochange_dirty(conn, shallow) is True
        assert idx.is_dirty()[0] is True

        # Incremental sync (force=False!) recovers to ok and projects co_changed_with edge
        idx.sync()
        assert get_git_cochange_status(conn)["status"] == "ok"
        assert get_git_cochange_status(conn)["projected_edges"] >= 1
        assert idx.is_dirty() == (False, [], [])

        # 2. Transient git_error retries cleanly on next sync_git_cochange without force=True
        real_run = subprocess.run

        def _fail_log(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
            if "log" in cmd:
                return subprocess.CompletedProcess(cmd, returncode=128, stdout="", stderr="transient error")
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(cc_mod.subprocess, "run", _fail_log)
        err_res = sync_git_cochange(conn, shallow, eidos_dir=shallow / "eidos", force=True)
        conn.commit()
        assert err_res["mode"] == "git_error"
        assert is_cochange_dirty(conn, shallow) is False

        monkeypatch.setattr(cc_mod.subprocess, "run", real_run)
        rec_res = sync_git_cochange(conn, shallow, eidos_dir=shallow / "eidos", force=False)
        conn.commit()
        assert rec_res["mode"] == "full_rebuild"
        assert get_git_cochange_status(conn)["status"] == "ok"
        assert get_git_cochange_status(conn)["projected_edges"] >= 1
    finally:
        idx.close()

    # 3. Deepening a shallow clone (still shallow, boundary SHA changes with same file size & unchanged HEAD)
    deep_clone = tmp_path / "deepen_clone"
    subprocess.run(["git", "clone", "--depth", "2", origin.as_uri(), str(deep_clone)], check=True, capture_output=True)
    sig_d2 = _read_git_shallow_signature(deep_clone)
    idx_d = ArchitecturalIndex(
        db_path=deep_clone / "eidos" / ".cache" / "index.db", repo_root=deep_clone, eidos_dir=deep_clone / "eidos"
    )
    try:
        idx_d.sync()
        conn_d = idx_d._get_connection()
        assert get_git_cochange_status(conn_d)["status"] == "shallow_or_young"
        _git(deep_clone, "fetch", "--deepen=6", "--quiet")
        sig_d8 = _read_git_shallow_signature(deep_clone)
        assert sig_d8 != "" and sig_d8 != sig_d2
        assert is_cochange_dirty(conn_d, deep_clone) is True
        idx_d.sync()
        assert get_git_cochange_status(conn_d)["status"] == "ok"
    finally:
        idx_d.close()


def test_c9_cochange_retains_count1_pairs_no_incremental_edge_loss(tmp_path: Path) -> None:
    """C9: Full rebuild retains count-1 pairs so incremental sync matches full rebuild without edge loss."""
    repo = tmp_path / "c9_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    init_repository(repo, title="C9 Pair Retention")
    eidos_dir = repo / "eidos"
    _write_container(eidos_dir, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_dir, "b.md", "CNT-B", "B", "src/b/**")
    _write_container(eidos_dir, "o.md", "CNT-O", "O", "src/o/**")

    # 6 filler commits so total commits >= 5 and lift >= 1.5
    for i in range(6):
        write_text(repo / "src" / "o" / f"f{i % 3}.py", f"O = {i}\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"filler {i}", "--quiet")

    # Commit 7: 1st co-change of (a.py, b.py) -> initial full-rebuild sync MUST retain count=1
    write_text(repo / "src" / "a" / "a.py", "A = 1\n")
    write_text(repo / "src" / "b" / "b.py", "B = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "cochange 1", "--quiet")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        pair_1 = conn.execute(
            "SELECT cochange_count FROM git_cochange_pairs WHERE file_a = 'src/a/a.py' AND file_b = 'src/b/b.py';"
        ).fetchone()
        assert pair_1 is not None and pair_1[0] == 1

        # Commits 8 & 9: 2nd and 3rd co-change -> incremental sync reaches count=3 and projects co_changed_with edge
        for n in (2, 3):
            write_text(repo / "src" / "a" / "a.py", f"A = {n}\n")
            write_text(repo / "src" / "b" / "b.py", f"B = {n}\n")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", f"cochange {n}", "--quiet")

        idx.sync()
        pair_inc = conn.execute(
            "SELECT cochange_count FROM git_cochange_pairs WHERE file_a = 'src/a/a.py' AND file_b = 'src/b/b.py';"
        ).fetchone()
        assert pair_inc is not None and pair_inc[0] == 3
        inc_edges = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE provenance = 'git_cochange';"
            ).fetchall()
        }
        assert any(
            frozenset((s, t)) == frozenset(("CNT-A", "CNT-B")) and rt == "co_changed_with" for s, t, rt in inc_edges
        )

        # Full rebuild produces identical count and edges
        idx.sync(force=True)
        pair_full = conn.execute(
            "SELECT cochange_count FROM git_cochange_pairs WHERE file_a = 'src/a/a.py' AND file_b = 'src/b/b.py';"
        ).fetchone()
        assert pair_full is not None and pair_full[0] == 3
        full_edges = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE provenance = 'git_cochange';"
            ).fetchall()
        }
        assert inc_edges == full_edges
    finally:
        idx.close()


def test_c10_manifest_change_reprojects_and_deduplicates_cochange_edges(tmp_path: Path) -> None:
    """C10: Adding tsconfig.json (or package.json imports) triggers co-change edge reprojection to deduplicate against new static depends_on."""
    repo = tmp_path / "c10_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    init_repository(repo, title="C10 Dedup")
    eidos_dir = repo / "eidos"
    _write_container(eidos_dir, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_dir, "b.md", "CNT-B", "B", "src/b/**")
    _write_container(eidos_dir, "o.md", "CNT-O", "O", "src/o/**")

    for i in range(6):
        write_text(repo / "src" / "o" / f"f{i % 3}.ts", f"export const o = {i};\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"filler {i}", "--quiet")

    for i in range(5):
        write_text(repo / "src" / "b" / "mod.ts", f"export const b = {i};\n")
        write_text(repo / "src" / "a" / "index.ts", f'import {{ b }} from "@b/mod";\nexport const a = b + {i};\n')
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"coedit {i}", "--quiet")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE rel_type = 'depends_on';").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0] >= 1

        # Add tsconfig.json without committing (HEAD unchanged) -> incremental sync adds depends_on and deduplicates co_changed_with!
        write_text(repo / "tsconfig.json", json.dumps({"compilerOptions": {"paths": {"@b/*": ["./src/b/*"]}}}))
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        deps = {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        }
        assert ("CNT-A", "CNT-B") in deps
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0] == 0
    finally:
        idx.close()


def test_c22_package_json_imports_nested_exports_trailing_slash_query_hash(tmp_path: Path) -> None:
    """C22.1-C22.4: package.json imports, nested conditional exports, trailing-slash dir-only probing, and Vite query/hash stripping."""
    # 1. C22.2: Nested conditional exports in package.json for tsconfig extends
    assert _extract_pkg_export_target(None) is None
    assert _extract_pkg_export_targets({"import": {"types": "./types.json", "default": "./base.json"}}) == [
        "./base.json",
        "./types.json",
    ]
    assert _extract_pkg_export_targets(["./first.json", {"node": {"default": "./second.json"}}]) == [
        "./first.json",
        "./second.json",
    ]

    ext_repo = tmp_path / "c22_nested_exports"
    write_text(
        ext_repo / "node_modules" / "@acme" / "deep" / "package.json",
        json.dumps(
            {
                "name": "@acme/deep",
                "exports": {
                    "./base": {"import": {"types": "./configs/types.json", "default": "./configs/base.json"}},
                    ".": {"node": {"import": {"default": "./root.json"}}},
                },
            }
        ),
    )
    write_text(
        ext_repo / "node_modules" / "@acme" / "deep" / "configs" / "base.json",
        json.dumps({"compilerOptions": {"paths": {"@deep/*": ["../../../../src/deep/*"]}}}),
    )
    write_text(
        ext_repo / "node_modules" / "@acme" / "deep" / "root.json",
        json.dumps({"compilerOptions": {"paths": {"@deeproot/*": ["../../../src/root/*"]}}}),
    )
    write_text(
        ext_repo / "node_modules" / "str-exp" / "package.json",
        json.dumps({"name": "str-exp", "exports": "./preset.json"}),
    )
    write_text(
        ext_repo / "node_modules" / "str-exp" / "preset.json",
        json.dumps({"compilerOptions": {"paths": {"@strexp/*": ["../../src/strexp/*"]}}}),
    )
    write_text(
        ext_repo / "tsconfig.json",
        json.dumps({"extends": ["@acme/deep/base", "@acme/deep", "str-exp"]}),
    )
    ext_known = {"src/app.ts", "src/deep/a.ts", "src/root/b.ts", "src/strexp/c.ts"}
    ext_ctx = discover_ts_config_context(ext_repo, ext_known)
    assert resolve_import_target_file("src/app.ts", "@deep/a", ext_known, {}, ts_context=ext_ctx) == "src/deep/a.ts"
    assert resolve_import_target_file("src/app.ts", "@deeproot/b", ext_known, {}, ts_context=ext_ctx) == "src/root/b.ts"
    assert resolve_import_target_file("src/app.ts", "@strexp/c", ext_known, {}, ts_context=ext_ctx) == "src/strexp/c.ts"

    # 2. C22.1: package.json "imports" (#utils/*, nested conditions, exact, trailing-slash, external, disk fallback, dirty check, non-misleading warning)
    pkg_repo = tmp_path / "c22_pkg_imports"
    init_repository(pkg_repo, title="C22 Pkg Imports")
    eidos_pkg = pkg_repo / "eidos"
    _write_container(eidos_pkg, "app.md", "CNT-APP", "App", "src/app/**")
    _write_container(eidos_pkg, "utils.md", "CNT-UTILS", "Utils", "src/utils/**")
    pkg_file = write_text(
        pkg_repo / "package.json",
        json.dumps(
            {
                "name": "pkg-imports-demo",
                "version": "1.0.0",
                "imports": {
                    "#utils/*": "./src/utils/*.js",
                    "#exact": "./src/utils/exact.ts",
                    "#cond/*": {"import": {"types": "./src/utils/*.d.ts", "default": "./src/utils/*.ts"}},
                    "#legacy/": "./src/utils/",
                    "#ext/*": "external-pkg/*",
                    "#ext-exact": "lodash",
                    "#ext-slash/": "ext-dir/",
                    "#disabled/*": None,
                    "invalid-no-hash/*": "./src/utils/*",
                },
            }
        ),
    )
    write_text(pkg_repo / "src" / "utils" / "fmt.ts", "export const fmt = 1;\n")
    write_text(pkg_repo / "src" / "utils" / "exact.ts", "export const exact = 1;\n")
    write_text(pkg_repo / "src" / "utils" / "cond.ts", "export const cond = 1;\n")
    write_text(pkg_repo / "src" / "utils" / "unowned_disk.ts", "export const diskOnly = 1;\n")
    write_text(
        pkg_repo / "src" / "app" / "main.ts",
        'import { fmt } from "#utils/fmt";\n'
        'import { exact } from "#exact";\n'
        'import { cond } from "#cond/cond";\n'
        'import { fmt as lfmt } from "#legacy/fmt";\n'
        'import { ext } from "#ext/foo";\n'
        'import extExact from "#ext-exact";\n'
        'import extSlash from "#ext-slash/bar";\n'
        "export const out = [fmt, exact, cond, lfmt, ext, extExact, extSlash];\n",
    )

    pkg_known = {"src/app/main.ts", "src/utils/fmt.ts", "src/utils/exact.ts", "src/utils/cond.ts"}
    assert (
        resolve_import_target_file("src/app/main.ts", "#utils/fmt", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#exact", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/exact.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#cond/cond", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/cond.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#legacy/fmt", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#utils/fmt?raw", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#utils/fmt#part", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert _discover_package_json_imports(None) == {}
    assert _discover_package_json_imports(tmp_path / "missing_dir") == {}
    assert _lookup_pkg_imports_for_file({}, "src/app/main.ts") == []
    assert _resolve_nearest_pkg_imports_lazy(None, "src/app/main.ts") == []
    assert _resolve_nearest_pkg_imports_lazy(tmp_path / "missing_dir", "src/app/main.ts") == []
    assert _is_external_pkg_import_for_file("src/app/main.ts", "react", pkg_repo, None) is False
    assert _resolves_pkg_import_on_disk("src/app/main.ts", "#utils/unowned_disk", None, None) is False
    assert _resolves_pkg_import_on_disk("src/app/main.ts", "react", pkg_repo, None) is False
    assert _resolves_pkg_import_on_disk("src/app/main.ts", "#utils/unowned_disk", pkg_repo, None) is True

    # Full sync resolves #utils/* into CNT-APP -> CNT-UTILS without any tsconfig.json, and emits ZERO unresolved warnings
    idx_pkg = ArchitecturalIndex(db_path=eidos_pkg / ".cache" / "index.db", repo_root=pkg_repo, eidos_dir=eidos_pkg)
    try:
        idx_pkg.sync(force=True)
        assert idx_pkg.is_dirty() == (False, [], [])
        conn_pkg = idx_pkg._get_connection()
        assert (
            "CNT-APP",
            "CNT-UTILS",
        ) in {
            (r["source_id"], r["target_id"])
            for r in conn_pkg.execute(
                "SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';"
            ).fetchall()
        }
        summary_ok = collect_unresolved_js_ts_imports(pkg_repo, conn=conn_pkg)
        assert summary_ok.unresolved_count == 0
        assert summary_ok.format_warning() is None

        # Brownfield disk-only target via #utils/unowned_disk is suppressed, while truly missing #utils/ghost warns about package.json "imports" (NOT tsconfig.json!)
        summary_missing = collect_unresolved_js_ts_imports(
            pkg_repo,
            imports=[
                ("src/app/main.ts", "#utils/unowned_disk", 1),
                ("src/app/main.ts", "#utils/ghost", 2),
                ("src/app/main.ts", "#ext/sub", 3),
                ("src/app/main.ts", "#ext-exact", 4),
            ],
            known_files=pkg_known,
        )
        assert summary_missing.unresolved_count == 1
        assert summary_missing.sample_specifiers == ("#utils/ghost",)
        warn_hash = summary_missing.format_warning()
        assert warn_hash is not None
        assert 'package.json "imports"' in warn_hash
        assert "tsconfig.json" not in warn_hash

        # Unrelated package.json version edit does NOT dirty polyglot_manifests_sha256
        pkg_data = json.loads(pkg_file.read_text(encoding="utf-8"))
        pkg_data["version"] = "1.0.1"
        write_text(pkg_file, json.dumps(pkg_data))
        assert idx_pkg.is_dirty()[0] is False

        # Editing package.json "imports" DOES dirty polyglot_manifests_sha256 and clears after sync
        pkg_data["imports"]["#extra/*"] = "./src/utils/*"
        write_text(pkg_file, json.dumps(pkg_data))
        assert idx_pkg.is_dirty()[0] is True
        idx_pkg.sync()
        assert idx_pkg.is_dirty() == (False, [], [])
    finally:
        idx_pkg.close()

    # 3. C22.3: Trailing slash ./foo/ probes ONLY directory barrels (foo/index.*), NEVER sibling file foo.ts
    slash_repo = tmp_path / "c22_slash"
    write_text(
        slash_repo / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}})
    )
    write_text(slash_repo / "src" / "app.ts", "export const a = 1;\n")
    write_text(slash_repo / "src" / "foo.ts", "export const fooFile = 1;\n")
    write_text(slash_repo / "src" / "foo" / "index.ts", "export const fooBarrel = 1;\n")
    write_text(slash_repo / "src" / "bar.ts", "export const barFile = 1;\n")
    write_text(slash_repo / "src" / "index.ts", "export const srcIndex = 1;\n")
    write_text(slash_repo / "src.ts", "export const rootSrcFile = 1;\n")

    slash_known = {
        "src/app.ts",
        "src/foo.ts",
        "src/foo/index.ts",
        "src/bar.ts",
        "src/index.ts",
        "src.ts",
        "src/sub/child.ts",
    }
    slash_mod_map = build_module_to_file_map(slash_known)
    slash_ctx = discover_ts_config_context(slash_repo, slash_known)
    slash_cfg = slash_ctx.for_file("src/app.ts")

    assert (
        resolve_import_target_file("src/app.ts", "./foo/", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/foo/index.ts"
    )
    assert resolve_import_target_file("src/app.ts", "./bar/", slash_known, slash_mod_map, ts_context=slash_ctx) is None
    assert (
        resolve_import_target_file("src/app.ts", "./", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/index.ts"
    )
    assert (
        resolve_import_target_file("src/sub/child.ts", "..", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/index.ts"
    )
    assert (
        resolve_import_target_file(
            "src/sub/child.ts",
            "..",
            {"src/sub/child.ts", "src.ts"},
            build_module_to_file_map({"src/sub/child.ts", "src.ts"}),
        )
        is None
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/foo/", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/foo/index.ts"
    )
    assert resolve_import_target_file("src/app.ts", "@/bar/", slash_known, slash_mod_map, ts_context=slash_ctx) is None
    assert (
        resolve_import_target_file(
            "src/app.ts", "src/bar/", slash_known, slash_mod_map, ts_context=TsConfigContext(None, {})
        )
        is None
    )
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./bar/", slash_repo.resolve(), slash_cfg) is False
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./foo/", slash_repo.resolve(), slash_cfg) is True

    # 4. C22.4: Vite/bundler ?query and #fragment suffixes stripped before resolution & unresolved classification
    assert _strip_js_ts_spec_query_hash("") == ""
    assert _strip_js_ts_spec_query_hash("./foo.ts?raw") == "./foo.ts"
    assert _strip_js_ts_spec_query_hash("./a.css?inline") == "./a.css"
    assert _strip_js_ts_spec_query_hash("./x#hash") == "./x"
    assert _strip_js_ts_spec_query_hash("./x?raw#hash") == "./x"
    assert _strip_js_ts_spec_query_hash("#utils/fmt#section") == "#utils/fmt"

    vite_known = {"src/app.ts", "src/foo.ts", "src/foo/index.ts", "src/x.ts", "src/a.css"}
    vite_mod_map = build_module_to_file_map(vite_known)
    assert (
        resolve_import_target_file("src/app.ts", "./foo.ts?raw", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/foo.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./a.css?inline", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/a.css"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./x#hash", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/x.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./foo/?raw", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/foo/index.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./bar/?raw", slash_known, slash_mod_map, ts_context=slash_ctx) is None
    )
    assert resolve_import_target_file("src/app.ts", "?virtual", vite_known, vite_mod_map, ts_context=slash_ctx) is None
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./foo.ts?raw", slash_repo.resolve(), slash_cfg) is True
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./foo.ts#hash", slash_repo.resolve(), slash_cfg) is True
    assert _resolves_js_ts_import_on_disk("src/app.ts", "?virtual", slash_repo.resolve(), slash_cfg) is False

    # Static assets with ?inline or #hash are NOT flagged as unresolved when not in known_files
    vite_diag = collect_unresolved_js_ts_imports(
        slash_repo,
        imports=[
            ("src/app.ts", "./foo.ts?raw", 1),
            ("src/app.ts", "./styles.css?inline", 2),
            ("src/app.ts", "./logo.svg#icon", 3),
            ("src/app.ts", "./missing_mod.ts#frag", 4),
        ],
        known_files={"src/app.ts", "src/foo.ts"},
    )
    assert vite_diag.unresolved_count == 1
    assert vite_diag.sample_specifiers == ("./missing_mod.ts#frag",)


def test_c22_php_relative_and_host_path_resolution(tmp_path: Path) -> None:
    """C22.5: PHP relative ./ and ../ specifiers resolve cleanly without src/src double-prefixing; escaping host paths rejected."""
    repo = tmp_path / "c22_php"
    write_text(repo / "src" / "a.php", "<?php\nrequire_once __DIR__ . '/helper.php';\n")
    write_text(repo / "src" / "helper.php", "<?php\nfunction help(): void {}\n")
    write_text(repo / "util.php", "<?php\nfunction util(): void {}\n")
    write_text(repo / "missing.php", "<?php\nfunction root_only(): void {}\n")
    outside = write_text(tmp_path / "outside.php", "<?php\nfunction secret(): void {}\n")

    known = {"src/a.php", "src/helper.php", "util.php", "missing.php"}
    ctx = discover_php_composer_context(repo, known)

    # Clean relative ./ and ../ specifiers (including backslashes) resolve against src/a.php's parent
    assert _resolve_php_import_files("src/a.php", "./helper.php", ctx) == ["src/helper.php"]
    assert _resolve_php_import_files("src/a.php", "../util.php", ctx) == ["util.php"]
    assert _resolve_php_import_files("src/a.php", ".\\helper.php", ctx) == ["src/helper.php"]
    assert _resolve_php_import_files("src/a.php", "..\\util.php", ctx) == ["util.php"]
    # Explicit ./missing.php must NOT falsely fall back to repo-root missing.php
    assert _resolve_php_import_files("src/a.php", "./missing.php", ctx) == []
    # Unprefixed repo-relative include falls back to repo root without double-prefixing src/src/
    assert _resolve_php_import_files("src/a.php", "src/helper.php", ctx) == ["src/helper.php"]
    # Repo-contained absolute path preserved when repo_root is provided
    assert resolve_import_target_files("src/a.php", str(repo / "src" / "helper.php"), known, {}, repo_root=repo) == [
        "src/helper.php"
    ]
    # Escaping absolute host paths and Windows drive paths rejected cleanly
    assert _resolve_php_import_files("src/a.php", str(outside), ctx) == []
    assert _resolve_php_import_files("src/a.php", "/etc/passwd", ctx) == []
    assert _resolve_php_import_files("src/a.php", "C:/Windows/secret.php", ctx) == []
    assert _resolve_php_import_files("src/a.php", "../../outside.php", ctx) == []

    # Without repo_root (eff_root=None): relative resolves, absolute & escaping .. rejected
    ctx_no_root = discover_php_composer_context(None, known)
    assert _resolve_php_import_files("src/a.php", "./helper.php", ctx_no_root) == ["src/helper.php"]
    assert _resolve_php_import_files("src/a.php", "../util.php", ctx_no_root) == ["util.php"]
    assert _resolve_php_import_files("src/a.php", "/src/helper.php", ctx_no_root) == []
    assert _resolve_php_import_files("src/a.php", "C:/src/helper.php", ctx_no_root) == []
    assert _resolve_php_import_files("src/a.php", "../../outside.php", ctx_no_root) == []
    assert _resolve_local_php_rel("   ", Path("src"), None, known, set()) is None


def test_c22_yaml_source_to_test_promotion_clears_stale_symbols(tmp_path: Path) -> None:
    """C22.6: Promoting a .yaml file from code/source to code/test clears stale is_test=0 code_symbols."""
    repo = tmp_path / "c22_yaml"
    init_repository(repo, title="C22 YAML Promotion")
    eidos_dir = repo / "eidos"
    _write_container(eidos_dir, "infra.md", "CNT-INFRA", "Infra", ["configs/cfg.yaml"])
    write_text(
        eidos_dir / "architecture" / "components" / "cmp-a.md",
        "---\ntype: tech/component\nid: CMP-A\ntitle: Config A\ncontainer: CNT-INFRA\n"
        "status: active\nsource_path: configs/cfg.yaml\n---\n# Config A\n",
    )
    cfg_yaml = write_text(
        repo / "configs" / "cfg.yaml",
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: mycfg\ndata:\n  mode: prod\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        syms_before = conn.execute(
            "SELECT symbol, kind, entity_id, is_test FROM code_symbols WHERE file_path = 'configs/cfg.yaml';"
        ).fetchall()
        assert any(r["symbol"] == "ConfigMap.mycfg" and r["is_test"] == 0 for r in syms_before)
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'configs/cfg.yaml';").fetchone()[0]
            == "code/source"
        )

        # Promote configs/cfg.yaml to code/test via explicit invariant test_binding AND edit cfg.yaml so Phase 4 processes it
        write_text(
            eidos_dir / "architecture" / "components" / "cmp-a.md",
            "---\ntype: tech/component\nid: CMP-A\ntitle: Config A\ncontainer: CNT-INFRA\n"
            "status: active\nsource_path: configs/cfg.yaml\ninvariants:\n"
            "  - id: INV-C22-YAML-CFG\n"  # eidos:fixture
            "    rule: ConfigMap fixture stays valid.\n"
            "    test_binding: configs/cfg.yaml\n"
            "---\n# Config A\n",
        )
        write_text(
            cfg_yaml,
            "# INV-C22-YAML-CFG\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: mycfg\ndata:\n  mode: test\n",  # eidos:fixture
        )
        idx.sync()

        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'configs/cfg.yaml';").fetchone()[0]
            == "code/test"
        )
        syms_after = conn.execute(
            "SELECT symbol, kind, entity_id, is_test FROM code_symbols WHERE file_path = 'configs/cfg.yaml';"
        ).fetchall()
        assert syms_after == []

        # Direct index_test_bindings call on .yaml also clears any stale code_symbols row
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test) "
            "VALUES ('configs/cfg.yaml', 'ConfigMap.mycfg', 'k8s_resource', '', 1, 5, '', 'CMP-A', 1, 0);"
        )
        conn.commit()
        index_test_bindings(conn, get_ast_indexer(), cfg_yaml, "configs/cfg.yaml")
        conn.commit()
        assert (
            conn.execute("SELECT COUNT(*) FROM code_symbols WHERE file_path = 'configs/cfg.yaml';").fetchone()[0] == 0
        )
    finally:
        idx.close()


def test_wave_c_edge_branches_worktree_shallow_and_pkg_imports_fallback(tmp_path: Path) -> None:
    """Cover linked worktree & oversized .git/shallow signatures, symlinked/subdir/excluded package.json imports, and reverse test imports."""
    from eidos.core.index.sync.polyglot_imports import PolyglotImportContext, build_reverse_test_import_map
    from eidos.core.index.sync.polyglot_manifests import _parse_package_json_imports

    # 1. Linked worktree, directory .git/shallow, and >64KB .git/shallow fallback in _read_git_shallow_signature
    wt_origin = tmp_path / "wt_origin"
    wt_origin.mkdir()
    _git(wt_origin, "init", "-b", "main")
    write_text(wt_origin / "a.py", "A = 1\n")
    _git(wt_origin, "add", ".")
    _git(wt_origin, "commit", "-m", "init", "--quiet")
    wt_dir = tmp_path / "wt_linked"
    _git(wt_origin, "worktree", "add", "-b", "wt-b", str(wt_dir), "HEAD")
    try:
        (wt_origin / ".git" / "shallow").write_bytes(b"a" * 70000)
        sig_big = _read_git_shallow_signature(wt_dir)
        assert sig_big.startswith("70000:")
        (wt_origin / ".git" / "shallow").unlink()
        (wt_origin / ".git" / "shallow").mkdir()
        assert _read_git_shallow_signature(wt_origin) == ""
        (wt_origin / ".git" / "shallow").rmdir()
    finally:
        _git(wt_origin, "worktree", "remove", "--force", str(wt_dir))

    # 2. Empty/invalid-only package.json imports, subdir & symlinked package.json, ws_exclude, and reverse test map
    assert _parse_package_json_imports({"imports": {"not-hash": "./a.ts", "#null": None}}, "") is None

    mono = tmp_path / "pkg_mono"
    init_repository(mono, title="Pkg Mono")
    eidos_mono = mono / "eidos"
    _write_container(eidos_mono, "app.md", "CNT-APP", "App", "sub/**")
    write_text(eidos_mono / "eidos.yaml", "version: 1\nworkspace:\n  exclude:\n    - ignored_pkg/**\n")
    write_text(mono / "ignored_pkg" / "package.json", json.dumps({"imports": {"#ign/*": "./src/*"}}))
    shared_pkg = write_text(
        mono / "configs" / "pkg.json", json.dumps({"imports": {"#sub/*": ["./src/*", "../sub/src/*"]}})
    )
    (mono / "sub").mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        (mono / "sub" / "package.json").symlink_to("../configs/pkg.json")
    else:
        write_text(mono / "sub" / "package.json", shared_pkg.read_text(encoding="utf-8"))
    write_text(mono / "sub" / "src" / "helper.ts", "export const h = 1;\n")
    write_text(mono / "sub" / "src" / "entry.ts", 'import { h } from "#sub/helper";\nexport const e = h;\n')
    write_text(
        mono / "sub" / "tests" / "entry.test.ts",
        'import { h } from "#sub/helper";\nexport function t() { return h; }\n',
    )

    discovered = _discover_package_json_imports(
        mono,
        {"sub/src/entry.ts", "ignored_pkg/src/x.ts"},
        ws_exclude=("ignored_pkg/**",),
    )
    assert "sub" in discovered and "ignored_pkg" not in discovered
    assert _resolve_nearest_pkg_imports_lazy(mono, "sub/src/entry.ts")

    # poly_ctx with package_imports_by_dir=None populates package_imports_by_dir cleanly in collect_unresolved_js_ts_imports
    bare_ts_ctx = discover_ts_config_context(mono, {"sub/src/entry.ts", "sub/src/helper.ts"})
    assert bare_ts_ctx.package_imports_by_dir is None
    poly_ctx = PolyglotImportContext(
        repo_root=mono.resolve(),
        known_files={"sub/src/entry.ts", "sub/src/helper.ts"},
        module_to_file=build_module_to_file_map({"sub/src/entry.ts", "sub/src/helper.ts"}),
        go_modules=[],
        go_files_by_dir={},
        rust_crates={},
        php_context=None,
        ns_to_files={},
        file_declared_ns={},
        ts_context=bare_ts_ctx,
    )
    s_poly = collect_unresolved_js_ts_imports(
        mono,
        poly_ctx=poly_ctx,
        imports=[("sub/src/entry.ts", "#sub/helper", 1)],
    )
    assert s_poly.unresolved_count == 0

    idx_mono = ArchitecturalIndex(db_path=eidos_mono / ".cache" / "index.db", repo_root=mono, eidos_dir=eidos_mono)
    try:
        idx_mono.sync(force=True)
        rev_map = build_reverse_test_import_map(idx_mono._get_connection(), repo_root=mono)
        assert "sub/tests/entry.test.ts" in rev_map.get("sub/src/helper.ts", set())
    finally:
        idx_mono.close()


# ---------------------------------------------------------------------------
# Unified polyglot imports/storage & VCS test discovery/ownership invariants
# ---------------------------------------------------------------------------


def _git_init_and_commit(repo: Path, message: str = "init") -> str:
    if not (repo / ".git").exists():
        init_git_repo(repo)
    return commit_all(repo, message)


def _write_minimal_acme_specs(eidos_dir: Path, *, cnt_source: str = "src", cmp_source: str = "src/ledger") -> str:
    for rel in (
        "personas",
        "domains/billing/capabilities",
        "architecture/containers",
        "architecture/components",
    ):
        (eidos_dir / rel).mkdir(parents=True, exist_ok=True)
    inv_ledger = "INV" + "-LEDGER-POSTING"
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-ACME\ntitle: Acme Platform\nstatus: active\n---\n# Acme\n",
        encoding="utf-8",
    )
    (eidos_dir / "personas" / "operator.md").write_text(
        "---\ntype: product/persona\nid: PER-OPERATOR\ntitle: Operator\nstatus: active\nrole_type: human\n---\n# Op\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "billing" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing\nstatus: active\n---\n# Billing\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "system-architecture.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-ACME\n"
        "title: Acme Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: [PER-OPERATOR]\n"
        "  external_systems: []\n"
        "---\n"
        "# Architecture\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "billing.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "tier: core\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        f"source_path: {cnt_source}\n"
        "---\n"
        "# Billing\n\n## Public Surface\n* `post_entry`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ledger.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-LEDGER\n"
        "title: Ledger Engine\n"
        "container: CNT-BILLING\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        f"source_path: {cmp_source}\n"
        "---\n"
        "# Ledger\n\n## Public Surface\n* `post_entry`\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "billing" / "capabilities" / "posting.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-POSTING\n"
        "title: Ledger Posting\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "version: '1.0.0'\n"
        "business:\n"
        "  personas: [PER-OPERATOR]\n"
        "  policies: []\n"
        "technical:\n"
        "  containers: [CNT-BILLING]\n"
        "  components: [CMP-LEDGER]\n"
        "  contracts: []\n"
        "  invariants:\n"
        f"    - id: {inv_ledger}\n"
        "      rule: 'Ledger postings balance debits and credits.'\n"
        "      test_binding: 'tests/LedgerTests.cs::LedgerTests::PostsBalancedEntry'\n"
        "---\n"
        "# Ledger Posting\n",
        encoding="utf-8",
    )
    return inv_ledger


def test_inv_index_unified_polyglot_imports_and_storage(tmp_path: Path, monkeypatch) -> None:
    """Enforce INV-INDEX-UNIFIED-POLYGLOT-IMPORTS-AND-STORAGE across CNT-EIDOS-INDEX modules."""
    monkeypatch.chdir(tmp_path)

    # 1. CNT-EIDOS-INDEX must have zero imports of CNT-EIDOS-VCS, CLI, Portal, or Plugin
    index_dir = Path(__file__).resolve().parent.parent / "src" / "eidos" / "core" / "index"
    forbidden = ("eidos.vcs", "eidos.cli", "eidos.portal", "eidos.plugin")
    for py_file in sorted(index_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden), (
                        f"{py_file.relative_to(index_dir)} imports {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden), f"{py_file.relative_to(index_dir)} imports {node.module}"

    # 2. Capped iterative brace-glob expansion & O(N) _has_glob_magic (no O(2^k) blowup)
    adversarial_pat = "src/" + "{a,b}" * 20 + "/mod.py"
    t0 = time.perf_counter()
    assert _has_glob_magic(adversarial_pat) is True
    assert ctx_has_glob_magic(adversarial_pat) is True
    capped = expand_brace_globs(adversarial_pat)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert len(capped) == 256
    assert elapsed_ms < 250.0
    assert ctx_expand_brace_globs("src/{unclosed/{alpha,beta}.py") == [
        "src/{unclosed/alpha.py",
        "src/{unclosed/beta.py",
    ]
    assert _has_glob_magic("src/{unclosed/{alpha,beta}.py") is True
    assert split_brace_aware_csv("src/{a,b}.py, src/c.py") == ["src/{a,b}.py", "src/c.py"]
    assert STANDARD_EXCLUDED_DIRS.issubset(_GLOB_EXCLUDED_DIRS)

    # 3. storage.py shared primitives, 0-byte nested system.md fix, and :memory: opportunistic cache guards
    assert SQLITE_IN_CHUNK == 400
    chunks = iter_sqlite_chunks(range(805))
    assert [len(c) for c in chunks] == [400, 400, 5]
    assert escape_sql_like(r"dir\sub_1%x") == r"dir\\sub\_1\%x"
    assert parse_json_dict(None) == {}
    assert parse_json_dict("not-json") == {}
    assert parse_json_dict("[1, 2]") == {}
    assert parse_json_dict({"k": 1}) == {"k": 1}
    assert json.loads(json_dumps({7: Path("a/b")}, sort_keys=True)) == {"7": "a/b"}
    assert json.loads(json_dumps({7: PureWindowsPath("a\\b")}, sort_keys=True)) == {"7": "a/b"}
    assert is_active_entity_status("active") is True
    assert is_active_entity_status(None) is True
    for inactive in ("deprecated", "retired", "archived", "superseded", "rejected"):
        assert is_active_entity_status(inactive) is False

    root_sys = tmp_path / "proj" / "eidos" / "system.md"
    nested_sys = tmp_path / "proj" / "eidos" / "design" / "systems" / "core" / "system.md"
    root_sys.parent.mkdir(parents=True)
    nested_sys.parent.mkdir(parents=True)
    root_sys.write_text("", encoding="utf-8")
    nested_sys.write_text("", encoding="utf-8")
    doc_root, _, _ = get_cached_spec_document(root_sys)
    doc_nested, _, _ = get_cached_spec_document(nested_sys)
    assert doc_root is not None and doc_root.doc_type == "product/system"
    assert doc_nested is not None and doc_nested.doc_type == "unknown"

    # query_spec_catalog_in_db preserves valid "{}" empty-frontmatter SYS-UNINITIALIZED while skipping invalid JSON
    uninit_idx = get_architectural_index(
        repo_root=tmp_path / "proj", eidos_dir=tmp_path / "proj" / "eidos", force_new=True
    )
    uninit_idx.sync(force=True)
    uninit_conn = uninit_idx._get_connection()
    with uninit_conn:
        uninit_conn.executemany(
            "INSERT OR REPLACE INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, 'tech/component', ?, 'active', '', ?, ?);",
            [
                ("CMP-CORRUPT-JSON", "Corrupt", "eidos/architecture/components/corrupt.md", "not-json"),
                ("CMP-LIST-JSON", "ListJson", "eidos/architecture/components/list.md", "[1, 2]"),
            ],
        )
    specs_by_id, _ = query_spec_catalog_in_db(uninit_conn, tmp_path / "proj" / "eidos", repo_root=tmp_path / "proj")
    assert "SYS-UNINITIALIZED" in specs_by_id
    assert specs_by_id["SYS-UNINITIALIZED"][1:] == ("product/system", {})
    assert "CMP-CORRUPT-JSON" not in specs_by_id
    assert "CMP-LIST-JSON" not in specs_by_id

    mem_db = Path(":memory:")
    assert load_spec_validation_cache(mem_db) == {}
    assert load_test_binding_cache(mem_db) == {}
    assert load_public_surface_cache(mem_db) == {}
    assert load_mermaid_validation_cache(mem_db, "1.0") == {}
    assert load_memory_freshness_cache(mem_db) == {}
    save_spec_validation_cache(mem_db, [("eidos/a.md", 1, "sha", "shash", "{}")])
    save_test_binding_cache(mem_db, [("tests/test_a.py", 1, "sha", "{}", "[]")], [])
    save_public_surface_cache(mem_db, [("src/a.py", 1, 10, "v1", "[]")])
    save_mermaid_validation_cache(mem_db, [("sha_m", "1.0", 1, "")])
    save_memory_freshness_cache(mem_db, [("MEM-1", "head", "msha", "fresh", "ok", "2026-01-01")])
    assert not (tmp_path / ":memory:").exists()

    real_db = tmp_path / "proj" / "eidos" / ".cache" / "index.db"
    conn_real = open_cache_connection(real_db)
    try:
        assert is_conn_read_only(conn_real) is False
        assert resolve_repo_root_from_conn(conn_real) == (tmp_path / "proj").resolve()
        conn_real.execute("PRAGMA query_only = ON;")
        assert is_conn_read_only(conn_real) is True
        conn_real.execute("PRAGMA query_only = OFF;")
    finally:
        conn_real.close()
    save_mermaid_validation_cache(real_db, [("sha_ok", "1.0", 0, "err1")])
    assert load_mermaid_validation_cache(real_db, "1.0") == {"sha_ok": (False, "err1")}
    save_public_surface_cache(real_db, [("src/mod.py", 123, 45, "v1", '["fn"]')])
    assert "src/mod.py" in load_public_surface_cache(real_db)

    with _semantic_sync_lock(tmp_path / "proj" / "eidos"):
        lock_file = tmp_path / "proj" / "eidos" / ".cache" / "semantic_sync.lock"
        assert lock_file.read_text(encoding="utf-8").strip() == str(os.getpid())
    assert lock_file.read_text(encoding="utf-8") == ""

    # 4. C# verbatim @"path\" comment blanking, C declarator unwrapping, & AsciiDoc comment stripping in http_linker
    cs_source = (
        "[ApiController]\n"
        "public class OrdersController : ControllerBase {\n"
        '    private const string WinDir = @"C:\\routes\\"; // trailing backslash inside verbatim string!\n'
        '    private const string EscQuote = @"say ""hi""";\n'
        '    // [HttpGet("/api/shadow-verbatim")]\n'
        '    [HttpGet("/api/live-orders")]\n'
        "    public void ListOrders() {}\n"
        '    [HttpPost(@"/api/verbatim-orders", Name = @"create""order")]\n'
        "    public void CreateOrder() {}\n"
        "}\n"
    )
    blanked_cs = blank_comments_outside_strings(cs_source, ".cs")
    assert _blank_comments_outside_strings(cs_source, hash_comments=False) == blanked_cs
    assert "/api/shadow-verbatim" not in blanked_cs
    assert "/api/live-orders" in blanked_cs
    endpoints = cast(Any, get_ast_indexer()).extract_http_endpoints(Path("OrdersController.cs"), cs_source)
    ep_names = [ep.name for ep in endpoints]
    assert "GET /api/live-orders" in ep_names
    assert "POST /api/verbatim-orders" in ep_names
    assert "GET /api/shadow-verbatim" not in ep_names
    ep_metas = extract_http_endpoints_with_metadata(get_ast_indexer(), Path("OrdersController.cs"), cs_source)
    assert [f"{m.method} {m.path}" for m in ep_metas] == ["GET /api/live-orders", "POST /api/verbatim-orders"]

    # C# 11 raw string literals ("""...""", $"""...""", $$"""...""", """"..."""") across ast_http & ast_preprocess
    cs_base_src = (
        "public static class RouteConsts {\n"
        '    public const string VerbatimWinDir = @"C:\\base\\"; // trailing backslash before base controller!\n'
        '    public const string RawWinDir = """C:\\base_routes\\""";\n'
        '    public const string BaseFour = """"inner """ // not a comment """";\n'
        "}\n"
        '[Authorize(Roles = "Admin")]\n'
        '[Route("""api/v2/[controller]""")]\n'
        "public abstract class BaseApiController : ControllerBase {\n"
        "}\n"
    )
    cs_raw_ctrl = (
        "public class InvoicesController : BaseApiController {\n"
        '    private const string WinDir = """C:\\routes\\""";\n'
        '    private const string QuoteMsg = """Say "hello" [FakeAttr] world""";\n'
        '    private const string JsonTmpl = $$"""{"id": "{{id}}\\"}""";\n'
        '    private const string FourQuote = """"Triple """ [HttpGet("/api/fake-4quote")] // keep // """";\n'
        "    /* public void CommentedDeadMethod() { var z = 1; } */\n"
        '    [Authorize(Policy = """InvoicesRead""")]\n'
        '    [HttpGet("""export""")]\n'
        "    public void ExportInvoices() {}\n"
        "}\n"
        'app.MapPost($"""/api/{ver}/raw-invoices""", handler);\n'
    )
    blanked_raw_cs = blank_comments_outside_strings(cs_raw_ctrl, ".cs")
    assert "// keep //" in blanked_raw_cs
    assert "CommentedDeadMethod" not in blanked_raw_cs
    stripped_code_cs = _strip_commented_out_code_blocks(
        'class T {\n    string s = """" x """ /* public void KeepIn4Quote() { } */ """";\n'
        "    /* public void DeadBlock() { } */\n}\n",
        "T.cs",
    )
    assert "KeepIn4Quote" in stripped_code_cs
    assert "DeadBlock" not in stripped_code_cs

    base_map = collect_aspnet_core_controller_bases([(Path("BaseApiController.cs"), cs_base_src)])
    assert base_map["BaseApiController"]["route_template"] == "api/v2/[controller]"
    assert base_map["BaseApiController"]["auth_roles"] == ("Admin",)
    raw_metas = extract_http_endpoints_with_metadata(
        get_ast_indexer(), Path("InvoicesController.cs"), cs_raw_ctrl, base_controllers=base_map
    )
    assert [(m.method, m.path, m.auth_mode, m.auth_policies, m.auth_roles) for m in raw_metas] == [
        ("GET", "/api/v2/invoices/export", "authorize", ("InvoicesRead",), ("Admin",)),
        ("POST", "/api/{*}/raw-invoices", "unannotated", (), ()),
    ]
    assert _unquote_str_token('"""\n    /api/multiline\n    """') == ("/api/multiline", False)
    assert _unquote_str_token('"""unclosed') == (None, False)
    assert _unquote_str_token('"""/a""" + """/b"""') == (None, False)
    assert _unquote_str_token("") == (None, False)
    assert "// keep" in blank_comments_outside_strings('@"unclosed // keep', ".cs")
    assert "// keep" in blank_comments_outside_strings('"""unclosed // keep', ".cs")

    c_syms = get_ast_indexer().extract_symbols(
        Path("driver.c"),
        "int *(*resolve_handler(int slot))(void) {\n    if (slot > 0) { return 0; }\n    return 0;\n}\n",
    )
    assert [s.name for s in c_syms] == ["resolve_handler"]

    assert matches_bound_test_symbol("Suite::handles v1.2 cases", "handles v1.2 cases", "web/app.test.ts") is True
    assert matches_bound_test_symbol("OrdersTest::testCreate", "OrdersTest.testCreate", "OrdersTest.java") is True
    assert matches_bound_test_symbol("OrdersTest::testCreate", "testCreate", "OrdersTest.php") is False
    assert matches_bound_test_symbol("OrdersTest::testCreate", "OrdersTest::testCreate", "OrdersTest.php") is True

    ctr_adoc = tmp_path / "proj" / "eidos" / "architecture" / "contracts" / "orders.md"
    ctr_adoc.parent.mkdir(parents=True, exist_ok=True)
    ctr_adoc.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-ORDERS-HTTP\n"
        "title: Orders HTTP\n"
        "status: active\n"
        "---\n"
        "# Orders HTTP\n\n"
        "<!-- | DELETE | /api/commented-row | -->\n"
        "<!-- `POST /api/commented-inline` -->\n"
        "<!--\n"
        "| PUT | /api/block-commented |\n"
        "`PATCH /api/block-inline`\n"
        "-->\n"
        "| GET | /api/live-orders |\n"
        "`POST /api/live-orders`\n",
        encoding="utf-8",
    )
    bad_openapi = tmp_path / "proj" / "openapi.yaml"
    bad_openapi.write_text("paths: [\nunclosed", encoding="utf-8")
    conn_ctr = open_cache_connection(real_db)
    try:
        with conn_ctr:
            conn_ctr.executemany(
                "INSERT OR REPLACE INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, 'tech/contract', ?, 'active', '', ?, ?);",
                [
                    (
                        "CTR-ORDERS-HTTP",
                        "Orders HTTP",
                        "eidos/architecture/contracts/orders.md",
                        json_dumps({"protocol": "rest_http", "container": "CNT-BILLING"}),
                    ),
                    (
                        "CTR-BAD-YAML",
                        "Bad YAML",
                        "eidos/architecture/contracts/bad.md",
                        json_dumps(
                            {"protocol": "openapi", "specification_file": "openapi.yaml", "container": "CNT-BILLING"}
                        ),
                    ),
                ],
            )
        routes = _extract_contract_http_routes(conn_ctr, tmp_path / "proj")
    finally:
        conn_ctr.close()
    assert ("GET", "/api/live-orders") in routes
    assert ("POST", "/api/live-orders") in routes
    assert ("DELETE", "/api/commented-row") not in routes
    assert ("POST", "/api/commented-inline") not in routes
    assert ("PUT", "/api/block-commented") not in routes
    assert ("PATCH", "/api/block-inline") not in routes

    # 5. Unified build_reverse_test_import_map across hotspots, context, and affected_tests + backslash LIKE + rename cascade
    repo = tmp_path / "poly_repo"
    repo.mkdir()
    eidos_dir = repo / "eidos"
    inv_cs = _write_minimal_acme_specs(eidos_dir, cnt_source="src", cmp_source="src/ledger")
    inv_go = "INV" + "-LEDGER-BATCH"
    cap_path = eidos_dir / "domains" / "billing" / "capabilities" / "posting.md"
    cap_path.write_text(
        cap_path.read_text(encoding="utf-8").replace(
            "---\n# Ledger Posting\n",
            f"    - id: {inv_go}\n"
            "      rule: 'Go batch settlement stays atomic.'\n"
            "      test_binding: 'src/ledger/batch_test.go::TestBatchSettlement'\n"
            "---\n# Ledger Posting\n",
        ),
        encoding="utf-8",
    )

    (repo / "src" / "ledger").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "ledger" / "Posting.cs").write_text(
        "namespace Acme.Billing;\npublic class Posting { public static int Post() => 1; }\n",
        encoding="utf-8",
    )
    (repo / "tests" / "LedgerTests.cs").write_text(
        "using Acme.Billing.Sub.V2;\n"
        "public class LedgerTests {\n"
        "    [Fact]\n"
        f"    public void PostsBalancedEntry() {{ /* {inv_cs} */ }}\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "ledger" / "batch.go").write_text(
        "package ledger\nfunc RunBatch() int { return 1 }\n",
        encoding="utf-8",
    )
    (repo / "src" / "ledger" / "batch_test.go").write_text(
        f'package ledger\nimport "testing"\nfunc TestBatchSettlement(t *testing.T) {{ /* {inv_go} */ }}\n',
        encoding="utf-8",
    )
    head_sha = _git_init_and_commit(repo, "feat(ledger): initial polyglot ledger")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)
    conn = idx._get_connection()

    # Zero-PHP repo short-circuits _check_php_composer_dirty cleanly
    assert _check_php_composer_dirty(conn, repo, ()) == (False, "")
    assert load_component_to_container_map(conn, active_only=True).get("CMP-LEDGER") == "CNT-BILLING"

    poly_ctx = build_polyglot_import_context(conn, repo_root=repo)
    assert "Acme.Billing" in poly_ctx.ns_to_files
    rev_map = build_reverse_test_import_map(conn, repo_root=repo, include_same_pkg_go_tests=True)
    assert "tests/LedgerTests.cs" in rev_map.get("src/ledger/Posting.cs", set())
    assert "src/ledger/batch_test.go" in rev_map.get("src/ledger/batch.go", set())

    hotspots = compute_architectural_hotspots(conn, repo, eidos_dir)
    ledger_hs = next(h for h in hotspots if h["entity_id"] == "CMP-LEDGER")
    assert ledger_hs["invariant_count"] >= 2

    ctx_slice = build_tiered_context_slice(idx, files=["src/ledger/Posting.cs"], tier="guardrails", use_semantic=False)
    surfaced_invs = [inv["id"] for inv in ctx_slice.invariants]
    assert inv_cs in surfaced_invs

    aff = compute_affected_tests(
        conn, repo, eidos_dir, ["src/ledger/Posting.cs", "src/ledger/batch.go"], include_cochange=False
    )
    aff_targets = {item["target"]: item for item in aff}
    assert aff_targets["tests/LedgerTests.cs"]["tier"] == TIER_AST_TEST_CONSUMER
    assert aff_targets["src/ledger/batch_test.go"]["tier"] == TIER_AST_TEST_CONSUMER
    assert aff_targets["tests/LedgerTests.cs::LedgerTests::PostsBalancedEntry"]["tier"] == TIER_DIRECT_INVARIANT

    # Backslash-escaped LIKE prefix in index_test_bindings preserves sibling edges
    conn.execute(
        "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) VALUES (?, ?, 'asserts', 'ast_symbol', '');",
        ("tests/subXfile.py::test_keep", inv_cs),
    )
    bs_test = repo / "tests" / "test_bs.py"
    bs_test.write_text("def test_bs():\n    assert True\n", encoding="utf-8")
    index_test_bindings(conn, get_ast_indexer(), bs_test, r"tests\sub_file.py")
    kept = conn.execute(
        "SELECT 1 FROM edges WHERE source_id = 'tests/subXfile.py::test_keep' AND rel_type = 'asserts';"
    ).fetchone()
    assert kept is not None

    # FTS & symbol search escape SQL LIKE metacharacters cleanly
    assert isinstance(find_symbol_in_db(conn, r"100%_post\entry"), list)
    assert isinstance(execute_fts_query(conn, "CMP-LEDGER_100%", use_semantic=False), list)

    # Spec rename collision evicts stale child invariants via _evict_spec_entity_cascade
    inv_orphan_rename = "INV" + "-COLLIDE-OLD"
    dup_spec = eidos_dir / "architecture" / "components" / "dup_ledger.md"
    dup_spec.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-TEMP-DUP\n"
        "title: Temp Dup\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/dup\n"
        "invariants:\n"
        f"  - id: {inv_orphan_rename}\n"
        "    rule: 'Old invariant before rename.'\n"
        "    test_binding: 'tests/test_bs.py::test_bs'\n"
        "---\n# Temp\n",
        encoding="utf-8",
    )
    idx.sync()
    assert conn.execute("SELECT 1 FROM entities WHERE id = ?;", (inv_orphan_rename,)).fetchone() is not None
    dup_spec.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-RENAMED-CLEAN\n"
        "title: Renamed Clean\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/dup\n"
        "---\n# Renamed\n",
        encoding="utf-8",
    )
    idx.sync()
    assert conn.execute("SELECT 1 FROM entities WHERE id = ?;", (inv_orphan_rename,)).fetchone() is None

    # Preserved cochange & context_memories helpers
    assert _resolve_git_dirs(repo) is not None
    assert read_git_head_sha(repo) == head_sha
    assert _resolve_git_head_sha(repo) == head_sha
    assert _resolve_git_head_sha(repo, head_ref="--bad-flag") == ""
    assert (
        evaluate_memory_freshness(
            repo,
            {"targets": {"paths": ["src/ledger/Posting.cs"]}, "verified_commit": "--unsafe-flag"},
            {"CMP-LEDGER"},
        )[0]
        == "unverifiable"
    )
    mem_secs = extract_memory_sections(
        "---\ntype: agent/memory\nid: MEM-1\n---\n# Note\n\n```\n== Guidance\nignored fence\n```\n\n## Guidance\nReal rule.\n\n## Why\nRoot cause.\n"
    )
    assert mem_secs == {"guidance": "Real rule.", "why": "Root cause."}
    scanned_h2, has_h2 = _scan_memory_h2_sections("## Guidance\nBody\n")
    assert has_h2 is True and any(h == "Guidance" for h, _ in scanned_h2)
    parsed_commits = _parse_git_log_name_only(
        f"COMMIT {head_sha} 1700000000\nservices/billing/src/ledger/Posting.cs\nother/svc/main.py\n",
        subproject_prefix="services/billing",
    )
    assert parsed_commits == [(head_sha, 1700000000, ["src/ledger/Posting.cs"])]


def test_inv_vcs_unified_test_discovery_and_ownership(tmp_path: Path, monkeypatch) -> None:
    """Enforce INV-VCS-UNIFIED-TEST-DISCOVERY-AND-OWNERSHIP across CNT-EIDOS-VCS and affected-test boundaries."""
    monkeypatch.chdir(tmp_path)

    # 1. Non-Git & Git polyglot test discovery prunes .NET bin/ outputs and honors custom container package_paths
    repo = tmp_path / "acme_vcs"
    repo.mkdir()
    eidos_dir = repo / "eidos"
    inv_id = _write_minimal_acme_specs(eidos_dir, cnt_source="app", cmp_source="app/ledger")

    # Custom non-src/ container package directory 'app/' containing production file 'app/test_helpers.py'
    (repo / "app" / "ledger").mkdir(parents=True)
    (repo / "app" / "test_helpers.py").write_text("def helper_token() -> int:\n    return 42\n", encoding="utf-8")
    (repo / "app" / "ledger" / "core.py").write_text(
        "def post_entry(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )

    # Real C# test vs .NET bin/Debug/net8.0 build artifact directory containing a stray *Tests.cs file
    real_cs_test = repo / "tests" / "Billing.Tests" / "LedgerTests.cs"
    real_cs_test.parent.mkdir(parents=True)
    real_cs_test.write_text(
        f"public class LedgerTests {{\n    [Fact]\n    public void PostsBalancedEntry() {{ /* {inv_id} */ }}\n}}\n",
        encoding="utf-8",
    )
    dotnet_bin_dir = repo / "tests" / "Billing.Tests" / "bin" / "Debug" / "net8.0"
    dotnet_bin_dir.mkdir(parents=True)
    (dotnet_bin_dir / "Billing.Tests.dll").write_bytes(b"MZ")
    (dotnet_bin_dir / "Billing.Tests.deps.json").write_text("{}", encoding="utf-8")
    (dotnet_bin_dir / "GeneratedTests.cs").write_text(
        "public class GeneratedTests { [Fact] public void Ghost() {} }\n",
        encoding="utf-8",
    )

    # Update capability test_binding to point to tests/Billing.Tests/LedgerTests.cs
    cap_file = eidos_dir / "domains" / "billing" / "capabilities" / "posting.md"
    cap_file.write_text(
        cap_file.read_text(encoding="utf-8").replace(
            "tests/LedgerTests.cs::LedgerTests::PostsBalancedEntry",
            "tests/Billing.Tests/LedgerTests.cs::LedgerTests::PostsBalancedEntry",
        ),
        encoding="utf-8",
    )

    assert _discover_container_package_paths(eidos_dir) == ["app"]

    # Non-Git tree discovery in both collect_polyglot_test_files and _load_or_update_test_binding_cache
    collected_non_git = collect_polyglot_test_files(repo, eidos_dir=eidos_dir)
    assert "tests/Billing.Tests/LedgerTests.cs" in collected_non_git
    assert not any("GeneratedTests.cs" in k for k in collected_non_git)
    assert "app/test_helpers.py" not in collected_non_git

    cached_non_git = _load_or_update_test_binding_cache(repo, eidos_dir=eidos_dir)
    assert "tests/Billing.Tests/LedgerTests.cs" in cached_non_git
    assert not any("GeneratedTests.cs" in k for k in cached_non_git)
    assert "app/test_helpers.py" not in cached_non_git

    # Path traversal outside repo_root is rejected by _verify_single_invariant via is_test_binding_path_allowed
    outside_test = tmp_path / "outside_escape_test.py"
    outside_test.write_text(f"def test_escape():\n    # {inv_id}\n    assert True\n", encoding="utf-8")
    assert _verify_single_invariant(inv_id, "../outside_escape_test.py::test_escape", repo, {}, {}) == []

    traces = extract_invariants_and_verify(eidos_dir, repo, cached_tests=cached_non_git)
    assert len(traces) == 1 and traces[0].has_test_coverage is True
    cls_res = classify_changed_files(
        ["app/test_helpers.py", "tests/Billing.Tests/LedgerTests.cs"], repo_root=repo, eidos_dir=eidos_dir
    )
    assert "app/test_helpers.py" in cls_res.code_files
    assert "tests/Billing.Tests/LedgerTests.cs" in cls_res.test_files

    # 2. Child CMP-* prioritized ahead of broad parent CNT-* glob for unindexed files in map_code_to_components
    (eidos_dir / "architecture" / "containers" / "billing.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "tier: core\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path:\n"
        "  - app\n"
        "  - app/ledger/**/*.py\n"
        "---\n"
        "# Billing\n\n## Public Surface\n* `post_entry`\n",
        encoding="utf-8",
    )
    _git_init_and_commit(repo, "feat(billing): setup custom app package")
    assert _is_shallow_repository(repo) is False
    assert _scope_git_paths_to_subproject(["sub/ leading.py\n"], repo / "sub", repo, ()) == [" leading.py"]

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)
    conn = idx._get_connection()

    # Unindexed file under app/ledger/ must map to child CMP-LEDGER even though CNT-BILLING has 'app/ledger/**/*.py'
    mapped = map_code_to_components(eidos_dir, ["app/ledger/unindexed_new.py"], repo_root=repo)
    assert mapped and mapped[0][1] == "CMP-LEDGER"
    direct_owners = resolve_unindexed_file_owners("app/ledger/unindexed_new.py", idx.get_components())
    assert direct_owners == ["CMP-LEDGER"]

    # 3. affected_tests passes package_paths=resolver.package_dirs() so unindexed 'app/test_new_helper.py' is NOT treated as a test!
    assert _normalize_rel_path("./app/test_new_helper.py/") == "app/test_new_helper.py"
    assert _normalize_test_binding("./tests/test_x.py::Cls::test_m") == (
        "tests/test_x.py::Cls::test_m",
        "tests/test_x.py",
        "Cls::test_m",
    )
    assert _normalize_bound_test_file("./tests/test_x.py::test_m") == "tests/test_x.py"
    resolver = _CodeOwnershipResolver(conn)
    assert "app" in resolver.package_dirs()

    unindexed_prod = repo / "app" / "test_new_helper.py"
    unindexed_prod.write_text("def new_helper() -> int:\n    return 7\n", encoding="utf-8")
    aff_custom = compute_affected_tests(conn, repo, eidos_dir, ["app/test_new_helper.py"], include_cochange=False)
    # Must NOT emit 'app/test_new_helper.py' as a runnable test file; instead resolves owner CNT-BILLING -> CAP-POSTING invariant!
    aff_files = {item["file"] for item in aff_custom}
    assert "app/test_new_helper.py" not in aff_files
    assert "tests/Billing.Tests/LedgerTests.cs" in aff_files

    # 4. consumers._load_file_tokens batches >400 files via iter_sqlite_chunks + collect_ast_non_comment_idents
    bulk_files = [f"app/mod_{i:03d}.py" for i in range(450)]
    with conn:
        conn.executemany(
            "INSERT INTO file_tokens_fts (rel_path, doc_type, tokens) VALUES (?, 'code/custom', ?);",
            [(fp, f"tok_{i:03d} post_entry") for i, fp in enumerate(bulk_files)],
        )
    loaded_tokens = _load_file_tokens(conn, bulk_files)
    assert len(loaded_tokens) == 450
    assert "tok_449" in loaded_tokens["app/mod_449.py"]

    # Verify collect_ast_non_comment_idents ignores comments and strings while capturing real code identifiers
    idents = collect_ast_non_comment_idents(
        "# post_entry in comment\nmsg = 'post_entry in string'\nresult = real_call_target(1)\n",
        ".py",
    )
    assert "real_call_target" in idents
    assert "post_entry" not in idents

    # End-to-end untouched consumer check with comment-only vs real caller
    (repo / "app" / "caller_real.py").write_text(
        "from app.ledger.core import post_entry\n\ndef run() -> int:\n    return post_entry(5)\n",
        encoding="utf-8",
    )
    (repo / "app" / "caller_comment.py").write_text(
        "import app.ledger.core\n# post_entry mentioned only in comment\nx = 1\n",
        encoding="utf-8",
    )
    idx.sync(force=True)
    old_core = "def post_entry(amount: int) -> int:\n    return amount\n"
    new_core = "def post_entry(amount: int, currency: str = 'USD') -> int:\n    return amount\n"
    versions: dict[str, tuple[str | None, str | None]] = {"app/ledger/core.py": (old_core, new_core)}
    smap = _SymbolMapCache(versions)
    consumers = find_untouched_consumers(
        idx=idx,
        code_files=["app/ledger/core.py"],
        versions=versions,
        smap=smap,
        symbol_diffs={"app/ledger/core.py": smap.diff("app/ledger/core.py")},
        all_changed_files=["app/ledger/core.py"],
    )
    consumer_files = {c["file"] for c in consumers}
    assert "app/caller_real.py" in consumer_files
    assert "app/caller_comment.py" not in consumer_files

    # Exact-first test symbol matching: exact key without invariant is not masked by Suite::key, while suffix fallback still works
    inv_exact = "INV" + "-EXACT-FIRST"
    (repo / "tests" / "exact_precedence.test.ts").write_text("export {};\n", encoding="utf-8")
    cached_exact = {
        "tests/exact_precedence.test.ts": _CachedTestFile(
            file_path="tests/exact_precedence.test.ts",
            mtime_ns=1,
            sha256="abc",
            functions={"exact_case": [], "OtherSuite::exact_case": [inv_exact]},
            file_tokens={inv_exact},
        )
    }
    assert (
        _verify_single_invariant(inv_exact, "tests/exact_precedence.test.ts::exact_case", repo, cached_exact, {}) == []
    )
    assert _verify_single_invariant(
        inv_exact, "tests/exact_precedence.test.ts::OtherSuite.exact_case", repo, cached_exact, {}
    ) == ["tests/exact_precedence.test.ts::OtherSuite.exact_case"]


def test_wave2_dr08_to_dr12_and_sync_coverage_lift(tmp_path: Path, monkeypatch) -> None:
    """Verify DR-08..DR-12 differential review fixes and sync.py coverage scenarios.

    Bound invariants: INV-INDEX-UNIFIED-POLYGLOT-IMPORTS-AND-STORAGE, INV-VCS-UNIFIED-TEST-DISCOVERY-AND-OWNERSHIP.
    """
    monkeypatch.chdir(tmp_path)
    indexer: Any = get_ast_indexer()

    # --- DR-08: Language-scoped C# raw strings & Python/Kotlin triple quotes ---
    assert "drop_no_ext" not in blank_comments_outside_strings('x = """""" // drop_no_ext\ny = 1\n', "")
    assert "drop_py" not in blank_comments_outside_strings('x = """""" # drop_py\ny = 1\n', ".py")
    assert "drop_kt" not in blank_comments_outside_strings('val x = """""" // drop_kt\nval y = 1\n', ".kt")
    cs_empty6 = 'var a = """"""; // drop_cs6\nvar b = """""";\n'
    assert "drop_cs6" not in blank_comments_outside_strings(cs_empty6, ".cs")
    assert 'var b = """""";' in blank_comments_outside_strings(cs_empty6, ".cs")

    py_http_src = (
        'VER = "/api/v2"\n'
        '@router.get("/api/orders", description="""""")\n'
        "def list_orders():\n"
        "    pass\n"
        '@router.get("/api/escaped", summary="""Say \\""" , ) # hi""")\n'
        "def get_escaped():\n"
        "    pass\n"
        "@router.post('''/api/single-triple''', description='''''')\n"
        "def create_single_triple():\n"
        "    pass\n"
        '@router.get(f"""{VER}/items/{item_id}""")\n'
        "def get_f_triple():\n"
        "    pass\n"
    )
    py_eps = [ep.name for ep in indexer.extract_http_endpoints(Path("routes.py"), py_http_src)]
    assert py_eps == [
        "GET /api/orders",
        "GET /api/escaped",
        "POST /api/single-triple",
        "GET /api/v2/items/{*}",
    ]

    kt_http_src = (
        "class OrdersController {\n"
        '    @GetMapping(value = "/api/orders", params = [""""""])\n'
        "    fun listOrders() {}\n"
        '    @GetMapping(params = ["""Say "" , ) // hi"""], path = "/api/escaped")\n'
        "    fun getEscaped() {}\n"
        "}\n"
    )
    kt_eps = [ep.name for ep in indexer.extract_http_endpoints(Path("OrdersController.kt"), kt_http_src)]
    assert kt_eps == ["GET /api/orders", "GET /api/escaped"]

    java_tb_src = (
        "public class OrdersController {\n"
        '    @GetMapping(params = {"""\nSay \\""" , ) // hi"""}, path = "/api/java-escaped")\n'
        "    public void getEscaped() {}\n"
        "}\n"
    )
    java_tb_eps = [ep.name for ep in indexer.extract_http_endpoints(Path("OrdersController.java"), java_tb_src)]
    assert java_tb_eps == ["GET /api/java-escaped"]

    assert _unquote_str_token('f"""/api/{VER}/orders"""') == ("/api/{VER}/orders", True)
    assert _unquote_str_token('F"""/api/{VER}/orders"""') == ("/api/{VER}/orders", True)
    assert _unquote_str_token("f'''/api/{VER}/orders'''") == ("/api/{VER}/orders", True)
    assert _unquote_str_token("F'''/api/{VER}/orders'''") == ("/api/{VER}/orders", True)
    assert _unquote_str_token("'''/api/orders'''") == ("/api/orders", False)
    assert _unquote_str_token('""""""') == ("", False)
    assert _expand_template_text("/api/{{VER}}/orders/{{id}}", {"VER": "v2"}) == "/api/v2/orders/{*}"
    assert _eval_url_expr('$$"""/api/{{VER}}/orders/{{id}}"""', {"VER": "v2"}, {}) == "/api/v2/orders/{*}"

    # --- DR-10 (part 1): C# verbatim string inside _find_matching_delimiter / decorator stripping ---
    assert (
        _strip_leading_decorators_from_signature('[Route(@"api\\orders\\")] private void Helper()')
        == "private void Helper()"
    )
    cs_priv_syms = indexer.extract_symbols(
        Path("Controller.cs"),
        'public class OrdersController {\n    [Route(@"api\\orders\\")]\n    private void Helper() {}\n}\n',
    )
    helper_sym = next(s for s in cs_priv_syms if s.name == "Helper")
    assert helper_sym.is_public is False

    # --- DR-11: _release_os_file_lock always unlocks fd even if clear_payload ftruncate/write fails ---
    lock_target = tmp_path / "dr11_advisory.lock"
    fd1 = os.open(str(lock_target), os.O_CREAT | os.O_RDWR, 0o666)
    fd2 = os.open(str(lock_target), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        assert _acquire_os_file_lock(fd1, blocking=False) is True
        if os.name != "nt":
            assert _acquire_os_file_lock(fd2, blocking=False) is False

        def _boom_ftruncate(_fd: int, _length: int) -> None:
            raise OSError("simulated ftruncate failure")

        monkeypatch.setattr(os, "ftruncate", _boom_ftruncate)
        _release_os_file_lock(fd1, clear_payload=True)
        assert _acquire_os_file_lock(fd2, blocking=False) is True
        _release_os_file_lock(fd2, clear_payload=False)
    finally:
        os.close(fd1)
        os.close(fd2)
        monkeypatch.undo()

    # Re-chdir after monkeypatch.undo()
    monkeypatch.chdir(tmp_path)

    # --- DR-09: repo_config-aware PHP Composer exclusion across code_graph, hotspots, and consumers ---
    php_repo = tmp_path / "php_cfg_repo"
    php_repo.mkdir()
    php_eidos = php_repo / "eidos"
    inv_php = _write_minimal_acme_specs(php_eidos, cnt_source="src", cmp_source="src/billing")
    (php_eidos / "domains" / "billing" / "capabilities" / "posting.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-POSTING\n"
        "title: Ledger Posting\n"
        "domain: DOM-BILLING\n"
        "status: active\n"
        "version: '1.0.0'\n"
        "business:\n"
        "  personas: [PER-OPERATOR]\n"
        "  policies: []\n"
        "technical:\n"
        "  containers: [CNT-BILLING]\n"
        "  components: []\n"
        "  contracts: []\n"
        "  invariants:\n"
        f"    - id: {inv_php}\n"
        "      rule: 'PHP posting balances.'\n"
        "      test_binding: 'tests/PostingTest.php::PostingTest::testPost'\n"
        "---\n# Ledger Posting\n",
        encoding="utf-8",
    )
    (php_eidos / "eidos.yaml").write_text(
        'workspace:\n  exclude:\n    - "excluded_pkg/**"\n',
        encoding="utf-8",
    )
    (php_repo / "composer.json").write_text(
        json.dumps({"autoload": {"psr-4": {"Acme\\Billing\\": "src/billing/"}}}),
        encoding="utf-8",
    )
    (php_repo / "excluded_pkg" / "src").mkdir(parents=True)
    (php_repo / "excluded_pkg" / "composer.json").write_text(
        json.dumps({"autoload": {"psr-4": {"Acme\\Billing\\": "excluded_pkg/src/"}}}),
        encoding="utf-8",
    )
    (php_repo / "excluded_pkg" / "src" / "Posting.php").write_text(
        "<?php\nnamespace Acme\\Billing;\nclass Posting { public static function post_entry(): int { return 0; } }\n",
        encoding="utf-8",
    )
    (php_repo / "src" / "billing").mkdir(parents=True)
    (php_repo / "src" / "app").mkdir(parents=True)
    (php_repo / "tests").mkdir(parents=True)
    old_php = (
        "<?php\nnamespace Acme\\Billing;\nclass Posting { public static function post_entry(): int { return 1; } }\n"
    )
    (php_repo / "src" / "billing" / "Posting.php").write_text(old_php, encoding="utf-8")
    (php_repo / "src" / "app" / "Caller.php").write_text(
        "<?php\nnamespace Acme\\App;\nuse Acme\\Billing\\Posting;\nclass Caller { public function run(): int { return Posting::post_entry(); } }\n",
        encoding="utf-8",
    )
    (php_repo / "tests" / "PostingTest.php").write_text(
        "<?php\nuse PHPUnit\\Framework\\TestCase;\nuse Acme\\Billing\\Posting;\n"
        f"final class PostingTest extends TestCase {{ public function testPost(): void {{ /* {inv_php} */ Posting::post_entry(); }} }}\n",
        encoding="utf-8",
    )
    _git_init_and_commit(php_repo, "feat(php): init php composer repo")

    php_idx = get_architectural_index(repo_root=php_repo, eidos_dir=php_eidos, force_new=True)
    php_idx.sync(force=True)
    php_conn = php_idx._get_connection()

    php_ctx = build_php_composer_context_from_db(
        php_conn,
        php_repo,
        ["src/billing/Posting.php", "excluded_pkg/src/Posting.php"],
    )
    assert php_ctx is not None
    assert "excluded_pkg/src/Posting.php" not in php_ctx["allowed"]
    assert all("excluded_pkg" not in str(m[3]) for m in php_ctx["mappings"])

    mem_conn = sqlite3.connect(":memory:")
    try:
        mem_conn.execute(
            "CREATE TABLE code_symbols (symbol TEXT, file_path TEXT, parent_symbol TEXT, kind TEXT, is_test INTEGER);"
        )
        mem_php_ctx = build_php_composer_context_from_db(
            mem_conn,
            php_repo,
            ["src/billing/Posting.php", "excluded_pkg/src/Posting.php"],
        )
        assert mem_php_ctx is not None and "excluded_pkg/src/Posting.php" not in mem_php_ctx["allowed"]
    finally:
        mem_conn.close()

    php_hs = compute_architectural_hotspots(php_conn, php_repo, php_eidos)
    php_ledger_hs = next(h for h in php_hs if h["entity_id"] == "CMP-LEDGER")
    assert php_ledger_hs["invariant_count"] >= 1

    new_php = "<?php\nnamespace Acme\\Billing;\nclass Posting { public static function post_entry(int $amt = 1): int { return $amt; } }\n"
    php_versions: dict[str, tuple[str | None, str | None]] = {"src/billing/Posting.php": (old_php, new_php)}
    php_smap = _SymbolMapCache(php_versions)
    php_consumers = find_untouched_consumers(
        idx=php_idx,
        code_files=["src/billing/Posting.php"],
        versions=php_versions,
        smap=php_smap,
        symbol_diffs={"src/billing/Posting.php": php_smap.diff("src/billing/Posting.php")},
        all_changed_files=["src/billing/Posting.php"],
    )
    assert [c["file"] for c in php_consumers] == ["src/app/Caller.php"]

    # --- DR-10 (part 2): SgRoot RuntimeError/ValueError fail-open fallback in consumers.py ---
    # Clear symbol_references so _match_symbol_in_file exercises _has_non_comment_ident -> _collect_ast_non_comment_idents_optional
    with php_conn:
        php_conn.execute("DELETE FROM symbol_references;")

    def _broken_sg_root(*_args, **_kwargs):
        raise RuntimeError("simulated tree-sitter failure")

    with monkeypatch.context() as mp:
        mp.setattr("eidos.core.index.ast.preprocess.parse_sg_root", _broken_sg_root)
        assert collect_ast_non_comment_idents("x = 1\n", ".py") == set()
        fallback_consumers = find_untouched_consumers(
            idx=php_idx,
            code_files=["src/billing/Posting.php"],
            versions=php_versions,
            smap=php_smap,
            symbol_diffs={"src/billing/Posting.php": php_smap.diff("src/billing/Posting.php")},
            all_changed_files=["src/billing/Posting.php"],
        )
        assert [c["file"] for c in fallback_consumers] == ["src/app/Caller.php"]

    # --- DR-12 + sync.py coverage-lift scenarios 1..3 ---
    sync_repo = tmp_path / "sync_cov_repo"
    sync_repo.mkdir()
    sync_eidos = sync_repo / "eidos"
    _write_minimal_acme_specs(sync_eidos, cnt_source="src", cmp_source="src/ledger")
    # Deprecated CMP-AAA-LEGACY-LEDGER sorts alphabetically ahead of active CMP-LEDGER
    (sync_eidos / "architecture" / "components" / "aaa_legacy_ledger.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-AAA-LEGACY-LEDGER\n"
        "title: Deprecated Legacy Ledger\n"
        "container: CNT-BILLING\n"
        "domain: DOM-BILLING\n"
        "status: deprecated\n"
        "source_path: src/ledger\n"
        "---\n# Legacy Ledger\n",
        encoding="utf-8",
    )
    (sync_repo / "src" / "ledger").mkdir(parents=True)
    (sync_repo / "tests").mkdir(parents=True)
    (sync_repo / "src" / "ledger" / "core.py").write_text(
        "def post_entry(x: int) -> int:\n    return x\n", encoding="utf-8"
    )
    ephemeral_py = sync_repo / "src" / "ledger" / "ephemeral.py"
    ephemeral_py.write_text("EPHEMERAL = 1\n", encoding="utf-8")
    (sync_repo / "tests" / "LedgerTests.cs").write_text(
        "public class LedgerTests { [Fact] public void PostsBalancedEntry() {} }\n",
        encoding="utf-8",
    )
    bs_py = sync_repo / "tests" / "test_bs.py"
    bs_py.write_text("def test_bs() -> None:\n    assert True\n", encoding="utf-8")
    _git_init_and_commit(sync_repo, "feat(sync): initial 0-php repo")

    sync_idx = get_architectural_index(repo_root=sync_repo, eidos_dir=sync_eidos, force_new=True)
    sync_idx.sync(force=True)
    sync_conn = sync_idx._get_connection()

    # DR-12: active CMP-LEDGER wins over deprecated CMP-AAA-LEGACY-LEDGER
    mapped_active = map_code_to_components(sync_eidos, ["src/ledger/core.py"], repo_root=sync_repo)
    assert mapped_active and mapped_active[0][1] == "CMP-LEDGER"

    # sync.py scenario 1: _compute_php_composer_manifests_sha256 empty & ws_exclude + incremental PHP test addition
    assert _compute_php_composer_manifests_sha256(sync_repo, [], set(), ()) == ""
    (sync_repo / "tests" / "composer.json").write_text(
        json.dumps({"autoload-dev": {"psr-4": {"Acme\\Tests\\": "tests/"}}}),
        encoding="utf-8",
    )
    (sync_repo / "tests" / "OrderTest.php").write_text(
        "<?php\nfinal class OrderTest { public function testOrder(): void {} }\n",
        encoding="utf-8",
    )
    assert (
        _compute_php_composer_manifests_sha256(sync_repo, ["tests/OrderTest.php"], set(), ("tests/composer.json",))
        == ""
    )
    # Trigger candidate_test_files PHP discovery with empty code_updates to exercise sync.py:1862-1873
    sync_idx.sync(dirty_state=(True, [], []))
    stored_comp_sha = sync_conn.execute(
        "SELECT value FROM metadata WHERE key = 'php_composer_manifests_sha256';"
    ).fetchone()
    assert stored_comp_sha is not None and stored_comp_sha[0] != ""
    # Sync remaining composer.json governed text entry so index is clean
    sync_idx.sync()
    assert sync_idx.is_dirty()[0] is False

    # sync.py scenario 2: legacy empty-doc_id indexed_files rows + code/source -> code/test reclassification
    dup_ledger = sync_eidos / "architecture" / "components" / "dup_ledger.md"
    dup_ledger.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-DUP-LEDGER\n"
        "title: Dup Ledger\n"
        "container: CNT-BILLING\n"
        "status: active\n"
        "source_path: src/dup_ledger\n"
        "---\n# Dup Ledger\n",
        encoding="utf-8",
    )
    with sync_conn:
        sync_conn.executemany(
            "INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type) VALUES (?, ?, ?, ?, ?);",
            [
                ("eidos/architecture/components/dup_ledger.md", 0.0, "stale", "", "tech/component"),
                ("eidos/ghost.md", 1.0, "ghost_sha", "", "unknown"),
            ],
        )
    sync_idx.sync()
    assert sync_conn.execute("SELECT 1 FROM indexed_files WHERE rel_path = 'eidos/ghost.md';").fetchone() is None
    dup_row = sync_conn.execute(
        "SELECT doc_id FROM indexed_files WHERE rel_path = 'eidos/architecture/components/dup_ledger.md';"
    ).fetchone()
    assert dup_row is not None and dup_row["doc_id"] == "CMP-DUP-LEDGER"

    # Reclassify tests/test_bs.py from code/source -> code/test during code-only sync (sync.py:1840-1841)
    ephemeral_py.unlink()
    bs_stat = bs_py.stat()
    with sync_conn:
        sync_conn.execute(
            "INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type) VALUES (?, ?, ?, ?, ?);",
            ("tests/test_bs.py", bs_stat.st_mtime, "bs_sha", "CMP-LEDGER", "code/source"),
        )
        sync_conn.execute(
            "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES ('tests/test_bs.py', 'CMP-LEDGER', 'source_path');"
        )
    sync_idx.sync()
    bs_row = sync_conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'tests/test_bs.py';").fetchone()
    assert bs_row is not None and bs_row["doc_type"] == "code/test"
    assert (
        sync_conn.execute(
            "SELECT 1 FROM symbol_mappings WHERE symbol = 'tests/test_bs.py' AND kind = 'source_path';"
        ).fetchone()
        is None
    )

    # sync.py scenario 3: workspace.exclude + workspace.tests.include across is_dirty() and sync()
    (sync_repo / "skip_dir").mkdir(parents=True)
    (sync_repo / "skip_dir" / "ignored_test.py").write_text("def test_ignored():\n    assert True\n", encoding="utf-8")
    (sync_repo / "qa_custom").mkdir(parents=True)
    (sync_repo / "qa_custom" / "test_extra.py").write_text("def test_extra():\n    assert True\n", encoding="utf-8")
    (sync_repo / "qa_custom" / "not_a_test_helper.py").write_text(
        "def helper_fn() -> int:\n    return 1\n", encoding="utf-8"
    )
    (sync_repo / "extra_single_test.py").write_text("def test_single():\n    assert True\n", encoding="utf-8")
    (sync_eidos / "eidos.yaml").write_text(
        "workspace:\n"
        '  exclude: ["skip_dir/**"]\n'
        "  tests:\n"
        '    include: ["qa_custom", "qa_custom", "extra_single_test.py", "skip_dir/ignored_test.py"]\n'
        '    exclude: ["qa_custom/not_a_test_helper.py"]\n',
        encoding="utf-8",
    )
    is_dirty_flag, to_upd, _deleted = sync_idx.is_dirty()
    assert is_dirty_flag is True
    upd_rels = {p.relative_to(sync_repo).as_posix() for p in to_upd}
    assert "qa_custom/test_extra.py" in upd_rels
    assert "extra_single_test.py" in upd_rels
    assert "qa_custom/not_a_test_helper.py" not in upd_rels
    assert "skip_dir/ignored_test.py" not in upd_rels

    sync_idx.sync()
    assert sync_idx.is_dirty()[0] is False
    indexed_tests = {
        r[0] for r in sync_conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/test';").fetchall()
    }
    assert "qa_custom/test_extra.py" in indexed_tests
    assert "extra_single_test.py" in indexed_tests
    assert "qa_custom/not_a_test_helper.py" not in indexed_tests
    assert "skip_dir/ignored_test.py" not in indexed_tests
