"""Tests for AST symbol-reference blast radius and ICF-gated task context boosting (DLT-2026-210)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import orjson
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.context import (
    _resolve_task_symbol_and_path_components,
    _resolve_task_symbol_path_and_ref_hits,
    build_tiered_context_slice,
)
from eidos.core.index.context.models import TIER_TOKEN_BUDGETS
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import (
    EDGE_PROVENANCE_PRECEDENCE,
    PROVENANCE_TO_CONFIDENCE,
    allowed_provenances_for_confidence,
)
from eidos.core.index.graph.traversal import (
    _extract_symbol_query_targets,
    _project_symbol_reference_callers,
    execute_k_hop_traversal,
)


def test_symbol_references_blast_radius_and_icf_gated_task_context(tmp_path: Path) -> None:
    """Verify INV-SYMBOL-REF-CONTEXT-AND-BLAST-RADIUS across storage provenance, symbol blast radius, and ICF-gated task context."""
    # 1. Storage provenance alignment
    assert PROVENANCE_TO_CONFIDENCE["ast_reference"] == "derived"
    assert (
        EDGE_PROVENANCE_PRECEDENCE["ast_http"]
        < EDGE_PROVENANCE_PRECEDENCE["ast_reference"]
        < EDGE_PROVENANCE_PRECEDENCE["ast_import"]
        < EDGE_PROVENANCE_PRECEDENCE["declared_spec"]
    )
    assert "ast_reference" not in allowed_provenances_for_confidence("observed")
    assert "ast_reference" in allowed_provenances_for_confidence("derived")
    assert "ast_reference" in allowed_provenances_for_confidence("inferred")

    # 2. Build hermetic synthetic repository with controlled call graph and fanouts
    repo = tmp_path / "symref_repo"
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True)
    (eidos_dir / "domains" / "payments" / "capabilities").mkdir(parents=True)
    for sub in ("core", "billing", "facade", "payroll", "di_caller", "unrelated", "archived", "callers"):
        (repo / "src" / sub).mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-SYMREF\ntitle: SymRef Repo\nstatus: active\nversion: 1.0.0\n---\n= SymRef Repo\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "payments" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-PAYMENTS\ntitle: Payments\nstatus: active\nclassification: core\n---\n= Payments\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Runtime\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\ndomain: DOM-PAYMENTS\n---\n= App Runtime\n",
        encoding="utf-8",
    )
    synth_inv = "INV" + "-SETTLEMENT-NONNEGATIVE"
    (eidos_dir / "domains" / "payments" / "capabilities" / "settlement.adoc").write_text(
        "---\ntype: product/capability\nid: CAP-SETTLEMENT\ntitle: Fee Settlement\n"
        "domain: DOM-PAYMENTS\nstatus: active\nversion: 1.0.0\n"
        "technical:\n  containers: [CNT-APP]\n  components: [CMP-CORE, CMP-BILLING]\n"
        "  invariants:\n"
        f"    - id: {synth_inv}\n"
        '      rule: "Settlement fees must never be negative."\n'
        '      test_binding: "tests/test_core.py::test_settlement_nonnegative"\n'
        "---\n= Fee Settlement\n",
        encoding="utf-8",
    )

    def _write_cmp(cid: str, slug: str, title: str, spath: str, body: str = "", status: str = "active") -> None:
        (eidos_dir / "architecture" / "components" / f"{slug}.adoc").write_text(
            f"---\ntype: tech/component\nid: {cid}\ntitle: {title}\ncontainer: CNT-APP\n"
            f"status: {status}\nsource_path: {spath}\n---\n= {title}\n\n{body}\n",
            encoding="utf-8",
        )

    _write_cmp("CMP-CORE", "core", "Core Fee Engine", "src/core/fees.py")
    _write_cmp(
        "CMP-BILLING",
        "billing",
        "Invoice Ledger",
        "src/billing/invoice.py",
        body="Computes invoice totals with settlement fee rounding adjustments.",
    )
    _write_cmp("CMP-FACADE", "facade", "External Gateway", "src/facade/gateway.py")
    _write_cmp("CMP-PAYROLL", "payroll", "Payroll Disbursement", "src/payroll/disburse.py")
    _write_cmp("CMP-DI-CALLER", "di-caller", "Factory Caller", "src/di_caller/runner.py")
    _write_cmp(
        "CMP-ARCHIVED-CALLER",
        "archived-caller",
        "Retired Legacy Caller",
        "src/archived/legacy.py",
        status="deprecated",
    )
    _write_cmp(
        "CMP-UNRELATED",
        "unrelated",
        "Quantum Telemetry Archive",
        "src/unrelated/telemetry.py",
        body="Handles quantum telemetry archival pipelines exclusively.",
    )
    for i in range(1, 6):
        _write_cmp(f"CMP-CALLER-{i}", f"caller-{i}", f"Caller Worker {i}", f"src/callers/worker_{i}.py")

    (repo / "src" / "core" / "fees.py").write_text(
        "def calculate_settlement_fee(amount: int) -> int:\n"
        "    return max(0, amount // 100)\n\n"
        "def shared_log_event(msg: str) -> None:\n"
        "    pass\n\n"
        "def test_only_helper(val: int) -> int:\n"
        "    return val + 1\n\n"
        "def make_engine():\n"
        "    return FeeEngine()\n\n"
        "class FeeEngine:\n"
        "    def compute_fee(self, amount: int) -> int:\n"
        "        return calculate_settlement_fee(amount)\n",
        encoding="utf-8",
    )
    # CMP-BILLING imports CMP-CORE (creating an ast_import edge) and calls calculate_settlement_fee twice
    (repo / "src" / "billing" / "invoice.py").write_text(
        "from core.fees import calculate_settlement_fee\n\n"
        "def build_invoice(subtotal: int) -> int:\n"
        "    base_fee = calculate_settlement_fee(subtotal)\n"
        "    extra_fee = calculate_settlement_fee(subtotal + 10)\n"
        "    return subtotal + base_fee + extra_fee\n",
        encoding="utf-8",
    )
    # CMP-FACADE calls calculate_settlement_fee without a direct import of core.fees (dynamic injection/re-export)
    (repo / "src" / "facade" / "gateway.py").write_text(
        "def dispatch_payment(fn_registry, amount: int) -> int:\n    return calculate_settlement_fee(amount)\n",
        encoding="utf-8",
    )
    # CMP-PAYROLL references FeeEngine directly and calls compute_fee
    (repo / "src" / "payroll" / "disburse.py").write_text(
        "from core.fees import FeeEngine\n\n"
        "def run_payroll(total: int) -> int:\n"
        "    return FeeEngine().compute_fee(total)\n",
        encoding="utf-8",
    )
    # CMP-DI-CALLER imports make_engine (coupled to CMP-CORE via code_couplings) and calls engine.compute_fee()
    # WITHOUT referencing FeeEngine literally -> exercises seed_coupled_entities (source_entity_id/target_entity_id)
    (repo / "src" / "di_caller" / "runner.py").write_text(
        "from core.fees import make_engine\n\n"
        "def run_factory_fee(total: int) -> int:\n"
        "    eng = make_engine()\n"
        "    return eng.compute_fee(total)\n",
        encoding="utf-8",
    )
    # Deprecated component calls calculate_settlement_fee -> excluded from active blast radius and ICF count
    (repo / "src" / "archived" / "legacy.py").write_text(
        "from core.fees import calculate_settlement_fee\n\n"
        "def old_flow(x: int) -> int:\n"
        "    return calculate_settlement_fee(x)\n",
        encoding="utf-8",
    )
    # CMP-UNRELATED defines and calls an unrelated OtherEngine.compute_fee (no link to CMP-CORE / FeeEngine)
    (repo / "src" / "unrelated" / "telemetry.py").write_text(
        "class OtherEngine:\n"
        "    def compute_fee(self, val: int) -> int:\n"
        "        return val\n\n"
        "def record_telemetry(x: int) -> int:\n"
        "    return OtherEngine().compute_fee(x)\n",
        encoding="utf-8",
    )
    # 5 distinct caller components call shared_log_event (fanout 5 > ICF cap 4)
    for i in range(1, 6):
        (repo / "src" / "callers" / f"worker_{i}.py").write_text(
            "from core.fees import shared_log_event\n\n"
            f"def run_worker_{i}() -> None:\n"
            f'    shared_log_event("worker_{i}")\n',
            encoding="utf-8",
        )
    # Test file references calculate_settlement_fee and test_only_helper (is_test = 1 -> excluded)
    (repo / "tests" / "test_core.py").write_text(
        "from core.fees import calculate_settlement_fee, test_only_helper\n\n"
        "def test_settlement_nonnegative():\n"
        f"    # {synth_inv}\n"
        "    assert calculate_settlement_fee(100) >= 0\n"
        "    assert test_only_helper(1) == 2\n",
        encoding="utf-8",
    )

    graph = ArchitecturalIndex(eidos_dir=eidos_dir)
    try:
        graph.sync()
        conn = graph._get_connection()

        # Verify SQLite uses idx_symrefs_symbol_test (O(log N)) rather than full-table SCAN
        plan_rows = conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT DISTINCT sr.referenced_symbol, sr.entity_id
            FROM symbol_references sr
            WHERE sr.is_test = 0
              AND sr.referenced_symbol COLLATE NOCASE IN ('calculate_settlement_fee')
              AND sr.referenced_symbol IN ('calculate_settlement_fee');
            """
        ).fetchall()
        plan_text = " ".join(str(r[-1]) for r in plan_rows)
        assert "idx_symrefs_symbol_test" in plan_text, plan_text

        # Edge-case filtering in _extract_symbol_query_targets (empty, bare file ext, leading dot/::)
        assert _extract_symbol_query_targets(
            conn, ["", "   ", "fees.py", "./fees.py", ".calculate_settlement_fee", "::calculate_settlement_fee"]
        ) == (set(), [])

        # 3. Symbol-scoped blast-radius projection with caller-site evidence & confidence gating
        derived_nodes = execute_k_hop_traversal(conn, "calculate_settlement_fee", max_depth=1, min_confidence="derived")
        by_id = {n["id"]: n for n in derived_nodes}
        assert by_id["CMP-CORE"]["depth"] == 0
        # CNT-APP is an observed depth-1 declared_spec edge (must NOT be downgraded to ast_reference)
        assert by_id["CNT-APP"]["provenance"] == "declared_spec"
        assert by_id["CNT-APP"]["confidence"] == "observed"
        # CMP-BILLING upgraded from coarse ast_import to ast_reference with exact caller evidence & (+1 more)
        assert by_id["CMP-BILLING"]["depth"] == 1
        assert by_id["CMP-BILLING"]["provenance"] == "ast_reference"
        assert by_id["CMP-BILLING"]["confidence"] == "derived"
        assert by_id["CMP-BILLING"]["via_rel_type"] == "references_symbol"
        assert "src/billing/invoice.py:" in by_id["CMP-BILLING"]["evidence"]
        assert "build_invoice -> calculate_settlement_fee (call)" in by_id["CMP-BILLING"]["evidence"]
        assert "(+1 more)" in by_id["CMP-BILLING"]["evidence"]
        # CMP-FACADE recovered at depth 1 even without an ast_import edge
        assert by_id["CMP-FACADE"]["depth"] == 1
        assert by_id["CMP-FACADE"]["provenance"] == "ast_reference"
        assert by_id["CMP-FACADE"]["via_rel_type"] == "references_symbol"
        assert "src/facade/gateway.py:" in by_id["CMP-FACADE"]["evidence"]
        assert "dispatch_payment -> calculate_settlement_fee (call)" in by_id["CMP-FACADE"]["evidence"]
        # Deprecated component is NOT promoted via ast_reference
        assert by_id.get("CMP-ARCHIVED-CALLER", {}).get("provenance") != "ast_reference"
        # Test files are never projected as blast-radius neighbors
        assert "tests" not in by_id

        # Symbol with zero non-test references (test_only_helper) returns cleanly without ast_reference
        no_ref_nodes = execute_k_hop_traversal(conn, "test_only_helper", max_depth=1, min_confidence="derived")
        assert not any(n["provenance"] == "ast_reference" for n in no_ref_nodes)

        # min_confidence="observed" strictly omits ast_reference neighbors
        observed_nodes = execute_k_hop_traversal(
            conn, "calculate_settlement_fee", max_depth=1, min_confidence="observed"
        )
        assert not any(n["provenance"] == "ast_reference" for n in observed_nodes)
        assert "CMP-FACADE" not in {n["id"] for n in observed_nodes}

        # max_depth=0 returns only depth 0 (zero depth-1 ast_reference projection)
        depth0 = execute_k_hop_traversal(conn, "calculate_settlement_fee", max_depth=0, min_confidence="derived")
        assert [n["id"] for n in depth0] == ["CMP-CORE"]

        # max_depth=2 promotes direct callers (e.g. CMP-FACADE via CNT-APP at depth 2) to depth 1 ast_reference
        depth2 = execute_k_hop_traversal(conn, "calculate_settlement_fee", max_depth=2, min_confidence="derived")
        d2_by_id = {n["id"]: n for n in depth2}
        assert d2_by_id["CMP-FACADE"]["depth"] == 1
        assert d2_by_id["CMP-FACADE"]["provenance"] == "ast_reference"

        # Entity-ID and file-path queries must NOT trigger ast_reference symbol projection
        for non_symbol_q in ("CMP-CORE", "src/core/fees.py", "fees.py"):
            non_sym_nodes = execute_k_hop_traversal(conn, non_symbol_q, max_depth=1, min_confidence="derived")
            assert not any(n["provenance"] == "ast_reference" for n in non_sym_nodes), (non_symbol_q, non_sym_nodes)
            assert not any(n["via_rel_type"] == "references_symbol" for n in non_sym_nodes)

        # Qualified symbol query includes BOTH direct parent-ref caller (CMP-PAYROLL) AND import-coupled factory caller
        # (CMP-DI-CALLER, via code_couplings source_entity_id/target_entity_id), while excluding CMP-UNRELATED
        qual_nodes = execute_k_hop_traversal(conn, "FeeEngine.compute_fee", max_depth=1, min_confidence="derived")
        qual_by_id = {n["id"]: n for n in qual_nodes}
        assert qual_by_id["CMP-PAYROLL"]["provenance"] == "ast_reference"
        assert qual_by_id["CMP-PAYROLL"]["via_rel_type"] == "references_symbol"
        assert qual_by_id["CMP-DI-CALLER"]["provenance"] == "ast_reference"
        assert qual_by_id["CMP-DI-CALLER"]["via_rel_type"] == "references_symbol"
        assert "CMP-UNRELATED" not in qual_by_id

        # Container-direct fallback suppressed when owning CMP-* already claims caller
        conn.execute(
            """
            INSERT INTO symbol_references (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test)
            VALUES ('src/billing/invoice.py', 'CNT-APP', 'build_invoice', 'calculate_settlement_fee', 'call', 4, 0);
            """
        )
        conn.commit()
        pref_nodes = execute_k_hop_traversal(conn, "calculate_settlement_fee", max_depth=1, min_confidence="derived")
        pref_by_id = {n["id"]: n for n in pref_nodes}
        assert pref_by_id["CMP-BILLING"]["provenance"] == "ast_reference"
        assert pref_by_id["CNT-APP"]["provenance"] == "declared_spec"

        # Multi-target sequence input projects callers for symbol element
        multi_nodes = execute_k_hop_traversal(
            conn, ["CMP-CORE", "calculate_settlement_fee"], max_depth=1, min_confidence="derived"
        )
        assert {n["id"] for n in multi_nodes if n["provenance"] == "ast_reference"} >= {"CMP-BILLING", "CMP-FACADE"}

        # CLI `eidos index blast-radius <Symbol> --json` forwards raw symbol query end-to-end
        runner = CliRunner()
        cli_res = runner.invoke(
            app,
            [
                "index",
                "blast-radius",
                "calculate_settlement_fee",
                "--depth",
                "1",
                "--min-confidence",
                "derived",
                "--path",
                str(eidos_dir),
                "--json",
            ],
        )
        assert cli_res.exit_code == 0, cli_res.output
        cli_payload = orjson.loads(cli_res.output)
        cli_by_id = {n["id"]: n for n in cli_payload["neighbors"]}
        assert cli_by_id["CMP-BILLING"]["provenance"] == "ast_reference"
        assert cli_by_id["CMP-FACADE"]["provenance"] == "ast_reference"

        # 4. ICF-gated task context boosting (active 1..4 included; deprecated excluded; >= 5 suppressed; is_test=1 excluded)
        cur = conn.cursor()
        hits_fee = _resolve_task_symbol_path_and_ref_hits(cur, "update calculate_settlement_fee rounding")
        assert hits_fee[0] == (
            "CMP-CORE",
            "ast_symbol",
            "Defines symbol 'calculate_settlement_fee' mentioned in task",
        )
        caller_hits = hits_fee[1:]
        assert {cid for cid, _, _ in caller_hits} == {"CMP-BILLING", "CMP-FACADE"}
        assert "CMP-ARCHIVED-CALLER" not in {cid for cid, _, _ in hits_fee}
        assert all(prov == "ast_reference" for _, prov, _ in caller_hits)
        assert all(
            reason == "References symbol 'calculate_settlement_fee' mentioned in task" for _, _, reason in caller_hits
        )
        assert _resolve_task_symbol_and_path_components(cur, "update calculate_settlement_fee rounding") == [
            "CMP-CORE",
            "CMP-BILLING",
            "CMP-FACADE",
        ]

        # Ubiquitous helper with 5 active callers exceeds ICF cap (max_ref_fanout=4) -> only defining component returned
        hits_ubiq = _resolve_task_symbol_path_and_ref_hits(cur, "refactor shared_log_event payload")
        assert hits_ubiq == [
            ("CMP-CORE", "ast_symbol", "Defines symbol 'shared_log_event' mentioned in task"),
        ]

        # Test-only referenced helper -> only defining component returned (is_test=1 references excluded)
        hits_test_only = _resolve_task_symbol_path_and_ref_hits(cur, "fix test_only_helper edge case")
        assert hits_test_only == [
            ("CMP-CORE", "ast_symbol", "Defines symbol 'test_only_helper' mentioned in task"),
        ]

        # Full tiered context slice: deep & guardrails include boosted callers within strict tier budgets
        # Also exercises promoted_from_tail (CMP-BILLING matches FTS tail via "invoice totals ... rounding" AND ast_reference)
        for tier in ("anchor", "guardrails", "deep"):
            sl = build_tiered_context_slice(
                graph,
                task="refactor calculate_settlement_fee invoice totals rounding",
                tier=tier,
                use_semantic=False,
            )
            assert sl.token_estimate <= TIER_TOKEN_BUDGETS[tier], (tier, sl.token_estimate)
            if tier == "deep":
                comp_ids = [c["id"] for c in sl.components]
                assert "CMP-CORE" in comp_ids
                assert "CMP-BILLING" in comp_ids
                assert "CMP-FACADE" in comp_ids
                assert sl.provenance_tags["CMP-FACADE"]["provenance"] == "ast_reference"
                assert sl.provenance_tags["CMP-FACADE"]["confidence"] == "derived"
                assert any(
                    "References symbol 'calculate_settlement_fee' mentioned in task" in r
                    for r in sl.matched_reasons.get("CMP-FACADE", [])
                )

        # --file + --task must NOT boost ast_reference callers into primary_cids (task-only rule)
        file_and_task_sl = build_tiered_context_slice(
            graph,
            files=["src/core/fees.py"],
            task="refactor calculate_settlement_fee",
            tier="deep",
            use_semantic=False,
        )
        assert "CMP-FACADE" not in [c["id"] for c in file_and_task_sl.components]
        assert not any(tag.get("provenance") == "ast_reference" for tag in file_and_task_sl.provenance_tags.values())

        # Explicit entity ID is NEVER displaced from position #0 (even on anchor tier)
        explicit_sl = build_tiered_context_slice(
            graph,
            task="CMP-UNRELATED: review calculate_settlement_fee",
            tier="anchor",
            use_semantic=False,
        )
        assert explicit_sl.components[0]["id"] == "CMP-UNRELATED"
        assert explicit_sl.token_estimate <= TIER_TOKEN_BUDGETS["anchor"]

        # FTS rank #1 is NEVER displaced from position #0 by boosted symbol/caller hits
        fts_first_sl = build_tiered_context_slice(
            graph,
            task="Quantum Telemetry Archive archival pipelines calculate_settlement_fee",
            tier="guardrails",
            use_semantic=False,
        )
        assert fts_first_sl.components[0]["id"] == "CMP-UNRELATED"
        assert fts_first_sl.token_estimate <= TIER_TOKEN_BUDGETS["guardrails"]

        # Graceful fallback on bare DB without symbol_references table
        bare_conn = sqlite3.connect(":memory:")
        try:
            bare_conn.row_factory = sqlite3.Row
            bare_conn.execute("CREATE TABLE entities (id TEXT PRIMARY KEY);")
            bare_conn.execute(
                "CREATE TABLE code_symbols (symbol TEXT, parent_symbol TEXT, kind TEXT, entity_id TEXT, is_test INT);"
            )
            bare_conn.execute("INSERT INTO code_symbols VALUES ('orphan_fn', '', 'function', 'CMP-CORE', 0);")
            assert _resolve_task_symbol_path_and_ref_hits(bare_conn.cursor(), "fix orphan_fn") == [
                ("CMP-CORE", "ast_symbol", "Defines symbol 'orphan_fn' mentioned in task")
            ]
            nodes_map: dict[str, dict] = {}
            _project_symbol_reference_callers(bare_conn, ["orphan_fn"], ["CMP-CORE"], nodes_map)
            assert nodes_map == {}
        finally:
            bare_conn.close()
    finally:
        graph.close()
