"""Wave 2 consolidation and divergence regression tests for CNT-EIDOS-INDEX and CNT-EIDOS-VCS."""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path, PureWindowsPath

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast.preprocess import (
    _strip_commented_out_code_blocks,
    _strip_leading_decorators_from_signature,
    blank_comments_outside_strings,
    collect_ast_non_comment_idents,
    matches_bound_test_symbol,
)
from eidos.core.index.context import (
    _has_glob_magic as ctx_has_glob_magic,
)
from eidos.core.index.context import (
    build_tiered_context_slice,
    split_brace_aware_csv,
)
from eidos.core.index.context import (
    expand_brace_globs as ctx_expand_brace_globs,
)
from eidos.core.index.context.globs import _GLOB_EXCLUDED_DIRS, _has_glob_magic, expand_brace_globs
from eidos.core.index.context.memories import (
    _resolve_git_head_sha,
    _scan_memory_h2_sections,
    evaluate_memory_freshness,
    extract_memory_sections,
)
from eidos.core.index.graph.affected_tests import (
    TIER_AST_TEST_CONSUMER,
    TIER_DIRECT_INVARIANT,
    _normalize_test_binding,
    compute_affected_tests,
)
from eidos.core.index.graph.fts_query import execute_fts_query, find_symbol_in_db
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.hotspots import _normalize_bound_test_file, compute_architectural_hotspots
from eidos.core.index.graph.storage import (
    SQLITE_IN_CHUNK,
    _acquire_os_file_lock,
    _release_os_file_lock,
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
from eidos.core.index.graph.traversal import query_spec_catalog_in_db
from eidos.core.index.http.ast_http import (
    _blank_comments_outside_strings,
    _eval_url_expr,
    _expand_template_text,
    _unquote_str_token,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.http.linker import _extract_contract_http_routes
from eidos.core.index.semantic import _semantic_sync_lock
from eidos.core.index.sync import _check_php_composer_dirty, _compute_php_composer_manifests_sha256
from eidos.core.index.sync.cochange import _parse_git_log_name_only, _resolve_git_dirs, read_git_head_sha
from eidos.core.index.sync.code_graph import (
    _CodeOwnershipResolver,
    _normalize_rel_path,
    build_php_composer_context_from_db,
    build_polyglot_import_context,
    build_reverse_test_import_map,
    load_component_to_container_map,
    resolve_unindexed_file_owners,
)
from eidos.core.index.sync.spec_edges import index_test_bindings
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


def _git_init_and_commit(repo: Path, message: str = "init") -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "Tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
    }
    if not (repo / ".git").exists():
        subprocess.run(["git", "init", "-b", "main"], cwd=repo, env=env, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", message], cwd=repo, env=env, check=True, capture_output=True)
    out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env, check=True, capture_output=True, text=True)
    return out.stdout.strip()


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
    endpoints = get_ast_indexer().extract_http_endpoints(Path("OrdersController.cs"), cs_source)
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
    assert _check_php_composer_dirty(conn, repo, {}) == (False, "")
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
    versions = {"app/ledger/core.py": (old_core, new_core)}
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
    indexer = get_ast_indexer()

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
    php_versions = {"src/billing/Posting.php": (old_php, new_php)}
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
