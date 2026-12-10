"""Tests for polyglot AST symbol reference graph, `eidos index find-references`, consumer precision, and repo-map weighting."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.preprocess import MAX_REFS_PER_FILE, is_valid_reference_name
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.storage import (
    _MANAGED_TABLES,
    SCHEMA_VERSION,
    ensure_cache_schema,
    provenance_to_confidence,
)
from eidos.vcs.drift import detect_drift

runner = CliRunner()


def _git(cwd: Path, *args: str) -> None:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"


def test_polyglot_ast_reference_extraction_filters_and_vue_offsets() -> None:
    """Verify polyglot call/instantiation/inheritance extraction, builtin filtering, cap, and Vue/PHP support."""
    idx = AstGrepIndexer()

    assert not is_valid_reference_name("ab")
    assert not is_valid_reference_name("len")
    assert not is_valid_reference_name("toString")
    assert is_valid_reference_name("verify_hmac_signature")

    # Python: calls, chained calls, subscript calls, inheritance, comments/strings ignored, builtin filtered
    py_src = (
        "from mod import BaseVerifier, verify_token\n"
        "# verify_comment_only()\n"
        'MSG = "verify_string_only()"\n'
        "class TokenVerifier(BaseVerifier):\n"
        "    def validate(self, raw: str) -> bool:\n"
        "        _ = len(raw)\n"
        "        get_client().send_payload(raw)\n"
        "        items[0].process_item()\n"
        "        return verify_token(raw)\n"
    )
    py_refs = idx.extract_references(Path("sample.py"), py_src)
    py_map = {(r.referenced_symbol, r.ref_kind, r.caller_symbol, r.line_num) for r in py_refs}
    assert ("BaseVerifier", "inheritance", "TokenVerifier", 4) in py_map
    assert ("get_client", "call", "TokenVerifier.validate", 7) in py_map
    assert ("send_payload", "call", "TokenVerifier.validate", 7) in py_map
    assert ("process_item", "call", "TokenVerifier.validate", 8) in py_map
    assert ("verify_token", "call", "TokenVerifier.validate", 9) in py_map
    assert all(r.referenced_symbol not in {"len", "verify_comment_only", "verify_string_only"} for r in py_refs)
    assert idx.extract_references(Path("sample.py"), py_src, max_refs=0) == []

    # TypeScript: new instantiation, extends, generic type_ref, call
    ts_src = (
        "class CustomClient extends BaseClient implements RunnerIface<PayloadDto> {\n"
        "  fetchData() {\n"
        "    const parser = new PayloadParser();\n"
        "    return parser.decodePayload();\n"
        "  }\n"
        "}\n"
    )
    ts_refs = idx.extract_references(Path("client.ts"), ts_src)
    ts_syms = {(r.referenced_symbol, r.ref_kind) for r in ts_refs}
    assert ("BaseClient", "inheritance") in ts_syms
    assert ("RunnerIface", "inheritance") in ts_syms
    assert ("PayloadDto", "type_ref") in ts_syms
    assert ("PayloadParser", "instantiation") in ts_syms
    assert ("decodePayload", "call") in ts_syms

    # Vue SFC: <script> line offset preserved
    vue_src = (
        "<template>\n  <div>Hello</div>\n</template>\n"
        '<script setup lang="ts">\n'
        "function bootWidget() {\n"
        "  return hydrateDashboard();\n"
        "}\n"
        "</script>\n"
    )
    vue_refs = idx.extract_references(Path("Widget.vue"), vue_src)
    assert any(r.referenced_symbol == "hydrateDashboard" and r.line_num == 6 for r in vue_refs)

    # PHP: function call, member call, nullsafe member call, scoped call, new, extends
    php_src = (
        "<?php\n"
        "class InvoiceHandler extends BaseHandler {\n"
        "    public function process(): void {\n"
        "        $svc = new LedgerClient();\n"
        "        $svc->recordEntry();\n"
        "        $svc?->safeWork();\n"
        "        AuditLog::writeEvent();\n"
        "        dispatch_invoice();\n"
        "    }\n"
        "}\n"
    )
    php_refs = idx.extract_references(Path("InvoiceHandler.php"), php_src)
    php_syms = {(r.referenced_symbol, r.ref_kind) for r in php_refs}
    assert ("BaseHandler", "inheritance") in php_syms
    assert ("LedgerClient", "instantiation") in php_syms
    assert ("recordEntry", "call") in php_syms
    assert ("safeWork", "call") in php_syms
    assert ("writeEvent", "call") in php_syms
    assert ("dispatch_invoice", "call") in php_syms
    assert idx.extract_references(Path("InvoiceHandler.php"), php_src, max_refs=0) == []

    # Rust: impl Trait for Type + call + turbofish + struct instantiation
    rs_src = (
        "impl DigestTrait for ShaWorker {\n"
        "    fn compute(&self) {\n"
        "        let cfg = WorkerConfig { retries: 3 };\n"
        "        ledger::record_tx::<u64>(cfg);\n"
        "        run_digest(cfg);\n"
        "    }\n"
        "}\n"
    )
    rs_refs = idx.extract_references(Path("worker.rs"), rs_src)
    rs_syms = {(r.referenced_symbol, r.ref_kind) for r in rs_refs}
    assert ("DigestTrait", "inheritance") in rs_syms
    assert ("WorkerConfig", "instantiation") in rs_syms
    assert ("record_tx", "call") in rs_syms
    assert ("run_digest", "call") in rs_syms

    # Kotlin inheritance + Ruby inheritance & .new instantiation + Go receiver caller
    kt_refs = idx.extract_references(Path("Order.kt"), "class OrderWorker : BaseWorker(), Auditable {}\n")
    assert any(r.referenced_symbol == "BaseWorker" and r.ref_kind == "inheritance" for r in kt_refs)
    rb_refs = idx.extract_references(
        Path("worker.rb"),
        "class InvoiceWorker < BaseWorker\n  def run\n    LedgerClient.new\n  end\nend\n",
    )
    assert any(r.referenced_symbol == "BaseWorker" and r.ref_kind == "inheritance" for r in rb_refs)
    assert any(r.referenced_symbol == "LedgerClient" and r.ref_kind == "instantiation" for r in rb_refs)
    go_method_refs = idx.extract_references(
        Path("worker.go"),
        "package main\nfunc (w *Worker) Process() {\n    startServer()\n}\n",
    )
    assert any(r.referenced_symbol == "startServer" and r.caller_symbol == "Worker.Process" for r in go_method_refs)

    # Per-file cap enforcement
    many_calls = "\n".join(f"call_helper_{i}()" for i in range(60))
    capped = idx.extract_references(Path("many.py"), many_calls, max_refs=15)
    assert len(capped) == 15
    assert MAX_REFS_PER_FILE == 500

    # Unsupported extension, PHP namespace-qualified refs & cap, Go/Java/C# coverage
    assert idx.extract_references(Path("notes.md"), "hello()") == []
    php_many = "<?php\n" + "\n".join(f"\\App\\Svc\\Worker::exec_step_{i}();" for i in range(20))
    php_capped = idx.extract_references(Path("cap.php"), php_many, max_refs=5)
    assert len(php_capped) == 5
    # Cover PHP duplicate call, member/func/instantiation/inheritance caps & qualified names
    php_edge = (
        "<?php\n"
        "class SubClass extends \\App\\BaseClass implements \\App\\BaseIface {\n"
        "  public function go() {\n"
        "    helper_func(); helper_func();\n"
        "    $a->member_op();\n"
        "    new \\App\\Svc\\Widget();\n"
        "  }\n"
        "}\n"
    )
    assert len(idx.extract_references(Path("edge.php"), php_edge, max_refs=1)) == 1
    assert (
        len(idx.extract_references(Path("edge.php"), "<?php\n$a->mem_call_one(); $a->mem_call_two();\n", max_refs=1))
        == 1
    )
    assert len(idx.extract_references(Path("edge.php"), "<?php\nnew WidgetOne(); new WidgetTwo();\n", max_refs=1)) == 1
    assert (
        len(
            idx.extract_references(
                Path("edge.php"), "<?php\nclass A extends BaseOne implements IfaceTwo {}\n", max_refs=1
            )
        )
        == 1
    )

    go_src = "package main\nfunc main() {\n    cfg := ServerConfig{Port: 8080}\n    startServer(cfg)\n}\n"
    go_refs = idx.extract_references(Path("main.go"), go_src)
    assert any(r.referenced_symbol == "startServer" and r.ref_kind == "call" for r in go_refs)
    assert any(r.referenced_symbol == "ServerConfig" and r.ref_kind == "instantiation" for r in go_refs)

    cs_src = "class OrderSvc : BaseOrderSvc { void Run() { var x = new AuditClient(); x.EmitAudit(); } }\n"
    cs_refs = idx.extract_references(Path("OrderSvc.cs"), cs_src)
    assert any(r.referenced_symbol == "BaseOrderSvc" and r.ref_kind == "inheritance" for r in cs_refs)
    assert any(r.referenced_symbol == "AuditClient" and r.ref_kind == "instantiation" for r in cs_refs)
    assert any(r.referenced_symbol == "EmitAudit" and r.ref_kind == "call" for r in cs_refs)

    # Multi-symbol update + empty find_references edge case
    assert idx._extract_callee_leaf("") == ""
    assert idx._extract_callee_leaf("pkg::Type<T>") == "Type"


def test_symbol_reference_extraction_cli_consumer_precision_and_repo_map(tmp_path: Path) -> None:
    """Verify INV-INDEX-SYMBOL-REFERENCE-GRAPH end-to-end across storage, sync, CLI, consumers, and repo-map."""
    assert SCHEMA_VERSION == "2.26.0"
    assert len(_MANAGED_TABLES) == 19
    assert "symbol_references" in _MANAGED_TABLES
    assert provenance_to_confidence("ast_reference") == "derived"

    # 1. Verify SCHEMA_VERSION 2.25.0 -> 2.26.0 migration preserves compatible spec_embeddings
    mig_db = tmp_path / "mig.db"
    mconn = sqlite3.connect(str(mig_db))
    ensure_cache_schema(mconn)
    mconn.execute("UPDATE metadata SET value = '2.25.0' WHERE key = 'schema_version';")
    mconn.execute(
        "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
        ("CMP-DEMO", "abc123", "test-model", b"\x00" * 16),
    )
    mconn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
    mconn.commit()
    ensure_cache_schema(mconn)
    assert mconn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.26.0"
    assert mconn.execute("SELECT COUNT(*) FROM spec_embeddings WHERE entity_id = 'CMP-DEMO';").fetchone()[0] == 1
    mconn.close()

    # 2. Build a Git repository with real callers, comment-only mentions, constants, callbacks, and tests
    repo = tmp_path / "ref_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ref-test@example.com")
    _git(repo, "config", "user.name", "Ref Tester")

    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-REF\ntitle: Ref System\nstatus: active\n---\n= Ref\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "core.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\n---\n= Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "provider.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-PROVIDER\ntitle: Provider\ncontainer: CNT-CORE\n"
        "status: active\nsource_path: src/provider.py\n---\n= Provider\n\n== Public Surface\n"
        "* `compute_quote`, `unused_helper`, `QUOTE_TAX_RATE`, `callback_handler`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "caller.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-CALLER\ntitle: Caller\ncontainer: CNT-CORE\n"
        "status: active\nsource_path:\n  - src/caller_real.py\n  - src/caller_comment_only.py\n"
        "  - src/caller_const_and_cb.py\n---\n= Caller\n\n== Public Surface\n"
        "* `run_checkout`, `noop_worker`, `register_handlers`\n",
        encoding="utf-8",
    )

    (repo / "src").mkdir()
    (repo / "src" / "provider.py").write_text(
        "QUOTE_TAX_RATE = 0.08\n\n"
        "def compute_quote(amount: int) -> float:\n"
        "    return amount * (1.0 + QUOTE_TAX_RATE)\n\n"
        "def unused_helper(x: int) -> int:\n"
        "    return x + 1\n\n"
        "def callback_handler(event: str) -> str:\n"
        "    return event.upper()\n",
        encoding="utf-8",
    )
    (repo / "src" / "caller_real.py").write_text(
        "from src.provider import compute_quote\n\n"
        "def run_checkout(total: int) -> float:\n"
        "    return compute_quote(total)\n",
        encoding="utf-8",
    )
    # Imports compute_quote from src.provider, only mentions unused_helper in comments and multi-line docstrings!
    (repo / "src" / "caller_comment_only.py").write_text(
        "from src.provider import compute_quote\n\n"
        "# Note: unused_helper is mentioned only in a comment and never called\n"
        "def noop_worker(total: int) -> float:\n"
        '    """Multi-line docstring mentioning\n'
        "    unused_helper without actually calling it.\n"
        '    """\n'
        "    return compute_quote(total)\n",
        encoding="utf-8",
    )
    # References module constant QUOTE_TAX_RATE and passes callback_handler as bare callback!
    (repo / "src" / "caller_const_and_cb.py").write_text(
        "from src.provider import QUOTE_TAX_RATE, callback_handler\n\n"
        "def register_handlers(registry: list) -> float:\n"
        "    registry.append(callback_handler)\n"
        "    return QUOTE_TAX_RATE\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_provider.py").write_text(
        "from src.provider import compute_quote\n\n"
        "def test_quote_calculation() -> None:\n"
        "    assert compute_quote(100) > 100\n",
        encoding="utf-8",
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: initial reference graph fixture")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)

    # Status exposes total_references
    status = idx.get_index_status()
    assert status["schema_version"] == "2.26.0"
    assert status["ast"]["total_references"] >= 3

    # CLI `eidos index find-references` JSON & Rich & --no-include-tests
    res_all = runner.invoke(app, ["index", "find-references", "compute_quote", "--path", str(eidos_dir), "--json"])
    assert res_all.exit_code == 0, res_all.output
    payload = json.loads(res_all.output)
    assert payload["count"] == 3
    files_found = {r["file"] for r in payload["references"]}
    assert files_found == {"src/caller_real.py", "src/caller_comment_only.py", "tests/test_provider.py"}
    assert all(r["provenance"] == "ast_reference" and r["confidence"] == "derived" for r in payload["references"])
    real_ref = next(r for r in payload["references"] if r["file"] == "src/caller_real.py")
    assert real_ref["caller_symbol"] == "run_checkout"
    assert real_ref["entity_id"] == "CMP-CALLER"
    assert real_ref["line_num"] == 4

    res_no_tests = runner.invoke(
        app,
        ["index", "find-references", "compute_quote", "--no-include-tests", "--path", str(eidos_dir), "--json"],
    )
    assert res_no_tests.exit_code == 0
    payload_nt = json.loads(res_no_tests.output)
    assert payload_nt["count"] == 2
    assert all(not r["is_test"] for r in payload_nt["references"])

    res_rich = runner.invoke(app, ["index", "find-references", "compute_quote", "--path", str(eidos_dir)])
    assert res_rich.exit_code == 0
    assert "run_checkout" in res_rich.output

    res_empty = runner.invoke(app, ["index", "find-references", "nonexistent_symbol_xyz", "--path", str(eidos_dir)])
    assert res_empty.exit_code == 0
    assert "No AST references found" in res_empty.output

    # Repo map runs cleanly with import-scoped reference weighting
    rmap = idx.get_repo_map(max_tokens=1500)
    assert "src/provider.py" in rmap

    # 3. Consumer precision: edit unused_helper, QUOTE_TAX_RATE, and callback_handler (NOT compute_quote)
    (repo / "src" / "provider.py").write_text(
        "QUOTE_TAX_RATE = 0.09\n\n"
        "def compute_quote(amount: int) -> float:\n"
        "    return amount * (1.0 + QUOTE_TAX_RATE)\n\n"
        "def unused_helper(x: int) -> int:\n"
        "    return x + 2\n\n"
        "def callback_handler(event: str) -> str:\n"
        "    return event.lower()\n",
        encoding="utf-8",
    )
    drift = detect_drift(repo_root=repo, eidos_dir=eidos_dir, uncommitted=True)
    consumer_files = {c["file"]: c for c in drift.untouched_consumers}
    # Comment-only mention of unused_helper must be suppressed!
    assert "src/caller_comment_only.py" not in consumer_files
    # Constant QUOTE_TAX_RATE and bare callback callback_handler MUST be preserved!
    assert "src/caller_const_and_cb.py" in consumer_files
    assert "QUOTE_TAX_RATE" in consumer_files["src/caller_const_and_cb.py"]["symbols"]
    assert "callback_handler" in consumer_files["src/caller_const_and_cb.py"]["symbols"]

    # 4. Incremental AND force=True pruning on file deletion removes orphaned symbol_references rows
    (repo / "src" / "caller_real.py").unlink()
    idx.sync()
    remaining_refs = idx.find_references("compute_quote", include_tests=True)
    assert all(r["file"] != "src/caller_real.py" for r in remaining_refs)

    (repo / "src" / "caller_comment_only.py").unlink()
    idx.sync(force=True)
    remaining_after_force = idx.find_references("compute_quote", include_tests=True)
    assert all(r["file"] != "src/caller_comment_only.py" for r in remaining_after_force)

    # Empty query & dot-only leaf & disk-read extract_references(content=None) & Rich status telemetry
    assert idx.find_references("   ") == []
    assert idx.find_references("...") == []
    disk_refs = AstGrepIndexer().extract_references(repo / "src" / "caller_const_and_cb.py")
    assert isinstance(disk_refs, list)
    assert AstGrepIndexer().extract_references(repo / "src" / "missing_file.py") == []
    res_status = runner.invoke(app, ["index", "status", "--path", str(eidos_dir)])
    assert res_status.exit_code == 0
    assert "AST References" in res_status.output
