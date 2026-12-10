"""Regression tests for v42 Track B bug fixes (Index Sync, Ownership, Traversal, Context, Affected Tests, Hotspots, HTTP Linker, Semantic, FTS)."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path
from typing import Any

import orjson
import pytest

from eidos.core.index.context.models import TieredContextSlice
from eidos.core.index.graph.affected_tests import compute_affected_tests
from eidos.core.index.graph.fts_query import generate_repo_map_from_db
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.hotspots import compute_architectural_hotspots
from eidos.core.index.graph.storage import ensure_cache_schema
from eidos.core.index.graph.traversal import (
    compute_governance_health,
    execute_k_hop_traversal,
    resolve_blast_radius_targets,
    resolve_symbol_or_path_in_db,
)
from eidos.core.index.semantic import model as sem_model
from eidos.core.index.semantic import sync as sem_sync
from eidos.core.index.sync.code_graph import _CodeOwnershipResolver
from eidos.core.index.sync.spec_edges import _validate_contained_spec_path


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _bootstrap_minimal_repo(root: Path) -> Path:
    eidos_dir = root / "eidos"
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


# ---------------------------------------------------------------------------
# Bug 1: Spec ID rename / duplicate-ID resolution preserves code_symbols & symbol_references
# ---------------------------------------------------------------------------


def test_bug_1_duplicate_id_resolution_and_id_swap_preserve_code_symbols(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b1"
    eidos_dir = _bootstrap_minimal_repo(repo)

    _write(
        repo / "src" / "billing.py",
        "def compute_invoice_total(amount: int) -> int:\n"
        "    return apply_tax_rate(amount)\n"
        "\n"
        "def apply_tax_rate(v: int) -> int:\n"
        "    return v + 1\n",
    )
    _write(
        repo / "src" / "shipping.py",
        "def calculate_parcel_fee(weight: int) -> int:\n"
        "    return helper_fee(weight)\n"
        "\n"
        "def helper_fee(w: int) -> int:\n"
        "    return w * 2\n",
    )

    comp_a = _write(
        eidos_dir / "architecture" / "components" / "comp_a.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-DUP\n"
        "title: Duplicate A\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/billing.py\n"
        "---\n"
        "= Duplicate A\n",
    )
    comp_b = _write(
        eidos_dir / "architecture" / "components" / "comp_b.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-DUP\n"
        "title: Duplicate B\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/billing.py\n"
        "---\n"
        "= Duplicate B\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        stats1 = idx.sync()
        assert stats1.duplicate_id_collisions
        conn = idx._get_connection()

        # Trigger A: Resolve duplicate ID by renaming comp_a -> CMP-SHIP (moving to shipping.py);
        # surviving comp_b keeps CMP-DUP on src/billing.py.
        _write(
            comp_a,
            "---\n"
            "type: tech/component\n"
            "id: CMP-SHIP\n"
            "title: Shipping\n"
            "container: CNT-APP\n"
            "domain: DOM-CORE\n"
            "status: active\n"
            "source_path: src/shipping.py\n"
            "---\n"
            "= Shipping\n",
        )
        stats2 = idx.sync()
        assert not stats2.duplicate_id_collisions
        assert idx.is_dirty()[0] is False

        dup_syms = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-DUP' AND file_path = 'src/billing.py' AND kind = 'function';"
            ).fetchall()
        }
        assert {"compute_invoice_total", "apply_tax_rate"} <= dup_syms
        dup_refs = {
            r[0]
            for r in conn.execute(
                "SELECT referenced_symbol FROM symbol_references WHERE entity_id = 'CMP-DUP' AND source_file = 'src/billing.py';"
            ).fetchall()
        }
        assert "apply_tax_rate" in dup_refs

        # Trigger B: Swap IDs + source paths between comp_a and comp_b in a single sync
        _write(
            comp_a,
            "---\n"
            "type: tech/component\n"
            "id: CMP-DUP\n"
            "title: Swapped Billing\n"
            "container: CNT-APP\n"
            "domain: DOM-CORE\n"
            "status: active\n"
            "source_path: src/billing.py\n"
            "---\n"
            "= Swapped Billing\n",
        )
        _write(
            comp_b,
            "---\n"
            "type: tech/component\n"
            "id: CMP-SHIP\n"
            "title: Swapped Shipping\n"
            "container: CNT-APP\n"
            "domain: DOM-CORE\n"
            "status: active\n"
            "source_path: src/shipping.py\n"
            "---\n"
            "= Swapped Shipping\n",
        )
        stats3 = idx.sync()
        assert not stats3.duplicate_id_collisions
        assert idx.is_dirty()[0] is False

        billing_syms = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-DUP' AND file_path = 'src/billing.py' AND kind = 'function';"
            ).fetchall()
        }
        shipping_syms = {
            r[0]
            for r in conn.execute(
                "SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-SHIP' AND file_path = 'src/shipping.py' AND kind = 'function';"
            ).fetchall()
        }
        assert {"compute_invoice_total", "apply_tax_rate"} <= billing_syms
        assert {"calculate_parcel_fee", "helper_fee"} <= shipping_syms
        billing_refs = {
            r[0]
            for r in conn.execute(
                "SELECT referenced_symbol FROM symbol_references WHERE entity_id = 'CMP-DUP' AND source_file = 'src/billing.py';"
            ).fetchall()
        }
        shipping_refs = {
            r[0]
            for r in conn.execute(
                "SELECT referenced_symbol FROM symbol_references WHERE entity_id = 'CMP-SHIP' AND source_file = 'src/shipping.py';"
            ).fetchall()
        }
        assert "apply_tax_rate" in billing_refs
        assert "helper_fee" in shipping_refs
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 2: sync(force=True) runs wipe + rebuild inside ONE atomic transaction
# ---------------------------------------------------------------------------


def test_bug_2_force_sync_atomic_wal_isolation_and_strict_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo_b2"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "core.py", "def run_core() -> int:\n    return 1\n")
    _write(
        eidos_dir / "architecture" / "components" / "core.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE\n"
        "title: Core\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/core.py\n"
        "---\n"
        "= Core\n",
    )

    db_path = eidos_dir / ".cache" / "index.db"
    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        pre_entities = conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
        pre_symbols = conn.execute("SELECT COUNT(*) FROM code_symbols;").fetchone()[0]
        assert pre_entities >= 4
        assert pre_symbols >= 1

        # 1. WAL reader isolation during force=True rebuild (observed inside is_dirty right after DELETE FROM)
        reader_counts: list[int] = []
        orig_is_dirty = idx.is_dirty

        def _spy_is_dirty() -> tuple[bool, list[Path], list[Path]]:
            ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                cnt = ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
                reader_counts.append(int(cnt))
            finally:
                ro.close()
            return orig_is_dirty()

        monkeypatch.setattr(idx, "is_dirty", _spy_is_dirty)
        idx.sync(force=True)
        monkeypatch.setattr(idx, "is_dirty", orig_is_dirty)
        assert reader_counts == [pre_entities], f"WAL reader saw empty/partial DB mid-force-sync: {reader_counts}"

        # 2. strict=True duplicate ID error rolls back ALL 13 DELETE FROM statements cleanly
        _write(
            eidos_dir / "architecture" / "components" / "core_dup.adoc",
            "---\n"
            "type: tech/component\n"
            "id: CMP-CORE\n"
            "title: Duplicate Core\n"
            "container: CNT-APP\n"
            "domain: DOM-CORE\n"
            "status: active\n"
            "source_path: src/core.py\n"
            "---\n"
            "= Duplicate Core\n",
        )
        with pytest.raises(ValueError, match="Duplicate entity ID 'CMP-CORE'"):
            idx.sync(force=True, strict=True)

        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == pre_entities
        assert conn.execute("SELECT COUNT(*) FROM code_symbols;").fetchone()[0] == pre_symbols
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 3: Unvalidated test_binding / source_path containment & no dirty loop
# ---------------------------------------------------------------------------


def test_bug_3_spec_path_containment_placeholders_exclusions_and_bracketed_routes(tmp_path: Path) -> None:
    outside_file = _write(tmp_path / "outside_secret.py", "SECRET_TOKEN = 'leaked_secret_xyz'\n")
    repo = tmp_path / "repo_b3"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(
        eidos_dir / "eidos.yaml",
        "workspace:\n  exclude:\n    - generated/**\n  tests:\n    exclude:\n      - tests/excluded_test.py\n",
    )
    _write(repo / "src" / "valid.py", "def valid_fn() -> int:\n    return 42\n")
    _write(repo / "src" / "app" / "[locale]" / "page.tsx", "export function LocalePage() { return null; }\n")
    _write(repo / "generated" / "gen.py", "def generated_fn() -> None:\n    pass\n")
    inv_valid = _inv("VALID-001")
    inv_excl = _inv("EXCL-001")
    inv_leak = _inv("LEAK-001")
    inv_tbd = _inv("TBD-001")
    inv_na = _inv("NA-001")
    inv_none = _inv("NONE-001")
    _write(repo / "tests" / "test_valid.py", f"def test_ok():\n    # {inv_valid}\n    assert True\n")
    _write(repo / "tests" / "excluded_test.py", f"def test_excl():\n    # {inv_excl}\n    assert True\n")

    _write(
        eidos_dir / "architecture" / "components" / "evil.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-EVIL\n"
        "title: Evil Paths\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path:\n"
        "  - ../outside_secret.py\n"
        f"  - {outside_file.as_posix()}\n"
        "  - TBD\n"
        "  - N/A\n"
        "  - None\n"
        "  - generated/gen.py\n"
        "  - ./src/valid.py\n"
        "  - src/app/[locale]/page.tsx\n"
        "invariants:\n"
        f"  - id: {inv_leak}\n"
        "    rule: Escape binding\n"
        "    test_binding: ../outside_secret.py::test_leak\n"
        f"  - id: {inv_tbd}\n"
        "    rule: Placeholder TBD\n"
        "    test_binding: TBD\n"
        f"  - id: {inv_na}\n"
        "    rule: Placeholder NA\n"
        "    test_binding: N/A\n"
        f"  - id: {inv_none}\n"
        "    rule: Placeholder None\n"
        "    test_binding: None\n"
        f"  - id: {inv_excl}\n"
        "    rule: Excluded test\n"
        "    test_binding: tests/excluded_test.py::test_excl\n"
        f"  - id: {inv_valid}\n"
        "    rule: Valid test\n"
        "    test_binding: ./tests/test_valid.py::test_ok\n"
        "---\n"
        "= Evil Paths\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "evil_ctr.adoc",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-EVIL\n"
        "title: Evil Contract\n"
        "container: CNT-APP\n"
        "protocol: openapi\n"
        "status: active\n"
        "specification_file: ../outside_secret.py\n"
        "---\n"
        "= Evil Contract\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        sm_symbols = {r[0] for r in conn.execute("SELECT symbol FROM symbol_mappings;").fetchall()}
        assert not any("outside_secret" in s for s in sm_symbols)
        assert not ({"TBD", "N/A", "None", "generated/gen.py", "tests/excluded_test.py"} & sm_symbols)
        assert "src/valid.py" in sm_symbols
        assert "src/app/[locale]/page.tsx" in sm_symbols
        assert "tests/test_valid.py" in sm_symbols

        indexed_paths = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert not any("outside_secret" in p for p in indexed_paths)
        assert "generated/gen.py" not in indexed_paths
        assert "tests/excluded_test.py" not in indexed_paths
        assert "src/app/[locale]/page.tsx" in indexed_paths

        # Immediately clean (no infinite dirty loop)
        assert idx.is_dirty() == (False, [], [])

        # Defense-in-depth: even if a legacy DB already holds an escaping literal symbol_mapping row,
        # check_index_dirty and reconcile_code_ownership still reject it cleanly without dirty loops.
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings VALUES ('../outside_secret.py', 'CMP-EVIL', 'source_path');"
            )
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings VALUES (?, 'CMP-EVIL', 'test_binding');",
                (outside_file.as_posix(),),
            )
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 4: Deleting a spec does not resurrect newly excluded / nested-subproject code
# ---------------------------------------------------------------------------


def test_bug_4_deleting_spec_does_not_resurrect_excluded_or_nested_code(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b4"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "ephemeral.py", "def ephemeral_token_xyz() -> int:\n    return 7\n")
    _write(repo / "subproj" / "mod.py", "def nested_sub_token_abc() -> int:\n    return 9\n")

    spec_eph = _write(
        eidos_dir / "architecture" / "components" / "ephemeral.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-EPH\n"
        "title: Ephemeral\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path:\n"
        "  - src/ephemeral.py\n"
        "  - subproj/mod.py\n"
        "---\n"
        "= Ephemeral\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        indexed_before = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert {"src/ephemeral.py", "subproj/mod.py"} <= indexed_before

        # Simultaneously delete spec_eph, exclude src/ephemeral.py, and turn subproj/ into a nested subproject
        spec_eph.unlink()
        _write(eidos_dir / "eidos.yaml", "workspace:\n  exclude:\n    - src/ephemeral.py\n")
        _write(
            repo / "subproj" / "eidos" / "system.adoc",
            "---\ntype: product/system\nid: SYS-SUB\ntitle: Nested\nstatus: active\n---\n= Nested\n",
        )

        idx.sync()
        indexed_after = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        fts_after = {r[0] for r in conn.execute("SELECT rel_path FROM file_tokens_fts;").fetchall()}
        assert "src/ephemeral.py" not in indexed_after
        assert "subproj/mod.py" not in indexed_after
        assert "src/ephemeral.py" not in fts_after
        assert "subproj/mod.py" not in fts_after
        assert idx.is_dirty()[0] is False
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 5: Active components/containers beat deprecated/retired components
# ---------------------------------------------------------------------------


def test_bug_5_active_ownership_beats_deprecated_and_retired_components(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b5"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "api" / "handler.py", "def handle() -> None:\n    pass\n")
    _write(repo / "src" / "core" / "engine.py", "def run_engine() -> None:\n    pass\n")
    _write(repo / "legacy" / "old.py", "def old_fn() -> None:\n    pass\n")

    _write(
        eidos_dir / "architecture" / "containers" / "api.adoc",
        "---\n"
        "type: tech/container\n"
        "id: CNT-API\n"
        "title: Active API Container\n"
        "container_type: service\n"
        "runtime: python\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/api\n"
        "---\n"
        "= Active API Container\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "old_handler.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-OLD-HANDLER\n"
        "title: Deprecated Handler\n"
        "container: CNT-API\n"
        "domain: DOM-CORE\n"
        "status: deprecated\n"
        "source_path: src/api/handler.py\n"
        "---\n"
        "= Deprecated Handler\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "retired_engine.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-RET-ENGINE\n"
        "title: Retired Engine\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: retired\n"
        "source_path: src/core/engine.py\n"
        "---\n"
        "= Retired Engine\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "active_engine.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-ACTIVE-ENGINE\n"
        "title: Active Engine\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/core/**\n"
        "---\n"
        "= Active Engine\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "legacy_only.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-LEGACY-ONLY\n"
        "title: Legacy Only\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: retired\n"
        "source_path: legacy/old.py\n"
        "---\n"
        "= Legacy Only\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        resolver = _CodeOwnershipResolver(idx._get_connection())

        # Active container beats deprecated component literal source_path
        assert resolver.resolve("src/api/handler.py") == "CNT-API"
        assert resolver.owners("src/api/handler.py") == ["CNT-API"]

        # Active component glob beats retired component literal source_path
        assert resolver.resolve("src/core/engine.py") == "CMP-ACTIVE-ENGINE"
        assert resolver.owners("src/core/engine.py") == ["CMP-ACTIVE-ENGINE"]

        # Fallback to inactive component when no active entity owns the path
        assert resolver.resolve("legacy/old.py") == "CMP-LEGACY-ONLY"
        assert resolver.owners("legacy/old.py") == ["CMP-LEGACY-ONLY"]
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 6: resolve_symbol_or_path_in_db avoids false repo-relative suffix matches
# ---------------------------------------------------------------------------


def test_bug_6_resolve_symbol_or_path_no_unrelated_suffix_match(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b6"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "index.ts", "export const rootEntry = 1;\n")
    _write(repo / "packages" / "ui" / "src" / "index.ts", "export const uiEntry = 2;\n")
    _write(eidos_dir / "contracts" / "api.yaml", "openapi: 3.1.0\npaths: {}\n")

    _write(
        eidos_dir / "architecture" / "components" / "root_entry.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-ROOT\n"
        "title: Root Entry\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/index.ts\n"
        "---\n"
        "= Root Entry\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "ui.adoc",
        "---\n"
        "type: tech/container\n"
        "id: CNT-UI\n"
        "title: UI Package\n"
        "container_type: library\n"
        "runtime: typescript\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: packages/ui\n"
        "---\n"
        "= UI Package\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "api_ctr.adoc",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-API\n"
        "title: API Spec\n"
        "container: CNT-APP\n"
        "protocol: openapi\n"
        "status: active\n"
        "specification_file: contracts/api.yaml\n"
        "---\n"
        "= API Spec\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()

        ui_hits = [m["entity_id"] for m in idx.resolve_symbol_or_path("packages/ui/src/index.ts")]
        assert "CNT-UI" in ui_hits
        assert "CMP-ROOT" not in ui_hits
        assert idx.resolve_blast_radius_targets("packages/ui/src/index.ts") == ["CNT-UI"]

        assert idx.resolve_symbol_or_path("unowned/pkg/src/index.ts") == []

        # Exact relative & absolute in-repo path still resolve to CMP-ROOT
        assert "CMP-ROOT" in [m["entity_id"] for m in idx.resolve_symbol_or_path("src/index.ts")]
        assert "CMP-ROOT" in [m["entity_id"] for m in idx.resolve_symbol_or_path(str(repo / "src" / "index.ts"))]

        # eidos/ prefix equivalence still works for specification_file, without false directory suffix matching
        assert "CTR-API" in [m["entity_id"] for m in idx.resolve_symbol_or_path("eidos/contracts/api.yaml")]
        assert idx.resolve_symbol_or_path("other/contracts/api.yaml") == []
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 7: Namespaced PHP FQCNs match bare-leaf symbol_references & task tokens
# ---------------------------------------------------------------------------


def test_bug_7_php_fqcn_matches_across_affected_tests_hotspots_traversal_and_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b7"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(
        repo / "composer.json",
        '{"autoload": {"psr-4": {"App\\\\": "src/"}}}\n',
    )
    _write(
        repo / "src" / "Billing" / "InvoiceLedgerService.php",
        "<?php\n"
        "namespace App\\Billing;\n"
        "class InvoiceLedgerService {\n"
        "    public function settleInvoice(int $id): int {\n"
        "        return $id;\n"
        "    }\n"
        "}\n",
    )
    _write(
        repo / "src" / "Checkout" / "CheckoutHandler.php",
        "<?php\n"
        "namespace App\\Checkout;\n"
        "use App\\Billing\\InvoiceLedgerService;\n"
        "class CheckoutHandler {\n"
        "    public function run(int $id): int {\n"
        "        $svc = new InvoiceLedgerService();\n"
        "        return $svc->settleInvoice($id);\n"
        "    }\n"
        "}\n",
    )
    # Test file references unique toplevel PHP class by bare leaf name without explicit import
    _write(
        repo / "tests" / "BillingRefTest.php",
        "<?php\nfunction test_invoice_ledger_ref() {\n    $svc = new InvoiceLedgerService();\n    return $svc;\n}\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "billing.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: Billing Service\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/Billing/InvoiceLedgerService.php\n"
        "---\n"
        "= Billing Service\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "checkout.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-CHECKOUT\n"
        "title: Checkout Handler\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/Checkout/CheckoutHandler.php\n"
        "---\n"
        "= Checkout Handler\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # 1. affected_tests finds PHP test referencing bare InvoiceLedgerService
        affected = compute_affected_tests(conn, repo, eidos_dir, ["src/Billing/InvoiceLedgerService.php"])
        assert any(rec["file"] == "tests/BillingRefTest.php" for rec in affected), affected

        # 2. hotspots counts ast_import-scoped PHP references against FQCN symbol
        hs_map = {h["entity_id"]: h for h in compute_architectural_hotspots(conn, repo, eidos_dir, limit=10)}
        assert hs_map["CMP-BILLING"]["incoming_ref_count"] >= 1, hs_map["CMP-BILLING"]

        # 3. traversal blast radius resolves PHP FQCN class and method callers even without import edge
        with conn:
            conn.execute("DELETE FROM edges WHERE provenance = 'ast_import';")
            conn.execute("DELETE FROM code_couplings;")
        nbrs_method = execute_k_hop_traversal(
            conn, "App\\Billing\\InvoiceLedgerService::settleInvoice", max_depth=1, min_confidence="derived"
        )
        assert any(n["id"] == "CMP-CHECKOUT" and n["provenance"] == "ast_reference" for n in nbrs_method), nbrs_method
        nbrs_class = execute_k_hop_traversal(
            conn, "App\\Billing\\InvoiceLedgerService", max_depth=1, min_confidence="derived"
        )
        assert any(n["id"] == "CMP-CHECKOUT" and n["provenance"] == "ast_reference" for n in nbrs_class), nbrs_class

        # 4. context task resolution matches both bare leaf and FQCN task tokens
        ctx_leaf = idx.get_tiered_context_slice(
            task="Update InvoiceLedgerService calculation", tier="guardrails", use_semantic=False
        )
        leaf_cids = {c["id"] for c in ctx_leaf.components}
        assert "CMP-BILLING" in leaf_cids
        assert "CMP-CHECKOUT" in leaf_cids

        ctx_fqcn = idx.get_tiered_context_slice(
            task="Update App\\Billing\\InvoiceLedgerService.", tier="guardrails", use_semantic=False
        )
        fqcn_cids = {c["id"] for c in ctx_fqcn.components}
        assert "CMP-BILLING" in fqcn_cids
        assert "CMP-CHECKOUT" in fqcn_cids
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 8: TieredContextSlice incremental budget cache never over-evicts
# ---------------------------------------------------------------------------


def test_bug_8_tiered_context_slice_budget_cache_is_sound_upper_bound() -> None:
    def _make_slice() -> TieredContextSlice:
        caps = [
            {
                "id": f"CAP-{i}",
                "title": f"Capability {i} — Unicode dash title",
                "domain": "DOM-CORE",
                "status": "active",
                "file_path": f"eidos/domains/core/capabilities/cap_{i}.adoc",
                "business": {"personas": [f"PER-{i}A", f"PER-{i}B"], "policies": [f"POL-{i}"]},
                "experience": {"screens": [f"SCR-{i}"], "flows": [f"FLOW-{i}"]},
                "technical": {
                    "invariants": [
                        {"id": _inv(f"CAP-{i}-{j}"), "rule": f"Rule {j} — must preserve invariant — strict"}
                        for j in range(4)
                    ]
                },
            }
            for i in range(6)
        ]
        comps = [
            {
                "id": f"CMP-{i}",
                "title": f"Component {i} — service",
                "type": "tech/component",
                "container": "CNT-APP",
                "source_path": [f"src/comp_{i}/a.py", f"src/comp_{i}/b.py", f"src/comp_{i}/c.py"],
                "file_path": f"eidos/architecture/components/comp_{i}.adoc",
                "design": [{"id": f"DS-{i}", "title": f"Design System {i} — tokens"}],
                "contracts": {"provides": [f"CTR-P-{i}"], "consumes": [f"CTR-C-{i}"]},
                "invariants": [{"id": _inv(f"C-{i}"), "rule": f"Component {i} invariant — UTF-8 check"}],
            }
            for i in range(5)
        ]
        return TieredContextSlice(
            query={"task": "budget soundness"},
            tier="guardrails",
            components=comps,
            capabilities=caps,
            invariants=[
                {
                    "id": _inv(f"TOP-{i}"),
                    "rule": f"Top invariant {i} — ensures UTF-8 byte accounting works cleanly",
                    "test_binding": f"tests/test_inv_{i}.py::test_rule_{i}",
                    "source_id": "CMP-0",
                    "has_test_coverage": True,
                }
                for i in range(4)
            ],
            matched_reasons={f"CAP-{i}": [f"Matched capability CAP-{i} — reason"] for i in range(6)},
            provenance_tags={
                f"CMP-{i}": {"provenance": "declared_spec", "confidence": "observed", "evidence": f"src/comp_{i}/a.py"}
                for i in range(5)
            },
        )

    # 1. Verify lower-bound invariant across every _pop_item (both normal and _compact_decisions=True)
    for compact_dec in (False, True):
        sl = _make_slice()
        sl._compact_decisions = compact_dec
        sl._exceeds_budget(10)  # seed _json_char_lb
        for lst in (sl.capabilities, sl.invariants, sl.components):
            while len(lst) > 1:
                sl._pop_item(lst)
                lb = sl.__dict__.get("_json_char_lb", 0)
                if lb > 0:
                    actual_json_len = len(orjson.dumps(sl.to_dict(), option=orjson.OPT_INDENT_2)) + 24
                    assert lb <= actual_json_len, (
                        f"Lower bound violated (compact_decisions={compact_dec}): lb={lb} > actual={actual_json_len}"
                    )

    # 2. Verify _enforce_token_budget produces identical retention to uncached budget enforcement
    cached_slice = _make_slice()
    cached_slice._enforce_token_budget({"CMP-0"}, tier_budgets={"guardrails": 650})

    uncached_slice = _make_slice()
    orig_pop = uncached_slice._pop_item

    def _pop_and_invalidate(lst: list[dict[str, Any]], idx: int = -1) -> None:
        orig_pop(lst, idx)
        uncached_slice._invalidate_budget_cache()

    uncached_slice._pop_item = _pop_and_invalidate  # type: ignore[method-assign]
    uncached_slice._enforce_token_budget({"CMP-0"}, tier_budgets={"guardrails": 650})

    assert [c["id"] for c in cached_slice.capabilities] == [c["id"] for c in uncached_slice.capabilities]
    assert [c["id"] for c in cached_slice.components] == [c["id"] for c in uncached_slice.components]
    assert [i["id"] for i in cached_slice.invariants] == [i["id"] for i in uncached_slice.invariants]


# ---------------------------------------------------------------------------
# Bug 9: compute_affected_tests includes all co-located component owners
# ---------------------------------------------------------------------------


def test_bug_9_affected_tests_covers_colocated_owners_tiers_1_3_4(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b9"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "shared_gate.py", "def gate_check() -> bool:\n    return True\n")
    _write(
        repo / "src" / "downstream.py",
        "from src.shared_gate import gate_check\ndef run_down():\n    return gate_check()\n",
    )
    _write(repo / "src" / "shared_sib.py", "def sib_helper() -> bool:\n    return True\n")
    inv_auth = _inv("COLOC-AUTH")
    inv_audit = _inv("COLOC-AUDIT")
    inv_down = _inv("COLOC-DOWN")
    inv_sib_a = _inv("SIB-A")
    inv_sib_b = _inv("SIB-B")
    _write(repo / "tests" / "test_auth.py", f"def test_auth_inv():\n    # {inv_auth}\n    assert True\n")
    _write(repo / "tests" / "test_audit.py", f"def test_audit_inv():\n    # {inv_audit}\n    assert True\n")
    _write(repo / "tests" / "test_down.py", f"def test_down_inv():\n    # {inv_down}\n    assert True\n")
    _write(repo / "tests" / "test_sib_a.py", f"def test_sib_a():\n    # {inv_sib_a}\n    assert True\n")
    _write(repo / "tests" / "test_sib_b.py", f"def test_sib_b():\n    # {inv_sib_b}\n    assert True\n")

    for cid, sp, inv_id, tb in (
        ("CMP-AUTH", "src/shared_gate.py", inv_auth, "tests/test_auth.py::test_auth_inv"),
        ("CMP-AUDIT", "src/shared_gate.py", inv_audit, "tests/test_audit.py::test_audit_inv"),
        ("CMP-DOWN", "src/downstream.py", inv_down, "tests/test_down.py::test_down_inv"),
        ("CMP-SIB-A", "src/shared_sib.py", inv_sib_a, "tests/test_sib_a.py::test_sib_a"),
        ("CMP-SIB-B", "src/shared_sib.py", inv_sib_b, "tests/test_sib_b.py::test_sib_b"),
    ):
        _write(
            eidos_dir / "architecture" / "components" / f"{cid.lower()}.adoc",
            "---\n"
            "type: tech/component\n"
            f"id: {cid}\n"
            f"title: {cid}\n"
            "container: CNT-APP\n"
            "domain: DOM-CORE\n"
            "status: active\n"
            f"source_path: {sp}\n"
            "invariants:\n"
            f"  - id: {inv_id}\n"
            f"    rule: Rule for {cid}\n"
            f"    test_binding: {tb}\n"
            "---\n"
            f"= {cid}\n",
        )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        # Wire CMP-DOWN explicitly downstream of secondary co-located owner CMP-AUDIT + co-change pair for shared_sib.py
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO edges (source_id, target_id, rel_type, provenance, evidence) "
                "VALUES ('CMP-DOWN', 'CMP-AUDIT', 'consumes_api', 'ast_import', 'src/downstream.py:1');"
            )
            conn.execute(
                "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES "
                "('status', 'ok'), ('total_weighted_commits', '100.0');"
            )
            conn.execute(
                "INSERT OR REPLACE INTO git_file_commits (file_path, commit_count, weighted_commits, last_commit_ts) VALUES "
                "('src/shared_gate.py', 5, 5.0, 1700000000), ('src/shared_sib.py', 5, 5.0, 1700000000);"
            )
            conn.execute(
                "INSERT OR REPLACE INTO git_cochange_pairs (file_a, file_b, cochange_count, weighted_score, last_commit_ts) "
                "VALUES ('src/shared_gate.py', 'src/shared_sib.py', 5, 4.5, 1700000000);"
            )

        affected = compute_affected_tests(conn, repo, eidos_dir, ["src/shared_gate.py"], include_cochange=True)
        targets_by_tier = {rec["target"]: rec["tier"] for rec in affected}
        assert targets_by_tier.get("tests/test_auth.py::test_auth_inv") == "direct_invariant"
        assert targets_by_tier.get("tests/test_audit.py::test_audit_inv") == "direct_invariant"
        assert targets_by_tier.get("tests/test_down.py::test_down_inv") == "downstream_invariant"
        assert targets_by_tier.get("tests/test_sib_a.py::test_sib_a") == "git_cochange_sibling_tests"
        assert targets_by_tier.get("tests/test_sib_b.py::test_sib_b") == "git_cochange_sibling_tests"
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 10: spec_edges resolves relative paths from source_file_path
# ---------------------------------------------------------------------------


def test_bug_10_spec_edges_resolves_relative_refs_using_source_file_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b10"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(
        eidos_dir / "design" / "web" / "system.adoc",
        "---\ntype: design/system\nid: DS-WEB\ntitle: Web Design System\nstatus: active\n---\n= Web Design System\n",
    )
    _write(
        eidos_dir / "design" / "web" / "client.adoc",
        "---\n"
        "type: design/client\n"
        "id: CLT-WEB\n"
        "title: Web Client\n"
        "container: CNT-APP\n"
        "design_system: ./system.adoc\n"
        "status: active\n"
        "---\n"
        "= Web Client\n",
    )
    _write(
        eidos_dir / "domains" / "auth" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-AUTH\ntitle: Auth Domain\nstatus: active\n---\n= Auth Domain\n",
    )
    _write(
        eidos_dir / "domains" / "billing" / "domain.adoc",
        "---\ntype: product/domain\nid: DOM-BILLING\ntitle: Billing Domain\nstatus: active\n---\n= Billing Domain\n",
    )
    _write(
        eidos_dir / "domains" / "billing" / "capabilities" / "invoicing.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-INV\n"
        "title: Invoicing\n"
        "domain: ../domain.adoc\n"
        "status: active\n"
        "---\n"
        "= Invoicing\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        edges = {
            (r[0], r[1], r[2]) for r in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall()
        }
        assert ("CLT-WEB", "DS-WEB", "styled_by") in edges
        assert ("CLT-WEB", "SYS-TEST", "styled_by") not in edges
        assert ("CAP-INV", "DOM-BILLING", "realizes") in edges
        assert ("CAP-INV", "DOM-AUTH", "realizes") not in edges
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 11: http_linker parses all rows in 2-column rest_http tables & skips inactive contracts
# ---------------------------------------------------------------------------


def test_bug_11_http_linker_2col_rest_http_tables_and_inactive_contracts(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b11"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(
        eidos_dir / "architecture" / "containers" / "web.adoc",
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web Frontend\n"
        "container_type: webapp\n"
        "runtime: typescript\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: web\n"
        "---\n"
        "= Web Frontend\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "orders_http.adoc",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-ORDERS\n"
        "title: Orders REST API\n"
        "container: CNT-APP\n"
        "protocol: rest_http\n"
        "status: active\n"
        "---\n"
        "= Orders REST API\n\n"
        "|===\n"
        "| Method | Endpoint\n\n"
        "| GET | `/api/v1/orders`\n"
        "| POST | `/api/v1/orders`\n"
        "| PUT | `/api/v1/orders/{id}`\n"
        "| DELETE | `/api/v1/orders/{id}`\n"
        "|===\n",
    )
    _write(
        eidos_dir / "architecture" / "contracts" / "legacy_retired.adoc",
        "---\n"
        "type: tech/contract\n"
        "id: CTR-RETIRED\n"
        "title: Retired Legacy API\n"
        "container: CNT-APP\n"
        "protocol: rest_http\n"
        "status: retired\n"
        "---\n"
        "= Retired Legacy API\n\n"
        "|===\n"
        "| Method | Endpoint\n\n"
        "| GET | `/api/v1/legacy`\n"
        "| POST | `/api/v1/orders`\n"
        "|===\n",
    )
    _write(
        repo / "web" / "client.ts",
        "export async function callAll(id: string) {\n"
        "  await fetch('/api/v1/orders', { method: 'GET' });\n"
        "  await fetch('/api/v1/orders', { method: 'POST' });\n"
        "  await fetch(`/api/v1/orders/${id}`, { method: 'PUT' });\n"
        "  await fetch(`/api/v1/orders/${id}`, { method: 'DELETE' });\n"
        "  await fetch('/api/v1/legacy', { method: 'GET' });\n"
        "}\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # Verify all 4 2-column routes extracted from CTR-ORDERS (including 2nd and 4th rows)
        from eidos.core.index.http.linker import _extract_contract_http_routes

        routes = _extract_contract_http_routes(conn, repo)
        for verb, path in (
            ("GET", "/api/v1/orders"),
            ("POST", "/api/v1/orders"),
            ("PUT", "/api/v1/orders/{*}"),
            ("DELETE", "/api/v1/orders/{*}"),
        ):
            ctr_ids = [entry[0] for entry in routes.get((verb, path), ())]
            assert "CTR-ORDERS" in ctr_ids, f"Missing 2-column route {(verb, path)}: {routes}"
            assert "CTR-RETIRED" not in ctr_ids
        assert ("GET", "/api/v1/legacy") not in routes

        http_edges = {
            (r[0], r[1], r[2])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE provenance = 'ast_http';"
            ).fetchall()
        }
        assert ("CNT-WEB", "CTR-ORDERS", "consumes") in http_edges
        assert ("CNT-WEB", "CTR-RETIRED", "consumes") not in http_edges
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 12: build_tiered_context_slice resolves slashed tokens.manifest paths
# ---------------------------------------------------------------------------


def test_bug_12_context_slice_resolves_slashed_tokens_manifest_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b12"
    eidos_dir = _bootstrap_minimal_repo(repo)
    valid_tokens = '{"color": {"brand": {"$type": "color", "$value": "#112233"}}}\n'
    _write(eidos_dir / "design" / "web" / "tokens.json", valid_tokens)
    _write(eidos_dir / "design" / "mobile" / "tokens" / "core.json", valid_tokens)
    _write(eidos_dir / "design" / "brand.json", valid_tokens)
    _write(repo / "shared" / "theme.json", valid_tokens)

    for ds_id, fp, manifest in (
        ("DS-DOT", eidos_dir / "design" / "web" / "system.adoc", "./tokens.json"),
        ("DS-SUB", eidos_dir / "design" / "mobile" / "system.adoc", "tokens/core.json"),
        ("DS-EIDOS", eidos_dir / "design" / "desktop" / "system.adoc", "design/brand.json"),
        ("DS-REPO", eidos_dir / "design" / "cli" / "system.adoc", "shared/theme.json"),
    ):
        _write(
            fp,
            "---\n"
            "type: design/system\n"
            f"id: {ds_id}\n"
            f"title: {ds_id}\n"
            "status: active\n"
            "tokens:\n"
            f"  manifest: {manifest}\n"
            "---\n"
            f"= {ds_id}\n",
        )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        for rel_json, expected_ds in (
            ("eidos/design/web/tokens.json", "DS-DOT"),
            ("eidos/design/mobile/tokens/core.json", "DS-SUB"),
            ("eidos/design/brand.json", "DS-EIDOS"),
            ("shared/theme.json", "DS-REPO"),
        ):
            sl = idx.get_tiered_context_slice(files=[rel_json], tier="guardrails", use_semantic=False)
            assert expected_ds in sl.matched_reasons, (
                f"Expected {expected_ds} for manifest {rel_json}, got reasons={sl.matched_reasons}"
            )
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 13: workspace.tests.exclude under tests/ keeps index clean & never re-indexes as code/source
# ---------------------------------------------------------------------------


def test_bug_13_workspace_tests_exclude_under_tests_dir_stays_clean(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b13"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "app.py", "def app_main() -> int:\n    return 1\n")
    _write(repo / "tests" / "test_app.py", "def test_app_ok():\n    assert True\n")
    _write(repo / "tests" / "fixtures" / "helper.py", "def fixture_helper():\n    return 99\n")

    # Phase 1: sync with tests.exclude already active
    _write(
        eidos_dir / "eidos.yaml",
        "workspace:\n  tests:\n    exclude:\n      - tests/fixtures/**\n",
    )
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        rows = dict(conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall())
        assert rows.get("tests/test_app.py") == "code/test"
        assert "tests/fixtures/helper.py" not in rows
        assert idx.is_dirty() == (False, [], [])

        # Subsequent read must NOT resurrect tests/fixtures/helper.py as code/source
        idx._last_synced_check = 0.0
        idx.find_symbol("app_main")
        rows_after_read = dict(conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall())
        assert "tests/fixtures/helper.py" not in rows_after_read

        # Phase 2: remove exclude -> indexed as code/test -> re-add exclude -> cleanly pruned and stays clean
        _write(eidos_dir / "eidos.yaml", "workspace:\n  tests:\n    exclude: []\n")
        idx.sync()
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'tests/fixtures/helper.py';").fetchone()[
                0
            ]
            == "code/test"
        )

        _write(
            eidos_dir / "eidos.yaml",
            "workspace:\n  tests:\n    exclude:\n      - tests/fixtures/**\n",
        )
        idx.sync()
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'tests/fixtures/helper.py';").fetchone()
            is None
        )
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 14: Governance health ignores TBD/None; hotspots ignores deprecated entity invariants
# ---------------------------------------------------------------------------


def test_bug_14_health_placeholders_and_hotspots_deprecated_entity_invariants(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b14"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "active_svc.py", "def active_op() -> int:\n    return 1\n")
    inv_cmp_old = _inv("CMP-OLD")
    inv_cnt_old = _inv("CNT-OLD")
    inv_pol_old = _inv("POL-OLD")
    inv_ph_tbd = _inv("PH-TBD")
    inv_ph_none = _inv("PH-NONE")
    inv_ph_na = _inv("PH-NA")
    _write(
        repo / "tests" / "test_shared.py",
        "from src.active_svc import active_op\n"
        "def test_shared():\n"
        f"    # {inv_pol_old} {inv_cmp_old} {inv_cnt_old}\n"
        "    assert active_op() == 1\n",
    )

    _write(
        eidos_dir / "architecture" / "components" / "active_svc.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-ACTIVE\n"
        "title: Active Service\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path: src/active_svc.py\n"
        "---\n"
        "= Active Service\n",
    )
    _write(
        eidos_dir / "architecture" / "components" / "retired_svc.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-OLD\n"
        "title: Retired Service\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: retired\n"
        "invariants:\n"
        f"  - id: {inv_cmp_old}\n"
        "    rule: Retired component invariant\n"
        "    test_binding: tests/test_shared.py::test_shared\n"
        "---\n"
        "= Retired Service\n",
    )
    _write(
        eidos_dir / "architecture" / "containers" / "old_cnt.adoc",
        "---\n"
        "type: tech/container\n"
        "id: CNT-OLD\n"
        "title: Deprecated Container\n"
        "container_type: service\n"
        "runtime: python\n"
        "domain: DOM-CORE\n"
        "status: deprecated\n"
        "invariants:\n"
        f"  - id: {inv_cnt_old}\n"
        "    rule: Deprecated container invariant\n"
        "    test_binding: tests/test_shared.py::test_shared\n"
        "---\n"
        "= Deprecated Container\n",
    )
    _write(
        eidos_dir / "policies" / "old_pol.adoc",
        "---\n"
        "type: product/policy\n"
        "id: POL-OLD\n"
        "title: Deprecated Policy\n"
        "category: security\n"
        "severity: high\n"
        "status: deprecated\n"
        "invariants:\n"
        f"  - id: {inv_pol_old}\n"
        "    rule: Deprecated policy invariant\n"
        "    test_binding: tests/test_shared.py::test_shared\n"
        "---\n"
        "= Deprecated Policy\n",
    )
    _write(
        eidos_dir / "domains" / "core" / "capabilities" / "cap_placeholders.adoc",
        "---\n"
        "type: product/capability\n"
        "id: CAP-PLACEHOLDERS\n"
        "title: Placeholder Bindings\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  invariants:\n"
        f"    - id: {inv_ph_tbd}\n"
        "      rule: TBD rule\n"
        "      test_binding: TBD\n"
        f"    - id: {inv_ph_none}\n"
        "      rule: None rule\n"
        "      test_binding: None\n"
        f"    - id: {inv_ph_na}\n"
        "      rule: N/A rule\n"
        "      test_binding: N/A\n"
        "---\n"
        "= Placeholder Bindings\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        health = compute_governance_health(conn, repo, eidos_dir)
        assert health["capabilities"]["total_invariants"] == 3
        assert health["capabilities"]["bound_invariants"] == 0
        assert health["capabilities"]["with_bound_invariants"] == 0

        hs_map = {h["entity_id"]: h for h in compute_architectural_hotspots(conn, repo, eidos_dir, limit=10)}
        assert hs_map["CMP-ACTIVE"]["invariant_count"] == 0, hs_map["CMP-ACTIVE"]
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Bug 15: Semantic variant selection, locked completion writes, & polyglot repo-map centrality
# ---------------------------------------------------------------------------


def test_bug_15_semantic_variant_selection_and_locked_completion_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo_b15"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(
        eidos_dir / "eidos.yaml",
        "context:\n  semantic:\n    enabled: true\n    variant: fp16\n",
    )

    model_dir = tmp_path / "harrier_model"
    _write(model_dir / "tokenizer.json", "{}")
    for rel in (
        "onnx/model_quantized.onnx",
        "onnx/model_quantized.onnx_data",
        "onnx/model_fp16.onnx",
        "onnx/model_fp16.onnx_data",
        "onnx/model.onnx",
        "onnx/model.onnx_data",
        "onnx/model.onnx_data_1",
    ):
        p = model_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"weights")

    # 1. _detect_installed_variant honors preferred_variant with clean fallback
    assert sem_model._detect_installed_variant(model_dir) == "onnx/model_quantized.onnx"
    assert sem_model._detect_installed_variant(model_dir, preferred_variant="fp16") == "onnx/model_fp16.onnx"
    assert sem_model._detect_installed_variant(model_dir, preferred_variant="fp32") == "onnx/model.onnx"

    # 2. get_semantic_engine & get_semantic_index_status honor eidos.yaml variant and EIDOS_SEMANTIC_VARIANT
    monkeypatch.delenv("EIDOS_SEMANTIC_VARIANT", raising=False)
    sem_model._SESSION_CACHE.clear()
    eng_fp16 = sem_model.get_semantic_engine(
        eidos_dir,
        _runtime_available_fn=lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
        _resolve_model_dir_fn=lambda _d: model_dir,
    )
    assert eng_fp16 is not None and eng_fp16.onnx_rel_path == "onnx/model_fp16.onnx"

    status_fp16 = sem_sync.get_semantic_index_status(
        None,
        eidos_dir,
        _runtime_available_fn=lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
        _resolve_model_dir_fn=lambda _d: model_dir,
        _is_locked_fn=lambda _d: False,
        _is_complete_fn=lambda _c: False,
    )
    assert status_fp16["active_variant"] == "onnx/model_fp16.onnx"

    monkeypatch.setenv("EIDOS_SEMANTIC_VARIANT", "fp32")
    eng_fp32 = sem_model.get_semantic_engine(
        eidos_dir,
        _runtime_available_fn=lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
        _resolve_model_dir_fn=lambda _d: model_dir,
    )
    assert eng_fp32 is not None and eng_fp32.onnx_rel_path == "onnx/model.onnx"
    status_fp32 = sem_sync.get_semantic_index_status(
        None,
        eidos_dir,
        _runtime_available_fn=lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
        _resolve_model_dir_fn=lambda _d: model_dir,
        _is_locked_fn=lambda _d: False,
        _is_complete_fn=lambda _c: False,
    )
    assert status_fp32["active_variant"] == "onnx/model.onnx"

    # 3. sync_spec_embeddings keeps _semantic_sync_lock held across completion writes AND log clear,
    #    including when to_encode is empty (fresh index).
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        lock_events: list[str] = []
        lock_held = False

        @contextlib.contextmanager
        def _spy_lock(_ed: Path):
            nonlocal lock_held
            lock_held = True
            lock_events.append("enter")
            try:
                yield
            finally:
                lock_events.append("exit")
                lock_held = False

        orig_clear = sem_sync._clear_semantic_worker_log

        def _spy_clear(ed: Path, *, truncate_stderr: bool = False) -> None:
            assert lock_held, "_clear_semantic_worker_log was called outside _semantic_sync_lock!"
            lock_events.append("clear_log")
            orig_clear(ed, truncate_stderr=truncate_stderr)

        class _FakeEngine:
            def encode_texts(self, texts: list[str], is_query: bool = False) -> list[bytes]:
                assert lock_held, "encode_texts was called outside _semantic_sync_lock!"
                lock_events.append("encode")
                return [b"\x00" * (1024 * 4) for _ in texts]

        monkeypatch.setattr(sem_sync, "_semantic_sync_lock", _spy_lock)
        monkeypatch.setattr(sem_sync, "_clear_semantic_worker_log", _spy_clear)

        # First sync: non-empty to_encode
        r1 = sem_sync.sync_spec_embeddings(conn, eidos_dir, force=False, _get_engine_fn=lambda _d: _FakeEngine())
        assert r1["encoded_entities"] > 0
        assert lock_events[0] == "enter"
        assert lock_events[-2:] == ["clear_log", "exit"]

        # Second sync: to_encode is EMPTY — MUST still acquire lock across completion writes and log clear
        lock_events.clear()
        r2 = sem_sync.sync_spec_embeddings(conn, eidos_dir, force=False, _get_engine_fn=lambda _d: _FakeEngine())
        assert r2["encoded_entities"] == 0
        assert lock_events == ["enter", "clear_log", "exit"]
    finally:
        sem_model._SESSION_CACHE.clear()
        idx.close()


def test_bug_15_repo_map_polyglot_centrality_go_csharp_php(tmp_path: Path) -> None:
    repo = tmp_path / "repo_b15_map"
    eidos_dir = _bootstrap_minimal_repo(repo)
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        with conn:
            # Populate Go package-dir coupling, C# namespace coupling, and PHP FQCN leaf reference
            # alongside unreferenced sibling files whose alphabetically earlier names would otherwise win!
            conn.executemany(
                """
                INSERT INTO code_symbols
                (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test)
                VALUES (?, ?, ?, '', 1, 5, ?, ?, 1, 0);
                """,
                [
                    ("pkg/aaa_unused.go", "UnusedGoFn", "function", "func UnusedGoFn()", "CMP-GO-UNUSED"),
                    ("pkg/billing/zeta_core.go", "CoreGoBill", "function", "func CoreGoBill()", "CMP-GO-CORE"),
                    ("pkg/caller/main.go", "MainRun", "function", "func MainRun()", "CMP-GO-CALLER"),
                    ("cs/AaaUnused.cs", "UnusedCs", "class", "class UnusedCs", "CMP-CS-UNUSED"),
                    ("cs/Billing/ZetaEngine.cs", "Acme.Billing", "namespace", "", "CMP-CS-CORE"),
                    ("cs/Billing/ZetaEngine.cs", "ZetaEngine", "class", "class ZetaEngine", "CMP-CS-CORE"),
                    ("cs/Api/Controller.cs", "ApiCtrl", "class", "class ApiCtrl", "CMP-CS-CALLER"),
                    ("php/AaaUnused.php", "App\\Unused\\AaaUnused", "class", "class AaaUnused", "CMP-PHP-UNUSED"),
                    (
                        "php/Billing/ZetaLedger.php",
                        "App\\Billing\\ZetaLedger",
                        "class",
                        "class ZetaLedger",
                        "CMP-PHP-CORE",
                    ),
                    (
                        "php/Api/Handler.php",
                        "App\\Api\\Handler",
                        "class",
                        "class Handler",
                        "CMP-PHP-CALLER",
                    ),
                ],
            )
            conn.executemany(
                """
                INSERT INTO code_couplings
                (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref)
                VALUES (?, ?, 'CNT-APP', 'CNT-APP', 'ast_import', ?, 1, ?);
                """,
                [
                    ("CMP-GO-CALLER", "CMP-GO-CORE", "pkg/caller/main.go", "pkg/billing"),
                    ("CMP-CS-CALLER", "CMP-CS-CORE", "cs/Api/Controller.cs", "namespace:Acme.Billing"),
                    ("CMP-PHP-CALLER", "CMP-PHP-CORE", "php/Api/Handler.php", "php/Billing/ZetaLedger.php"),
                ],
            )
            conn.executemany(
                """
                INSERT INTO symbol_references
                (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test)
                VALUES (?, ?, 'run', ?, 'call', 2, 0);
                """,
                [
                    ("pkg/caller/main.go", "CMP-GO-CALLER", "CoreGoBill"),
                    ("cs/Api/Controller.cs", "CMP-CS-CALLER", "ZetaEngine"),
                    ("php/Api/Handler.php", "CMP-PHP-CALLER", "ZetaLedger"),
                ],
            )

        repo_map = generate_repo_map_from_db(conn, max_tokens=2000)
        assert repo_map.index("pkg/billing/zeta_core.go") < repo_map.index("pkg/aaa_unused.go")
        assert repo_map.index("cs/Billing/ZetaEngine.cs") < repo_map.index("cs/AaaUnused.cs")
        assert repo_map.index("php/Billing/ZetaLedger.php") < repo_map.index("php/AaaUnused.php")
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Adversarial Diff Review Findings 2, 3, 4, 5, 6, 7, 8, 9, 11
# ---------------------------------------------------------------------------


def test_adversarial_2_3_8_php_partial_namespace_case_variants_and_qualified_pruning(tmp_path: Path) -> None:
    """Findings 2, 3, 8: PHP partial namespace suffixes, case variants (COLLATE NOCASE), and qualified bare pruning."""
    repo = tmp_path / "repo_php_adv"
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
        repo / "src" / "Hardware" / "Battery.php",
        "<?php\n"
        "namespace App\\Hardware;\n"
        "class Battery {\n"
        "    public function charge(int $watts): int {\n"
        "        return $watts;\n"
        "    }\n"
        "}\n",
    )
    _write(
        repo / "src" / "Checkout" / "CheckoutHandler.php",
        "<?php\n"
        "namespace App\\Checkout;\n"
        "use App\\Billing\\InvoiceService;\n"
        "class CheckoutHandler {\n"
        "    public function submit(int $cents): int {\n"
        "        $svc = new InvoiceService();\n"
        "        return $svc->charge($cents);\n"
        "    }\n"
        "}\n",
    )
    _write(
        repo / "src" / "Renewals" / "RenewalJob.php",
        "<?php\n"
        "namespace App\\Renewals;\n"
        "use App\\Billing\\InvoiceService;\n"
        "class RenewalJob {\n"
        "    public function renew(int $cents): int {\n"
        "        $svc = new invoiceservice();\n"
        "        return $svc->CHARGE($cents);\n"
        "    }\n"
        "}\n",
    )
    for cid, slug, sp in (
        ("CMP-BILLING", "billing", "src/Billing/InvoiceService.php"),
        ("CMP-BATTERY", "battery", "src/Hardware/Battery.php"),
        ("CMP-CHECKOUT", "checkout", "src/Checkout/CheckoutHandler.php"),
        ("CMP-RENEWALS", "renewals", "src/Renewals/RenewalJob.php"),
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

        # Verify SQLite index plan uses idx_symrefs_symbol_test with COLLATE NOCASE
        plan = " ".join(
            str(r[-1])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT source_file FROM symbol_references "
                "WHERE is_test = 0 AND referenced_symbol COLLATE NOCASE IN ('InvoiceService');"
            ).fetchall()
        )
        assert "idx_symrefs_symbol_test" in plan, plan

        # Remove ast_import / code_couplings so blast-radius relies purely on ast_reference
        with conn:
            conn.execute("DELETE FROM edges WHERE provenance = 'ast_import';")
            conn.execute("DELETE FROM code_couplings;")

        # Finding 2: partial PHP namespace suffixes & case variants in context task resolution
        for task_text in (
            "Update Billing\\InvoiceService logic",
            "Update app\\billing\\invoiceservice logic",
            "Update billing\\invoiceservice logic",
        ):
            sl = idx.get_tiered_context_slice(task=task_text, tier="guardrails", use_semantic=False)
            cids = {c["id"] for c in sl.components}
            assert "CMP-BILLING" in cids, (task_text, cids)
            assert "CMP-CHECKOUT" in cids, (task_text, cids)
            assert "CMP-RENEWALS" in cids, (task_text, cids)

        # Finding 3: PHP FQCN case variants & partial namespace suffixes in traversal blast-radius
        for query in (
            "app\\billing\\invoiceservice",
            "Billing\\InvoiceService",
            "App\\Billing\\InvoiceService::CHARGE",
            "Billing\\InvoiceService::charge",
            "billing\\invoiceservice::CHARGE",
        ):
            assert resolve_blast_radius_targets(conn, query) == ["CMP-BILLING"], query
            nbrs = execute_k_hop_traversal(conn, query, max_depth=1, min_confidence="derived")
            ref_ids = {n["id"] for n in nbrs if n["provenance"] == "ast_reference"}
            assert {"CMP-CHECKOUT", "CMP-RENEWALS"} <= ref_ids, (query, nbrs)

        # Finding 8: Qualified bare PHP query prunes unrelated bare `charge` method (CMP-BATTERY)
        for qual_q in ("InvoiceService::charge", "InvoiceService::CHARGE", "Billing\\InvoiceService::charge"):
            resolved_ids = [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, qual_q)]
            assert resolved_ids == ["CMP-BILLING"], (qual_q, resolved_ids)
            assert resolve_blast_radius_targets(conn, qual_q) == ["CMP-BILLING"], qual_q
    finally:
        idx.close()


def test_adversarial_4_5_11_abs_unc_test_binding_glob_symlink_escape_and_tracked_symlink(tmp_path: Path) -> None:
    """Findings 4, 5, 11: Absolute/UNC test_binding rejection, glob `..` symlink-escape containment, and tracked symlink dirty sync."""
    outside_dir = tmp_path / "outside_secret"
    _write(outside_dir / "leak.py", "SECRET = 1\n")

    repo = tmp_path / "repo_sec_adv"
    eidos_dir = _bootstrap_minimal_repo(repo)
    _write(repo / "src" / "valid.py", "def valid_fn() -> int:\n    return 1\n")
    _write(repo / "src" / "app" / "[locale]" / "page.tsx", "export function Page() { return null; }\n")
    _write(repo / "other" / "real_mod.py", "def tracked_target() -> int:\n    return 1\n")
    (repo / "extra").mkdir(parents=True, exist_ok=True)
    alias_symlink = repo / "extra" / "alias_mod.py"
    alias_symlink.symlink_to(repo / "other" / "real_mod.py")
    # Symlink inside src/ pointing outside repo; `src/escape_link/../outside_secret/*.py` would collapse lexically!
    escape_link = repo / "src" / "escape_link"
    escape_link.symlink_to(outside_dir)

    inv_abs = _inv("ABS-TB-001")
    inv_unc = _inv("UNC-TB-001")
    _write(
        eidos_dir / "architecture" / "components" / "sec_test.adoc",
        "---\n"
        "type: tech/component\n"
        "id: CMP-SEC\n"
        "title: Security Paths\n"
        "container: CNT-APP\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "source_path:\n"
        "  - src/escape_link/../outside_secret/*.py\n"
        "  - src/escape_link/../outside_secret/leak.py\n"
        "  - src/sub/../valid.py\n"
        "  - src/app/[locale]/page.tsx\n"
        "  - src/valid.py\n"
        "invariants:\n"
        f"  - id: {inv_abs}\n"
        "    rule: Reject absolute POSIX binding\n"
        "    test_binding: /etc/passwd::test_foo\n"
        f"  - id: {inv_unc}\n"
        "    rule: Reject UNC binding\n"
        '    test_binding: "\\\\\\\\server\\\\share\\\\test.py::test_x"\n'
        "---\n"
        "= Security Paths\n",
    )

    # Finding 5 direct unit checks on _validate_contained_spec_path
    root_res = repo.resolve()
    assert _validate_contained_spec_path("src/escape_link/../outside_secret/*.py", root_res, allow_glob=True) is None
    assert _validate_contained_spec_path("src/escape_link/*.py", root_res, allow_glob=True) is None
    assert _validate_contained_spec_path("src/sub/../valid.py", root_res, allow_glob=True) is None
    assert _validate_contained_spec_path("src/app/[locale]/page.tsx", root_res, allow_glob=True) == (
        "src/app/[locale]/page.tsx"
    )
    assert _validate_contained_spec_path("src/app/[locale]/*.tsx", root_res, allow_glob=True) == (
        "src/app/[locale]/*.tsx"
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # Finding 4 & 5: No absolute POSIX, UNC, or `..`-containing paths in symbol_mappings
        sm_rows = conn.execute("SELECT symbol, kind FROM symbol_mappings;").fetchall()
        sm_syms = {str(r[0]) for r in sm_rows}
        assert not any("passwd" in s for s in sm_syms), sm_rows
        assert not any("server" in s for s in sm_syms), sm_rows
        assert not any(".." in s.split("/") for s in sm_syms), sm_rows
        assert not any("outside_secret" in s for s in sm_syms), sm_rows
        assert "src/app/[locale]/page.tsx" in sm_syms
        assert "src/valid.py" in sm_syms
        assert idx.is_dirty() == (False, [], [])

        # Finding 11: Tracked non-.adoc symlink outside top_code_dirs queues symlink path & clears dirty cleanly
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_type, doc_id) "
                "VALUES ('extra/alias_mod.py', 0.0, 'stale_sha', 'code/source', '');"
            )
        dirty, to_update, deleted = idx.is_dirty()
        assert dirty is True
        assert deleted == []
        assert any(p.as_posix().endswith("/extra/alias_mod.py") for p in to_update), to_update
        assert not any(p.as_posix().endswith("/other/real_mod.py") for p in to_update), to_update

        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        row_alias = conn.execute("SELECT sha256 FROM indexed_files WHERE rel_path = 'extra/alias_mod.py';").fetchone()
        assert row_alias is not None and row_alias[0] != "stale_sha"
    finally:
        idx.close()


def test_adversarial_6_7_memory_db_abs_blast_radius_and_wrong_case_pkg_prefix() -> None:
    """Findings 6 & 7: Unmapped POSIX absolute paths on `:memory:` DBs and wrong-case package_path SQL LIKE shadowing."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        ensure_cache_schema(conn)
        with conn:
            conn.executemany(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, 'active', 'DOM-CORE', ?, '{}');",
                [
                    ("CNT-APP", "tech/container", "App", "eidos/architecture/containers/app.adoc"),
                    ("CMP-AUTH", "tech/component", "Auth", "eidos/architecture/components/auth.adoc"),
                    ("CMP-WRONG-CASE", "tech/component", "Wrong Case", "eidos/architecture/components/wrong.adoc"),
                ],
            )
            conn.executemany(
                "INSERT INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
                [
                    ("src/auth/exact.py", "CMP-AUTH", "source_path"),
                    ("src", "CNT-APP", "package_path"),
                    ("src/Auth", "CMP-WRONG-CASE", "package_path"),
                ],
            )

        # Finding 6: unmapped POSIX absolute path matches identically in resolve_symbol_or_path_in_db and resolve_blast_radius_targets
        abs_q = "/opt/ci/workspace/src/auth/exact.py"
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, abs_q)] == ["CMP-AUTH"]
        assert resolve_blast_radius_targets(conn, abs_q) == ["CMP-AUTH"]

        # Finding 7: wrong-case `src/Auth` SQL LIKE hit must not poison max_pkg_prefix_len and shadow real `src` owner
        assert [m["entity_id"] for m in resolve_symbol_or_path_in_db(conn, "src/auth/login.py")] == ["CNT-APP"]
        assert resolve_blast_radius_targets(conn, "src/auth/login.py") == ["CNT-APP"]
    finally:
        conn.close()


