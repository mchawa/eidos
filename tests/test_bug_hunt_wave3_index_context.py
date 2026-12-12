"""Wave 3 regression tests hardening polyglot AST extraction, incremental sync, SQLite scalability, and context budgets."""

from __future__ import annotations

import ast
import os
import sqlite3
import subprocess
from pathlib import Path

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
)
from eidos.core.index.ast_diff import diff_public_symbols, has_structural_changes, public_symbol_map
from eidos.core.index.context import build_tiered_context_slice, get_context_slice
from eidos.core.index.context.globs import _expand_context_file_pattern, split_brace_aware_csv
from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.eval_harness import evaluate_retrieval_from_git_history
from eidos.core.index.graph.affected_tests import TIER_GIT_COCHANGE_SIBLING_TESTS, compute_affected_tests
from eidos.core.index.graph.fts_query import execute_fts_query
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import _immediate_write_transaction, ensure_cache_schema, open_cache_connection
from eidos.core.index.graph.traversal import (
    compute_governance_health,
    execute_k_hop_traversal,
    query_spec_catalog_in_db,
)
from eidos.core.index.http.ast_http import (
    _blank_comments_outside_strings,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.semantic import pack_embedding_f32, query_semantic_embeddings
from eidos.core.index.sync.code_graph import build_module_to_file_map, resolve_import_target_file


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Wave3 Test",
        "GIT_AUTHOR_EMAIL": "wave3@example.com",
        "GIT_COMMITTER_NAME": "Wave3 Test",
        "GIT_COMMITTER_EMAIL": "wave3@example.com",
    }
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)


