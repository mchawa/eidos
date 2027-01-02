"""Tests verifying tech/security (SEC-*) FTS indexing, 4 declared_spec edge types, incremental eviction parity,
stop_expand_types hop>=2 blast-radius isolation, 1-hop incoming references, and task-slice exclusion."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from eidos.core.index.graph import fts_query
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.traversal_impact import execute_k_hop_traversal, query_spec_catalog_in_db
from eidos.core.index.graph.traversal_resolve import execute_incoming_references
from eidos.core.index.sync.spec_edges import _build_security_fts_fields, rebuild_spec_edges
from eidos.core.spec.parser import dump_spec_document

_INV_API_SAFE = "INV-" + "API-SAFE"
_INV_AUDIT_LOG = "INV-" + "AUDIT-LOG"


def _bump_mtime(path: Path, delta: float = 5.0) -> None:
    """Advance file mtime so fast mtime-based dirty checks detect in-test rewrites deterministically."""
    st = path.stat()
    os.utime(path, (st.st_atime + delta, st.st_mtime + delta))


def _write_spec(path: Path, fm: dict[str, Any], body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_spec_document(fm, body), encoding="utf-8")
    _bump_mtime(path)
    return path


def _seed_isolated_repo(repo: Path) -> Path:
    """Create a self-contained repository with disjoint containers, components, policies, and invariants."""
    eidos_dir = repo / "eidos"
    (repo / "src" / "alpha").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "beta").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "alpha" / "auth.py").write_text("def verify_token() -> bool:\n    return True\n", encoding="utf-8")
    (repo / "src" / "beta" / "worker.py").write_text("def run_job() -> bool:\n    return True\n", encoding="utf-8")

    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "test_sec_bindings.py").write_text(
        f'def test_api_safe():\n    """Verify {_INV_API_SAFE}."""\n    assert True\n\n'
        f'def test_audit_log():\n    """Verify {_INV_AUDIT_LOG}."""\n    assert True\n',
        encoding="utf-8",
    )

    _write_spec(
        eidos_dir / "system.md",
        {
            "type": "product/system",
            "id": "SYS-ACME",
            "title": "Acme Platform",
            "status": "active",
            "archetypes": ["service"],
        },
        "# System: Acme Platform\n",
    )
    _write_spec(
        eidos_dir / "architecture" / "containers" / "alpha.md",
        {
            "type": "tech/container",
            "id": "CNT-ALPHA",
            "title": "Alpha API Container",
            "status": "active",
            "container_type": "service",
            "runtime": "Python 3.12",
            "source_path": "src/alpha",
        },
        "# Container: Alpha API Container\n",
    )
    _write_spec(
        eidos_dir / "architecture" / "components" / "alpha-auth.md",
        {
            "type": "tech/component",
            "id": "CMP-ALPHA-AUTH",
            "title": "Alpha Auth Component",
            "container": "CNT-ALPHA",
            "status": "active",
            "source_path": "src/alpha/auth.py",
        },
        "# Component: Alpha Auth Component\n\n## Public Surface\n- `verify_token`\n",
    )
    _write_spec(
        eidos_dir / "architecture" / "containers" / "beta.md",
        {
            "type": "tech/container",
            "id": "CNT-BETA",
            "title": "Beta Worker Container",
            "status": "active",
            "container_type": "background_worker",
            "runtime": "Python 3.12",
            "source_path": "src/beta",
        },
        "# Container: Beta Worker Container\n",
    )
    _write_spec(
        eidos_dir / "architecture" / "components" / "beta-worker.md",
        {
            "type": "tech/component",
            "id": "CMP-BETA-WORKER",
            "title": "Beta Worker Component",
            "container": "CNT-BETA",
            "status": "active",
            "source_path": "src/beta/worker.py",
        },
        "# Component: Beta Worker Component\n\n## Public Surface\n- `run_job`\n",
    )
    _write_spec(
        eidos_dir / "policies" / "auth.md",
        {
            "type": "product/policy",
            "id": "POL-AUTH",
            "title": "API Auth Policy",
            "status": "active",
            "category": "security",
            "severity": "blocking",
            "invariants": [
                {
                    "id": _INV_API_SAFE,
                    "rule": "API entrypoints must validate signed bearer tokens.",
                    "test_binding": "tests/test_sec_bindings.py::test_api_safe",
                }
            ],
        },
        "# Policy: API Auth Policy\n",
    )
    _write_spec(
        eidos_dir / "policies" / "audit.md",
        {
            "type": "product/policy",
            "id": "POL-AUDIT",
            "title": "Audit Logging Policy",
            "status": "active",
            "category": "security",
            "severity": "blocking",
            "invariants": [
                {
                    "id": _INV_AUDIT_LOG,
                    "rule": "Boundary denials must emit structured audit events.",
                    "test_binding": "tests/test_sec_bindings.py::test_audit_log",
                }
            ],
        },
        "# Policy: Audit Logging Policy\n",
    )
    return eidos_dir


def _full_security_frontmatter() -> dict[str, Any]:
    return {
        "type": "tech/security",
        "id": "SEC-ACME",
        "title": "Acme Security Scope",
        "status": "active",
        "version": "1.0.0",
        "operating_envelope": {
            "deployment_model": ["local-cli", "private-service"],
            "privilege_model": "Unprivileged workstationdaemon account with zero setuid escalation.",
            "multi_tenant": False,
            "network_exposure": "loopback-only",
        },
        "trusted": [
            {
                "id": "TRUST-OPERATOR-WORKSTATION",
                "subject": "Local workstationoperator and signed developer checkout",
                "precondition": "Single OS user without shared multiuserhost login",
                "scope": ["CNT-ALPHA", "CMP-ALPHA-AUTH"],
            },
            {
                "id": "TRUST-GLOBAL-KERNEL",
                "subject": "Host kernel isolation guarantees",
                "precondition": "Standard OS permission enforcement remains intact",
            },
        ],
        "trust_boundaries": [
            {
                "id": "TB-EXTERNAL-WEBHOOK",
                "title": "Untrusted Webhook Ingress",
                "untrusted_inputs": ["signed-webhook-json", "external-http-headers"],
                "targets": ["CNT-ALPHA", "eidos/architecture/components/alpha-auth.md"],
                "controls": "Strict HMAC signature verification and bounded payload parser.",
                "policies": ["POL-AUTH", "eidos/policies/audit.md"],
                "invariants": [_INV_API_SAFE, _INV_AUDIT_LOG],
            },
            {
                "id": "TB-QUEUE-DISPATCH",
                "title": "Serialized Queue Payload Boundary",
                "untrusted_inputs": ["dlq-replay-messages"],
                "targets": ["CNT-BETA", "eidos/architecture/containers/alpha.md"],
                "controls": "Schema allowlist validation before worker dispatch.",
                "policies": ["POL-AUTH"],
                "invariants": [_INV_API_SAFE],
            },
        ],
        "out_of_scope": [
            {
                "id": "OOS-SAME-USER-PTRACE",
                "threat": "Same-user process memory inspection or local toctou race",
                "reason": "Privilege-equivalent local user already controls repository files directly.",
                "delegated_to": "OS-level workstation endpoint hardening",
            }
        ],
    }


def _snapshot_graph_tables(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    """Capture canonical sorted rows of entities, edges, and specs_fts for incremental-vs-force parity assertions."""
    return {
        "entities": [
            tuple(r)
            for r in conn.execute(
                "SELECT id, type, title, status, domain, file_path, data_json, embed_sha256 FROM entities ORDER BY id;"
            ).fetchall()
        ],
        "edges": [
            tuple(r)
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type, provenance, evidence "
                "FROM edges ORDER BY source_id, target_id, rel_type;"
            ).fetchall()
        ],
        "specs_fts": [
            tuple(r)
            for r in conn.execute(
                "SELECT entity_id, title, jtbd_or_rule, body_text, keywords, symbols FROM specs_fts ORDER BY entity_id;"
            ).fetchall()
        ],
    }


def test_build_security_fts_fields_unit_and_malformed_inputs() -> None:
    """Verify _build_security_fts_fields extracts all expected prose/keyword fields and handles malformed drafts."""
    fm = _full_security_frontmatter()
    jtbd_text, kw_text = _build_security_fts_fields(fm)

    # jtbd_or_rule includes privilege_model, trust_boundaries.{title,controls}, trusted.{subject,precondition}, out_of_scope.{threat,reason}
    assert "Unprivileged workstationdaemon account" in jtbd_text
    assert "Untrusted Webhook Ingress" in jtbd_text
    assert "Strict HMAC signature verification" in jtbd_text
    assert "Local workstationoperator and signed developer checkout" in jtbd_text
    assert "Single OS user without shared multiuserhost login" in jtbd_text
    assert "Same-user process memory inspection" in jtbd_text
    assert "Privilege-equivalent local user already controls repository files" in jtbd_text

    # keywords includes TRUST-*/TB-*/OOS-* IDs, deployment_model, network_exposure, untrusted_inputs, delegated_to
    for expected_kw in (
        "TRUST-OPERATOR-WORKSTATION",
        "TRUST-GLOBAL-KERNEL",
        "TB-EXTERNAL-WEBHOOK",
        "TB-QUEUE-DISPATCH",
        "OOS-SAME-USER-PTRACE",
        "local-cli",
        "private-service",
        "loopback-only",
        "signed-webhook-json",
        "external-http-headers",
        "dlq-replay-messages",
        "OS-level workstation endpoint hardening",
    ):
        assert expected_kw in kw_text

    # Target/policy/invariant/scope graph references are NOT dumped into FTS fields
    for ref_id in ("CNT-ALPHA", "CNT-BETA", "CMP-ALPHA-AUTH", "POL-AUTH", _INV_API_SAFE):
        assert ref_id not in jtbd_text
        assert ref_id not in kw_text

    # Minimal draft with empty arrays and optional fields omitted
    minimal_jtbd, minimal_kw = _build_security_fts_fields(
        {
            "operating_envelope": {"deployment_model": ["service"], "privilege_model": "Single process"},
            "trusted": [],
            "trust_boundaries": [],
            "out_of_scope": [],
        }
    )
    assert minimal_jtbd == "Single process"
    assert minimal_kw == "service"

    # Malformed non-dict / non-list frontmatter values do not crash
    bad_jtbd, bad_kw = _build_security_fts_fields(
        {
            "operating_envelope": "not-a-dict",
            "trusted": ["bad-item", {"id": 123, "subject": "   ", "precondition": None}],
            "trust_boundaries": ["bad-tb", {"id": "", "title": None, "controls": "", "untrusted_inputs": "bad"}],
            "out_of_scope": ["bad-oos", {"id": None, "threat": "", "reason": "  ", "delegated_to": 99}],
        }
    )
    assert bad_jtbd == ""
    assert bad_kw == ""


def test_security_fts_indexing_and_search_including_trusted_prose(tmp_path: Path) -> None:
    """Verify SEC-* specs index trusted/boundary/envelope/OOS prose into specs_fts and respond to BM25 search."""
    eidos_dir = _seed_isolated_repo(tmp_path)
    sec_file = _write_spec(
        eidos_dir / "security.md",
        _full_security_frontmatter(),
        "# Security Scope: Acme Platform\n\n## Security Posture\nProportional threat model.\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        ent = conn.execute(
            "SELECT id, type, status, file_path, embed_sha256 FROM entities WHERE id = 'SEC-ACME';"
        ).fetchone()
        assert ent is not None
        assert ent["type"] == "tech/security"
        assert ent["status"] == "active"
        assert ent["file_path"] == "eidos/security.md"
        assert ent["embed_sha256"]
        initial_embed_sha = ent["embed_sha256"]

        fts_row = conn.execute("SELECT jtbd_or_rule, keywords FROM specs_fts WHERE entity_id = 'SEC-ACME';").fetchone()
        assert fts_row is not None
        assert "workstationoperator" in fts_row["jtbd_or_rule"]
        assert "multiuserhost" in fts_row["jtbd_or_rule"]
        assert "workstationdaemon" in fts_row["jtbd_or_rule"]
        assert "TB-EXTERNAL-WEBHOOK" in fts_row["keywords"]
        assert "TRUST-OPERATOR-WORKSTATION" in fts_row["keywords"]
        assert "OOS-SAME-USER-PTRACE" in fts_row["keywords"]

        # End-to-end BM25 search hits SEC-ACME on trusted prose, envelope prose, OOS prose, and sub-IDs
        for query in (
            "workstationoperator",
            "multiuserhost",
            "workstationdaemon",
            "TB-EXTERNAL-WEBHOOK",
            "TRUST-OPERATOR-WORKSTATION",
            "OOS-SAME-USER-PTRACE",
            "loopback-only",
            "signed-webhook-json",
            "ptraCe",
        ):
            hits = idx.query_fts(query, use_semantic=False)
            hit_ids = [h["id"] for h in hits]
            assert "SEC-ACME" in hit_ids, f"Expected SEC-ACME in FTS search hits for {query!r}, got {hit_ids}"

        # Task-slice primary entity type filter excludes tech/security so SEC-* never steals task-slice BM25 slots
        primary_hits = idx.query_fts(
            "workstationoperator",
            include_types=fts_query.PRIMARY_TASK_SLICE_ENTITY_TYPES,
            use_semantic=False,
        )
        assert "SEC-ACME" not in [h["id"] for h in primary_hits]

        # Incremental edit refreshes FTS terms and embed_sha256 cleanly
        updated_fm = _full_security_frontmatter()
        updated_fm["trusted"][0]["subject"] = "Updated ephemeralrunner trust subject"
        _write_spec(sec_file, updated_fm, "# Security Scope: Acme Platform\n")

        idx.sync(force=False)
        assert "SEC-ACME" in [h["id"] for h in idx.query_fts("ephemeralrunner", use_semantic=False)]
        assert "SEC-ACME" not in [h["id"] for h in idx.query_fts("workstationoperator", use_semantic=False)]
        new_sha = conn.execute("SELECT embed_sha256 FROM entities WHERE id = 'SEC-ACME';").fetchone()["embed_sha256"]
        assert new_sha and new_sha != initial_embed_sha
    finally:
        idx.close()


def test_security_four_declared_spec_edge_types_and_deduplication(tmp_path: Path) -> None:
    """Verify rebuild_spec_edges emits all 4 distinct declared_spec rel_types with natural deduplication."""
    eidos_dir = _seed_isolated_repo(tmp_path)
    fm = _full_security_frontmatter()
    # Add a second trusted entry duplicating CNT-ALPHA scope to test trusts_scope deduplication
    fm["trusted"].append(
        {
            "id": "TRUST-DUP-SCOPE",
            "subject": "Duplicate scope check",
            "precondition": "Always holds in test",
            "scope": ["CNT-ALPHA", "eidos/architecture/containers/alpha.md"],
        }
    )
    _write_spec(eidos_dir / "security.md", fm, "# Security Scope: Acme Platform\n")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        sec_edges = conn.execute(
            "SELECT target_id, rel_type, provenance, evidence FROM edges WHERE source_id = 'SEC-ACME' "
            "ORDER BY rel_type, target_id;"
        ).fetchall()

        edge_tuples = [(r["rel_type"], r["target_id"], r["provenance"]) for r in sec_edges]
        assert edge_tuples == [
            ("enforces_invariant", _INV_API_SAFE, "declared_spec"),
            ("enforces_invariant", _INV_AUDIT_LOG, "declared_spec"),
            ("enforces_policy", "POL-AUDIT", "declared_spec"),
            ("enforces_policy", "POL-AUTH", "declared_spec"),
            ("secures_boundary", "CMP-ALPHA-AUTH", "declared_spec"),
            ("secures_boundary", "CNT-ALPHA", "declared_spec"),
            ("secures_boundary", "CNT-BETA", "declared_spec"),
            ("trusts_scope", "CMP-ALPHA-AUTH", "declared_spec"),
            ("trusts_scope", "CNT-ALPHA", "declared_spec"),
        ]
        # Never reuse 'asserts' or 'governed_by' for tech/security
        rel_types = {r["rel_type"] for r in sec_edges}
        assert "asserts" not in rel_types
        assert "governed_by" not in rel_types

        # Policy asserts edges and test-binding asserts edges remain intact
        inv_asserts = {
            r["source_id"]
            for r in conn.execute(
                "SELECT source_id FROM edges WHERE target_id = ? AND rel_type = 'asserts';",
                (_INV_API_SAFE,),
            ).fetchall()
        }
        assert "POL-AUTH" in inv_asserts
        assert "tests/test_sec_bindings.py::test_api_safe" in inv_asserts
    finally:
        idx.close()


def test_security_incremental_eviction_and_force_rebuild_parity(tmp_path: Path) -> None:
    """Verify incremental sync eviction/rebuild of SEC-* edges matches fresh force=True sync across every mutation."""
    eidos_dir = _seed_isolated_repo(tmp_path)
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)

    def _assert_matches_force_rebuild() -> None:
        inc_snap = _snapshot_graph_tables(idx._get_connection())
        force_db = tmp_path / f"force_check_{os.urandom(4).hex()}.db"
        force_idx = ArchitecturalIndex(db_path=force_db, repo_root=tmp_path, eidos_dir=eidos_dir)
        try:
            force_idx.sync(force=True)
            force_snap = _snapshot_graph_tables(force_idx._get_connection())
        finally:
            force_idx.close()
        assert inc_snap == force_snap

    try:
        # 1. Warm cache without security.md
        idx.sync(force=True)
        assert (
            idx._get_connection().execute("SELECT COUNT(*) FROM entities WHERE type = 'tech/security';").fetchone()[0]
            == 0
        )

        # 2. Incrementally add eidos/security.md (also referencing a not-yet-existing CNT-LATE)
        fm = _full_security_frontmatter()
        fm["trust_boundaries"][0]["targets"].append("CNT-LATE")
        sec_file = _write_spec(eidos_dir / "security.md", fm, "# Security Scope: Acme Platform\n")
        idx.sync(force=False)
        _assert_matches_force_rebuild()

        # 3. Incrementally add CNT-LATE without modifying security.md -> tech/security scope_set materializes edge
        _write_spec(
            eidos_dir / "architecture" / "containers" / "late.md",
            {
                "type": "tech/container",
                "id": "CNT-LATE",
                "title": "Late Added Container",
                "status": "active",
                "container_type": "service",
                "runtime": "Python 3.12",
            },
            "# Container: Late Added Container\n",
        )
        idx.sync(force=False)
        late_edge = (
            idx._get_connection()
            .execute(
                "SELECT 1 FROM edges WHERE source_id = 'SEC-ACME' AND target_id = 'CNT-LATE' "
                "AND rel_type = 'secures_boundary';"
            )
            .fetchone()
        )
        assert late_edge is not None
        _assert_matches_force_rebuild()

        # 4. Incrementally edit security.md to remove CNT-BETA, CMP-ALPHA-AUTH scope, POL-AUDIT, and the audit invariant
        shrunk_fm = _full_security_frontmatter()
        shrunk_fm["trusted"] = [
            {
                "id": "TRUST-OPERATOR-WORKSTATION",
                "subject": "Local workstationoperator",
                "precondition": "Single OS user",
                "scope": ["CNT-ALPHA"],
            }
        ]
        shrunk_fm["trust_boundaries"] = [
            {
                "id": "TB-EXTERNAL-WEBHOOK",
                "title": "Untrusted Webhook Ingress",
                "untrusted_inputs": ["signed-webhook-json"],
                "targets": ["CNT-ALPHA"],
                "controls": "Strict HMAC signature verification.",
                "policies": ["POL-AUTH"],
                "invariants": [_INV_API_SAFE],
            }
        ]
        _write_spec(sec_file, shrunk_fm, "# Security Scope: Acme Platform\n")
        idx.sync(force=False)

        conn = idx._get_connection()
        sec_edges = {
            (r["rel_type"], r["target_id"])
            for r in conn.execute("SELECT rel_type, target_id FROM edges WHERE source_id = 'SEC-ACME';").fetchall()
        }
        assert sec_edges == {
            ("secures_boundary", "CNT-ALPHA"),
            ("trusts_scope", "CNT-ALPHA"),
            ("enforces_policy", "POL-AUTH"),
            ("enforces_invariant", _INV_API_SAFE),
        }
        # Surviving unaffected edges on evicted targets (e.g. POL-AUDIT -> audit invariant and test asserts) remain intact
        assert (
            conn.execute(
                "SELECT 1 FROM edges WHERE source_id = 'POL-AUDIT' AND target_id = ? AND rel_type = 'asserts';",
                (_INV_AUDIT_LOG,),
            ).fetchone()
            is not None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM edges WHERE source_id = 'tests/test_sec_bindings.py::test_audit_log' "
                "AND target_id = ? AND rel_type = 'asserts';",
                (_INV_AUDIT_LOG,),
            ).fetchone()
            is not None
        )
        _assert_matches_force_rebuild()

        # 5. Incrementally modify POL-AUTH to drop its invariant without touching security.md -> dangling edge evicted
        _write_spec(
            eidos_dir / "policies" / "auth.md",
            {
                "type": "product/policy",
                "id": "POL-AUTH",
                "title": "API Auth Policy",
                "status": "active",
                "category": "security",
                "severity": "blocking",
                "invariants": [],
            },
            "# Policy: API Auth Policy\n",
        )
        idx.sync(force=False)
        assert (
            conn.execute(
                "SELECT 1 FROM edges WHERE source_id = 'SEC-ACME' AND target_id = ? "
                "AND rel_type = 'enforces_invariant';",
                (_INV_API_SAFE,),
            ).fetchone()
            is None
        )
        _assert_matches_force_rebuild()

        # 6. Incrementally delete eidos/security.md -> all SEC-ACME entities, FTS rows, and edges evicted
        sec_file.unlink()
        idx.sync(force=False)
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE source_id = 'SEC-ACME';").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM specs_fts WHERE entity_id = 'SEC-ACME';").fetchone()[0] == 0
        _assert_matches_force_rebuild()
    finally:
        idx.close()


def test_security_malformed_draft_edges_do_not_crash(tmp_path: Path) -> None:
    """Verify rebuild_spec_edges gracefully skips malformed non-dict trust_boundaries and trusted entries."""
    eidos_dir = _seed_isolated_repo(tmp_path)
    _write_spec(
        eidos_dir / "security.md",
        {
            "type": "tech/security",
            "id": "SEC-MALFORMED",
            "title": "Malformed Draft",
            "status": "draft",
            "operating_envelope": {"deployment_model": ["service"], "privilege_model": "TBD"},
            "trusted": ["not-a-dict", {"id": "TRUST-1", "subject": "s", "precondition": "p", "scope": ["CNT-ALPHA"]}],
            "trust_boundaries": [
                "not-a-dict",
                {
                    "id": "TB-1",
                    "title": "Valid TB",
                    "untrusted_inputs": ["x"],
                    "targets": ["CNT-ALPHA"],
                    "controls": "c",
                },
            ],
            "out_of_scope": [],
        },
        "# Security Scope\n",
    )
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        rebuild_spec_edges(conn, updated_doc_ids={"SEC-MALFORMED"}, derive_imports=False)
        rels = {
            (r["rel_type"], r["target_id"])
            for r in conn.execute("SELECT rel_type, target_id FROM edges WHERE source_id = 'SEC-MALFORMED';").fetchall()
        }
        assert rels == {("secures_boundary", "CNT-ALPHA"), ("trusts_scope", "CNT-ALPHA")}
    finally:
        idx.close()


def test_security_stop_expand_prevents_hop2_fanout_and_preserves_incoming_refs(tmp_path: Path) -> None:
    """Verify tech/security in stop_expand_types blocks hop>=2 fan-out while preserving 1-hop incoming references."""
    eidos_dir = _seed_isolated_repo(tmp_path)
    fm = _full_security_frontmatter()
    # Scope TRUST-OPERATOR-WORKSTATION across both CMP-ALPHA-AUTH and CMP-BETA-WORKER
    fm["trusted"][0]["scope"] = ["CMP-ALPHA-AUTH", "CMP-BETA-WORKER"]
    _write_spec(eidos_dir / "security.md", fm, "# Security Scope: Acme Platform\n")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Blast radius from CNT-ALPHA at depth=3 sees SEC-ACME at depth 1, NEVER fans out to CNT-BETA/POL-*/INV-*
        alpha_nodes = execute_k_hop_traversal(conn, "CNT-ALPHA", max_depth=3, min_confidence="inferred")
        alpha_by_id = {n["id"]: n for n in alpha_nodes}
        assert "CNT-ALPHA" in alpha_by_id and alpha_by_id["CNT-ALPHA"]["depth"] == 0
        assert "SEC-ACME" in alpha_by_id and alpha_by_id["SEC-ACME"]["depth"] == 1
        assert alpha_by_id["SEC-ACME"]["via_rel_type"] == "secures_boundary"
        assert "CNT-BETA" not in alpha_by_id
        assert "CMP-BETA-WORKER" not in alpha_by_id
        assert "POL-AUTH" not in alpha_by_id
        assert "POL-AUDIT" not in alpha_by_id
        assert _INV_API_SAFE not in alpha_by_id
        assert _INV_AUDIT_LOG not in alpha_by_id

        # 2. Blast radius from CMP-ALPHA-AUTH at depth=3 sees SEC-ACME at depth 1, NEVER fans out to CMP-BETA-WORKER
        cmp_nodes = execute_k_hop_traversal(conn, "CMP-ALPHA-AUTH", max_depth=3, min_confidence="inferred")
        cmp_by_id = {n["id"]: n for n in cmp_nodes}
        assert "SEC-ACME" in cmp_by_id and cmp_by_id["SEC-ACME"]["depth"] == 1
        assert "CMP-BETA-WORKER" not in cmp_by_id
        assert "CNT-BETA" not in cmp_by_id

        # 3. Direct blast radius seeded on SEC-ACME itself STILL expands hop 1 to its targets/policies/invariants
        sec_nodes = execute_k_hop_traversal(conn, "SEC-ACME", max_depth=2, min_confidence="inferred")
        sec_depth1_ids = {n["id"] for n in sec_nodes if n["depth"] == 1}
        assert {
            "CNT-ALPHA",
            "CNT-BETA",
            "CMP-ALPHA-AUTH",
            "CMP-BETA-WORKER",
            "POL-AUTH",
            "POL-AUDIT",
            _INV_API_SAFE,
            _INV_AUDIT_LOG,
        }.issubset(sec_depth1_ids)

        # 4. 1-hop execute_incoming_references preserves all 4 SEC-* edge types for RemovalAuditor
        cnt_inc = execute_incoming_references(conn, "CNT-ALPHA")
        assert any(
            r["source_id"] == "SEC-ACME"
            and r["rel_type"] == "secures_boundary"
            and r["provenance"] == "declared_spec"
            and r["confidence"] == "observed"
            for r in cnt_inc
        )
        cmp_inc = execute_incoming_references(conn, "CMP-BETA-WORKER")
        assert any(r["source_id"] == "SEC-ACME" and r["rel_type"] == "trusts_scope" for r in cmp_inc)
        pol_inc = execute_incoming_references(conn, "POL-AUTH")
        assert any(r["source_id"] == "SEC-ACME" and r["rel_type"] == "enforces_policy" for r in pol_inc)
        inv_inc = execute_incoming_references(conn, _INV_API_SAFE)
        assert any(r["source_id"] == "SEC-ACME" and r["rel_type"] == "enforces_invariant" for r in inv_inc)
    finally:
        idx.close()


def test_security_excluded_from_primary_task_slice_and_in_spec_catalog(tmp_path: Path) -> None:
    """Verify tech/security stays out of PRIMARY_TASK_SLICE_ENTITY_TYPES while appearing in indexed spec catalog."""
    assert "tech/security" not in fts_query.PRIMARY_TASK_SLICE_ENTITY_TYPES
    assert "tech/security" not in fts_query.SECONDARY_TASK_SLICE_ENTITY_TYPES
    assert "tech/security" not in fts_query.TASK_SLICE_ENTITY_TYPES
    assert fts_query._ENTITY_ID_TOKEN_RE.search("Check SEC-ACME scope") is not None

    eidos_dir = _seed_isolated_repo(tmp_path)
    _write_spec(eidos_dir / "security.md", _full_security_frontmatter(), "# Security Scope: Acme Platform\n")
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        specs_by_id, _ = query_spec_catalog_in_db(idx._get_connection(), eidos_dir, repo_root=tmp_path)
        assert "SEC-ACME" in specs_by_id
        spec_path, spec_type, spec_fm = specs_by_id["SEC-ACME"]
        assert spec_path == eidos_dir / "security.md"
        assert spec_type == "tech/security"
        assert spec_fm["id"] == "SEC-ACME"
    finally:
        idx.close()