def test_adversarial_9_component_md_ub_sound_in_anchor_and_guardrails() -> None:
    """Finding 9: Component `md_ub` must always be >= `actual_md_removed` (including `file_path` in anchor & compact decisions)."""

    def _make_slice(tier: str) -> TieredContextSlice:
        comps = [
            {
                "id": f"CMP-{i}",
                "title": f"Component {i}",
                "type": "tech/component",
                "container": "CNT-APP",
                "source_path": f"src/comp_{i}.py",
                "file_path": f"eidos/architecture/components/very_long_nested_directory_name/component_spec_file_{i}.adoc",
                "decisions": [
                    {
                        "id": f"DEC-{i}-{j}",
                        "title": f"Decision {j}",
                        # Tiny first sentence (short _compact_summary) + long continuation (full 120-char _clip_text)
                        "decision": "Use X. " + ("detailed rationale text explaining why option X wins " * 3),
                        "rationale": "Short. " + ("extended rationale explanation covering constraints " * 3),
                        "rejected_alternatives": [
                            {
                                "option": f"RejectedAltA_{i}_{j}_long_name",
                                "reason_rejected": "Too slow. Extra details.",
                            },
                            {
                                "option": f"RejectedAltB_{i}_{j}_long_name",
                                "reason_rejected": "Too complex. Extra details.",
                            },
                        ],
                    }
                    for j in range(3)
                ],
            }
            for i in range(6)
        ]
        return TieredContextSlice(
            query={"task": "md_ub soundness"},
            tier=tier,
            components=comps,
            matched_reasons={f"CMP-{i}": ["Matched component"] for i in range(6)},
            provenance_tags={
                f"CMP-{i}": {"provenance": "declared_spec", "confidence": "observed", "evidence": f"src/comp_{i}.py"}
                for i in range(6)
            },
        )

    for tier in ("anchor", "guardrails", "deep"):
        for compact_dec in (False, True):
            for compact_prose in (False, True):
                sl = _make_slice(tier)
                sl._compact_decisions = compact_dec
                sl._compact_prose = compact_prose
                sl._exceeds_budget(10)  # seed _md_char_lb, _md_tok_lb, _json_char_lb
                while len(sl.components) > 1:
                    md_before = len(sl.to_markdown())
                    sl._pop_item(sl.components)
                    md_after = len(sl.to_markdown())
                    md_lb = sl.__dict__.get("_md_char_lb", 0)
                    md_tok_lb = sl.__dict__.get("_md_tok_lb", 0)
                    json_lb = sl.__dict__.get("_json_char_lb", 0)
                    if md_lb > 0:
                        assert md_lb <= md_after, (
                            f"md_lb violated (tier={tier}, cdec={compact_dec}, cprose={compact_prose}): "
                            f"md_lb={md_lb} > md_after={md_after} (removed={md_before - md_after})"
                        )
                    if md_tok_lb > 0:
                        actual_tok = sl._estimate_tokens()
                        assert md_tok_lb <= actual_tok, (
                            f"md_tok_lb violated (tier={tier}, cdec={compact_dec}, cprose={compact_prose}): "
                            f"md_tok_lb={md_tok_lb} > actual_tok={actual_tok}"
                        )
                    if json_lb > 0:
                        actual_json = len(orjson.dumps(sl.to_dict(), option=orjson.OPT_INDENT_2)) + 24
                        assert json_lb <= actual_json

        # Verify cached vs uncached budget enforcement produces identical retained components
        budget = 260 if tier == "anchor" else (700 if tier == "guardrails" else 1400)
        cached = _make_slice(tier)
        cached._enforce_token_budget({"CMP-0"}, tier_budgets={tier: budget})

        uncached = _make_slice(tier)
        orig_pop = uncached._pop_item

        def _pop_no_cache(lst: list[dict[str, Any]], idx: int = -1, _orig=orig_pop, _sl=uncached) -> None:
            _orig(lst, idx)
            _sl._invalidate_budget_cache()

        uncached._pop_item = _pop_no_cache  # type: ignore[method-assign]
        uncached._enforce_token_budget({"CMP-0"}, tier_budgets={tier: budget})
        assert [c["id"] for c in cached.components] == [c["id"] for c in uncached.components], tier