def _init_minimal_repo(repo: Path) -> Path:
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "contracts").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "commerce" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "explorations").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas" / "archive").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        "title: Acme System\n"
        "status: active\n"
        "archetypes:\n"
        "  - service\n"
        "---\n"
        "= System: Acme System\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "commerce" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-COMMERCE\ntitle: Commerce\nstatus: active\n---\n= Domain: Commerce\n",
        encoding="utf-8",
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
    (eidos_dir / "architecture" / "containers" / "api.adoc").write_text(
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
        "= Container: API Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "users.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-USERS\n"
        "title: UsersComponent\n"
        "container: CNT-API\n"
        "status: active\n"
        "source_path: src/api/users.py\n"
        "---\n"
        "= Component: UsersComponent\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "broken.adoc").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-BROKEN\n"
        "title: Broken OpenAPI\n"
        "status: active\n"
        "protocol: openapi\n"
        "container: CNT-API\n"
        "specification_file: specs/broken.yaml\n"
        "---\n"
        "= Contract: Broken\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "users.adoc").write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-USERS\n"
        "title: Users OpenAPI\n"
        "status: active\n"
        "protocol: openapi\n"
        "container: CNT-API\n"
        "specification_file: specs/users.yaml\n"
        "---\n"
        "= Contract: Users\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "web.adoc").write_text(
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
        "= Container: Web Frontend\n",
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

    (eidos_dir / "architecture" / "system-architecture.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-ACME\n"
        "title: Acme Architecture\n"
        "status: active\n"
        "---\n"
        "= Architecture: Acme\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "core.adoc").write_text(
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
        "= Container: Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "brace.adoc").write_text(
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
        "= Component: BraceWorkers\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "commerce" / "capabilities" / "checkout.adoc").write_text(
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
        "= Capability: Commerce\n",
        encoding="utf-8",
    )

    # H8: Exploration graduated_to archived SpecDelta targeting CNT-CORE
    (eidos_dir / "explorations" / "exp-001.adoc").write_text(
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
        "= Exploration: Core Spike\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "archive" / "dlt-2026-001-core-abcd.adoc").write_text(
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
        "= SpecDelta: Init Core\n",
        encoding="utf-8",
    )

    # M4: Colliding duplicate specs dup_a.adoc and dup_b.adoc
    dup_a = eidos_dir / "architecture" / "components" / "dup_a.adoc"
    dup_b = eidos_dir / "architecture" / "components" / "dup_b.adoc"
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
            f"= Component: {label}\n",
            encoding="utf-8",
        )

    # M2: Spec with X in filename that must NOT match dangling edge 'foo_bar.adoc' via '_' wildcard
    (eidos_dir / "architecture" / "components" / "fooXbar.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-FOOXBAR\n"
        "title: FooXBar\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/php\n"
        "---\n"
        "= Component: FooXBar\n",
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

        arch_p = eidos_dir / "architecture" / "system-architecture.adoc"
        arch_p.write_text(arch_p.read_text(encoding="utf-8") + "\nUpdated prose.\n", encoding="utf-8")
        os.utime(arch_p, (arch_p.stat().st_atime + 2, arch_p.stat().st_mtime + 2))
        idx.sync()

        # Also directly edit CNT-CORE (evicting CNT-CORE incoming graduated_to edges) and verify archived DLT-2026-001 re-populates it
        cnt_core_p = eidos_dir / "architecture" / "containers" / "core.adoc"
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

        # M4: Renaming dup_a.adoc from CMP-COLLIDE -> CMP-RENAMED automatically indexes surviving dup_b.adoc as CMP-COLLIDE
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
        assert collide_fp.endswith("dup_b.adoc")

        # M2: Dangling edge with '_' ('foo_bar.adoc') must NOT match 'fooXbar.adoc' or code/test rows
        with _immediate_write_transaction(conn):
            conn.execute(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) "
                "VALUES ('CNT-CORE', 'foo_bar.adoc', 'depends_on', 'declared_spec', 'test');"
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
    assert any(imp.endswith("\\bootstrap.php") for imp in php_imps)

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
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('CMP-FOO1BAR', 'tech/component', 'Foo1Bar', 'active', 'DOM-A', '.eidos/components/foo1.adoc', ?);",
                (
                    orjson.dumps(
                        {"id": "CMP-FOO1BAR", "type": "tech/component", "title": "Foo1Bar", "status": "active"}
                    ).decode(),
                ),
            )
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('CMP-FOO_BAR', 'tech/component', 'Foo_Bar', 'active', 'DOM-A', '.eidos/components/foo_u.adoc', ?);",
                (
                    orjson.dumps(
                        {"id": "CMP-FOO_BAR", "type": "tech/component", "title": "Foo_Bar", "status": "active"}
                    ).decode(),
                ),
            )
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('CMP-FOOXBAR', 'tech/component', 'FooXBar', 'active', 'DOM-A', '.eidos/components/foox.adoc', ?);",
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
                        f"eidos/components/b{i}.adoc",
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

        # M17a: query_spec_catalog_in_db preserves leading dot on '.eidos/components/foo1.adoc'
        dot_eidos = tmp_path / ".eidos"
        (dot_eidos / "components").mkdir(parents=True)
        (dot_eidos / "components" / "foo1.adoc").write_text("= Foo1\n", encoding="utf-8")
        specs_by_id, _ = query_spec_catalog_in_db(conn, dot_eidos, repo_root=tmp_path)
        assert specs_by_id["CMP-FOO1BAR"][0] == tmp_path / ".eidos" / "components" / "foo1.adoc"

        # H16 + M16b: Lowercase 'cmp-foo_bar quasar flux' boosts CMP-FOO_BAR #1 (not CMP-FOOXBAR) across >1,050 AND matches
        fts_hits = execute_fts_query(conn, "cmp-foo_bar quasar flux", limit=5, use_semantic=False)
        assert fts_hits[0]["id"] == "CMP-FOO_BAR"
        if len(fts_hits) > 1 and fts_hits[1]["id"] == "CMP-FOOXBAR":
            assert fts_hits[0]["rank"] < fts_hits[1]["rank"] - 500.0

        # L5: compute_governance_health tolerates non-numeric max_imports in ratchet_baseline
        with _immediate_write_transaction(conn):
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES ('ARCH-BAD', 'tech/architecture', 'Arch', 'active', 'DOM-A', 'eidos/arch.adoc', ?);",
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
    (go_eidos / "architecture" / "containers" / "go_svc.adoc").write_text(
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
        "= Container: Go Service\n",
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
    comps_5 = [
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
        matched_reasons={c["id"]: ["Direct match"] for c in comps_5},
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
    comps_3 = [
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
        matched_reasons={c["id"]: ["Direct"] for c in comps_3},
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
    (ctx_eidos / "architecture" / "containers" / "api.adoc").write_text(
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
        "= API\n",
        encoding="utf-8",
    )
    (ctx_eidos / "architecture" / "containers" / "api_worker.adoc").write_text(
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
        "= API Worker\n",
        encoding="utf-8",
    )
    (ctx_eidos / "architecture" / "components" / "fooxbar.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-FOOXBAR\n"
        "title: FooXBar\n"
        "container: CNT-API-WORKER\n"
        "status: active\n"
        "source_path: src/worker\n"
        "---\n"
        "= FooXBar\n",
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
                        f"eidos/architecture/components/sd{i}.adoc",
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
    (eval_eidos / "architecture" / "containers" / "billing.adoc").write_text(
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
        "= Container: Billing Service\n\nProcesses invoice ledger settlements.\n",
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
