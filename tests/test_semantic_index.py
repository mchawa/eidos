"""Semantic Embedding Index, Harrier ONNX, Hybrid RRF, and Detached Worker Test Suite.

Extracted from ``tests/test_graph_index.py`` for modular execution (including targeted Windows CI runs).
"""

import os
import sqlite3
import sys
import time
from pathlib import Path

import orjson
import pytest

from eidos.core.index.graph.graph_index import ArchitecturalIndex


def _touch_later(path: Path, offset: float = 5.0) -> None:
    """Force an mtime change that the incremental dirty checker is guaranteed to notice."""
    t = time.time() + offset
    os.utime(path, (t, t))


def test_hybrid_semantic_rrf_and_deterministic_fallback(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-AGENT-HYBRID-SEMANTIC-FALLBACK: spec-only SHA-256 caching in spec_embeddings across sync --force,
    right-padded Harrier sts_query formatting, tau_min=0.50 cosine gating, exact entity ID pinning,
    recommend_invariants_for_unbound_tests, and 100% deterministic fallback to FTS5 BM25 when spec_embeddings are absent."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.graph.fts_query import build_fts_match_query, expand_architectural_synonyms
    from eidos.core.index.semantic import (
        HARRIER_DOC_MAX_LENGTH,
        HARRIER_EMBEDDING_DIM,
        HARRIER_MAX_BATCH_TOKENS,
        HARRIER_QUERY_INSTRUCTION,
        HARRIER_STS_INSTRUCTION,
        _build_semantic_sync_batches,
        _encode_varint,
        _ensure_pruned_onnx_graph,
        _strip_unused_gqa_outputs,
        compute_spec_embedding_sha256,
        format_harrier_query,
        pack_embedding_f32,
        unpack_embedding_f32,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec
    from eidos.core.spec.parser import dump_spec_document, parse_spec_file
    from eidos.vcs.invariants import recommend_invariants_for_unbound_tests

    # 1. Verify Harrier sts_query formatting, bounded context/batching, GQA output pruning, spec-only SHA-256, and float32 packing
    assert HARRIER_DOC_MAX_LENGTH == 4096
    assert HARRIER_MAX_BATCH_TOKENS == 2048
    assert HARRIER_QUERY_INSTRUCTION == HARRIER_STS_INSTRUCTION
    q_fmt = format_harrier_query("prevent airgapped external calls")
    assert q_fmt.startswith(HARRIER_QUERY_INSTRUCTION)
    assert "Retrieve semantically similar text" in q_fmt
    assert "airgapped" in expand_architectural_synonyms("offline")
    assert '"zero"*' in build_fts_match_query("airgapped", operator="OR", expand_synonyms=True)

    # Verify _strip_unused_gqa_outputs and _ensure_pruned_onnx_graph strip dead present_k_dummy/present_v_dummy outputs
    def _len_field(field_num: int, payload: bytes) -> bytes:
        return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload

    node_proto = (
        _len_field(2, b"/model/layers.0/attn/GroupQueryAttention/output_0")
        + _len_field(2, b"/model/layers.0/attn/GroupQueryAttention/present_k_dummy")
        + _len_field(2, b"/model/layers.0/attn/GroupQueryAttention/present_v_dummy")
    )
    graph_proto = _len_field(1, node_proto)
    model_proto = _len_field(7, graph_proto)
    stripped_proto = _strip_unused_gqa_outputs(model_proto)
    assert b"output_0" in stripped_proto
    assert b"present_k_dummy" not in stripped_proto
    assert b"present_v_dummy" not in stripped_proto
    dummy_onnx_path = tmp_path / "dummy_onnx" / "model_quantized.onnx"
    dummy_onnx_path.parent.mkdir(parents=True, exist_ok=True)
    dummy_onnx_path.write_bytes(model_proto)
    pruned_onnx_path = _ensure_pruned_onnx_graph(dummy_onnx_path)
    assert pruned_onnx_path.parent == dummy_onnx_path.parent
    assert pruned_onnx_path.name == "model_quantized.pruned.onnx"
    assert b"present_k_dummy" not in pruned_onnx_path.read_bytes()

    # Verify length-sorted, token-budgeted dynamic batching isolates long specs (batch_size=1 for >=1024 est tokens)
    synth_records = [
        {"entity_id": "EXP-HUGE", "doc_text": "x" * 6000},  # 1,500 est tokens -> solo batch
        {"entity_id": "CMP-SHORT-1", "doc_text": "a" * 200},  # 50 est tokens
        {"entity_id": "CMP-SHORT-2", "doc_text": "b" * 240},  # 60 est tokens
        {"entity_id": "CMP-MED-1", "doc_text": "c" * 3200},  # 800 est tokens
        {"entity_id": "CMP-MED-2", "doc_text": "d" * 3400},  # 850 est tokens
        {"entity_id": "CMP-MED-3", "doc_text": "e" * 3600},  # 900 est tokens (3 * 900 > 2048 -> split)
    ]
    dyn_batches = _build_semantic_sync_batches(synth_records, batch_size=8, max_batch_tokens=2048)
    assert [[r["entity_id"] for r in b] for b in dyn_batches] == [
        ["CMP-SHORT-1", "CMP-SHORT-2"],
        ["CMP-MED-1", "CMP-MED-2"],
        ["CMP-MED-3"],
        ["EXP-HUGE"],
    ]

    sha_a = compute_spec_embedding_sha256(
        entity_id="CMP-ALPHA",
        entity_type="tech/component",
        title="Alpha Engine",
        domain="DOM-CORE",
        jtbd_or_rule="Deterministic rule",
        body_text="Handles local execution.",
        spec_symbols="alpha engine",
    )
    # Spec-only SHA-256 depends solely on spec fields, never on AST code_symbols
    sha_b = compute_spec_embedding_sha256(
        entity_id="CMP-ALPHA",
        entity_type="tech/component",
        title="Alpha Engine",
        domain="DOM-CORE",
        jtbd_or_rule="Deterministic rule",
        body_text="Handles local execution.",
        spec_symbols="alpha engine",
    )
    assert sha_a == sha_b

    unit_vec = [1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1)
    blob = pack_embedding_f32(unit_vec)
    assert len(blob) == HARRIER_EMBEDDING_DIM * 4
    unpacked = unpack_embedding_f32(blob)
    assert abs(unpacked[0] - 1.0) < 1e-6

    # 2. Scaffold repository with containers, components, policies, and unbound test function
    init_repository(tmp_path, title="hybrid-semantic-repo")
    eidos_dir = tmp_path / "eidos"
    create_spec(eidos_dir, "domain", "DOM-SECURITY", title="Security Governance Domain")
    cnt_sec_path = create_spec(eidos_dir, "container", "CNT-SEC-VAULT", title="Hermetic Vault Service")
    cmp_sec_path = create_spec(eidos_dir, "component", "CMP-HERMETIC-GUARD", title="Hermetic Guard")
    pol_path = create_spec(eidos_dir, "policy", "POL-HERMETIC-001", title="Hermetic Execution Policy")

    cnt_doc = parse_spec_file(cnt_sec_path)
    cnt_doc.frontmatter["domain"] = "DOM-SECURITY"
    cnt_doc.frontmatter["source_path"] = "src/vault"
    cnt_sec_path.write_text(dump_spec_document(cnt_doc.frontmatter, cnt_doc.body), encoding="utf-8")

    cmp_doc = parse_spec_file(cmp_sec_path)
    cmp_doc.frontmatter["container"] = "CNT-SEC-VAULT"
    cmp_doc.frontmatter["source_path"] = "src/vault/guard.py"
    cmp_sec_path.write_text(
        dump_spec_document(
            cmp_doc.frontmatter,
            "= Hermetic Guard\n\n== Responsibility\nBlocks outbound sockets in airgapped execution.\n",
        ),
        encoding="utf-8",
    )

    pol_doc = parse_spec_file(pol_path)
    pol_doc.frontmatter["invariants"] = [
        {
            "id": "INV-HERMETIC-SOCKET-BAN",  # eidos:fixture
            "rule": "Outbound network sockets must be blocked during hermetic airgapped execution.",
            "test_binding": "tests/test_vault.py::test_hermetic_socket_ban",
        }
    ]
    pol_path.write_text(dump_spec_document(pol_doc.frontmatter, pol_doc.body), encoding="utf-8")

    (tmp_path / "src" / "vault").mkdir(parents=True, exist_ok=True)
    guard_py = tmp_path / "src" / "vault" / "guard.py"
    guard_py.write_text("def block_sockets() -> bool:\n    return True\n", encoding="utf-8")

    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests" / "test_vault.py").write_text(
        "def test_hermetic_socket_ban():\n    # Verifies INV-HERMETIC-SOCKET-BAN\n    assert True\n\n"  # eidos:fixture
        "def test_outbound_network_socket_blocked():\n    assert True\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Historical Delta\nstatus: applied\n---\n= Historical Delta\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "explorations" / "exp-2026-001.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: Historical Spike\nstatus: concluded\n---\n= Historical Spike\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)

        # 3. Verify 100% deterministic FTS5 BM25 fallback when spec_embeddings is empty
        status_empty = idx.get_semantic_status()
        assert status_empty["embedded_entities"] == 0
        fallback_hits = idx.query_fts("Hermetic Guard", limit=5)
        assert any(h["id"] == "CMP-HERMETIC-GUARD" for h in fallback_hits)
        assert all("match_source" not in h for h in fallback_hits)

        # 4. Populate spec_embeddings with a deterministic encoder and verify caching across code edits and sync(force=True)
        def _deterministic_encoder(texts: list[str]) -> list[bytes]:
            blobs: list[bytes] = []
            for t in texts:
                vec = [0.0] * HARRIER_EMBEDDING_DIM
                t_low = t.lower()
                if any(k in t_low for k in ("hermetic", "airgapped", "outbound", "egress", "firewall")):
                    vec[0] = 0.92
                    vec[1] = 0.39
                elif "vault" in t_low:
                    vec[0] = 0.75
                    vec[1] = 0.66
                else:
                    vec[2] = 1.0
                blobs.append(pack_embedding_f32(vec))
            return blobs

        from rich.console import Console

        from eidos.core.index.semantic import _semantic_cli_progress

        with _semantic_cli_progress(console=Console(quiet=True), mode="sync", enabled=True) as prog:
            sync_res1 = idx.sync_semantic(force=False, encode_fn=_deterministic_encoder, progress_cb=prog.callback)
        assert sync_res1["encoded_entities"] > 0
        assert sync_res1["reused_entities"] == 0
        conn_check = idx._get_connection()
        embedded_ids = {r[0] for r in conn_check.execute("SELECT entity_id FROM spec_embeddings;").fetchall()}
        assert "CMP-HERMETIC-GUARD" in embedded_ids
        assert "DLT-2026-001" not in embedded_ids
        assert "EXP-2026-001" not in embedded_ids
        # Persisted entities.embed_sha256 matches spec_embeddings.content_sha256 byte-for-byte for embeddable specs & child invariants,
        # and stays '' for non-embeddable deltas/explorations.
        for eid, content_sha in conn_check.execute("SELECT entity_id, content_sha256 FROM spec_embeddings;").fetchall():
            ent_sha = conn_check.execute("SELECT embed_sha256 FROM entities WHERE id = ?;", (eid,)).fetchone()[0]
            assert ent_sha == content_sha and len(ent_sha) == 64
        for non_emb_id in ("DLT-2026-001", "EXP-2026-001"):
            row = conn_check.execute("SELECT embed_sha256 FROM entities WHERE id = ?;", (non_emb_id,)).fetchone()
            assert row is not None and row[0] == ""

        # Editing Python source code does NOT invalidate spec-only content_sha256 embeddings (0 re-encoded)
        guard_py.write_text(
            "def block_sockets() -> bool:\n    return True\n\ndef extra_helper() -> int:\n    return 2\n",
            encoding="utf-8",
        )
        _touch_later(guard_py, offset=10)
        idx.sync(force=False)
        sync_res2 = idx.sync_semantic(force=False, encode_fn=_deterministic_encoder)
        assert sync_res2["encoded_entities"] == 0
        assert sync_res2["reused_entities"] == sync_res1["encoded_entities"]

        # sync(force=True) preserves spec_embeddings in index.db
        idx.sync(force=True)
        status_after_force = idx.get_semantic_status()
        assert status_after_force["embedded_entities"] == sync_res1["encoded_entities"]
        assert status_after_force["stale_or_missing_embeddings"] == 0

        # Editing a living specification (.adoc) leaves spec_embeddings untouched during structural idx.sync(force=False)
        # and refreshes inline on the next semantic query (DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC)
        old_guard_sha = (
            idx._get_connection()
            .execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';")
            .fetchone()[0]
        )
        cmp_sec_path.write_text(
            dump_spec_document(
                cmp_doc.frontmatter,
                "= Hermetic Guard\n\n== Responsibility\nBlocks outbound network sockets in airgapped execution.\n",
            ),
            encoding="utf-8",
        )
        _touch_later(cmp_sec_path, offset=20)
        idx.sync(force=False)
        sha_after_sync = (
            idx._get_connection()
            .execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';")
            .fetchone()[0]
        )
        assert sha_after_sync == old_guard_sha
        assert idx.get_semantic_status()["stale_or_missing_embeddings"] == 1

        # 5. Conceptual zero-keyword query ("egress firewall") refreshes the 1 stale spec inline and retrieves via Hybrid RRF
        sem_hits = idx.query_fts("egress firewall", limit=5, use_semantic=True)
        new_guard_sha = (
            idx._get_connection()
            .execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';")
            .fetchone()[0]
        )
        assert new_guard_sha != old_guard_sha
        assert idx.get_semantic_status()["stale_or_missing_embeddings"] == 0
        assert any(h["id"] == "CMP-HERMETIC-GUARD" for h in sem_hits)
        guard_hit = next(h for h in sem_hits if h["id"] == "CMP-HERMETIC-GUARD")
        assert guard_hit["match_source"] in ("semantic", "hybrid")
        assert guard_hit["semantic_score"] >= 0.50

        # Disabling semantic (--no-semantic / use_semantic=False) returns pure FTS5 results (empty for "egress firewall")
        assert idx.query_fts("egress firewall", limit=5, use_semantic=False) == []

        # Exact entity ID pinning always ranks explicit ID #1 even under Hybrid RRF
        pinned_hits = idx.query_fts("CNT-SEC-VAULT egress firewall", limit=5, use_semantic=True)
        assert pinned_hits[0]["id"] == "CNT-SEC-VAULT"

        # Context slice records Semantic/Hybrid task match provenance in matched_reasons
        ctx_slice = idx.get_tiered_context_slice(task="egress firewall", tier="guardrails", use_semantic=True)
        assert any(c["id"] == "CMP-HERMETIC-GUARD" for c in ctx_slice.components)
        assert any(
            "Semantic task match" in r or "Hybrid task match" in r
            for r in ctx_slice.matched_reasons.get("CMP-HERMETIC-GUARD", [])
        )
        # Hybrid task match formats 1-based BM25 rank (never BM25 #0)
        hyb_slice = idx.get_tiered_context_slice(task="hermetic egress", tier="guardrails", use_semantic=True)
        guard_reasons = hyb_slice.matched_reasons.get("CMP-HERMETIC-GUARD", [])
        assert any("Hybrid task match" in r and "BM25 #" in r and "BM25 #0" not in r for r in guard_reasons)

        # Index-time synonym enrichment in specs_fts.keywords resolves "offline" to airgapped spec without semantic
        offline_hits = idx.query_fts("offline", limit=5, use_semantic=False)
        assert any(h["id"] in ("CMP-HERMETIC-GUARD", "INV-HERMETIC-SOCKET-BAN") for h in offline_hits)  # eidos:fixture

        # 6. Verify recommend_invariants_for_unbound_tests suggests INV-HERMETIC-SOCKET-BAN for test_outbound_network_socket_blocked  # eidos:fixture
        recs = recommend_invariants_for_unbound_tests(idx, top_k=3)
        unbound_key = "tests/test_vault.py::test_outbound_network_socket_blocked"
        assert unbound_key in recs
        assert recs[unbound_key]
        assert recs[unbound_key][0]["id"] == "INV-HERMETIC-SOCKET-BAN"  # eidos:fixture
    finally:
        idx.close()

    # 7. Verify CLI 'eidos index semantic status', 'eidos index search --no-semantic', and 'eidos context --no-semantic'
    runner = CliRunner()
    res_sem = runner.invoke(app, ["index", "semantic", "status", "--path", str(eidos_dir), "--json"])
    assert res_sem.exit_code == 0
    sem_payload = orjson.loads(res_sem.output)
    assert sem_payload["embedded_entities"] > 0

    res_sem_rich = runner.invoke(app, ["index", "semantic", "status", "--path", str(eidos_dir)])
    assert res_sem_rich.exit_code == 0
    assert "Harrier ONNX" in res_sem_rich.output

    res_sem_unknown = runner.invoke(app, ["index", "semantic", "invalid-action", "--path", str(eidos_dir), "--json"])
    assert res_sem_unknown.exit_code == 1
    assert "Unknown semantic action" in orjson.loads(res_sem_unknown.output)["error"]

    res_search = runner.invoke(
        app, ["index", "search", "Hermetic Guard", "--no-semantic", "--path", str(eidos_dir), "--json"]
    )
    assert res_search.exit_code == 0
    search_payload = orjson.loads(res_search.output)
    assert search_payload["count"] >= 1

    res_ctx = runner.invoke(
        app, ["context", "-t", "egress firewall", "--no-semantic", "--path", str(eidos_dir), "--json"]
    )
    assert res_ctx.exit_code == 0
    assert "tier" in orjson.loads(res_ctx.output)

    # 8. Verify pinned Harrier revision, Content-Length + SHA-256 verification, 3-file fp32 check,
    #    and atomic semantic_sync.lock worker deduplication (DLT-2026-133 / INV-AGENT-HYBRID-SEMANTIC-FALLBACK)
    import hashlib
    import io
    import re
    import urllib.request

    import pytest

    import eidos.core.index.semantic as sem_mod
    from eidos.core.index.semantic import (
        HARRIER_ARTIFACT_MANIFEST,
        HARRIER_HF_BASE_URL,
        HARRIER_HF_REVISION,
        _detect_installed_variant,
        _is_semantic_sync_locked_by_other,
        _semantic_sync_lock,
        resolve_semantic_model_dir,
        setup_semantic_model,
    )

    assert re.fullmatch(r"[0-9a-f]{40}", HARRIER_HF_REVISION) is not None
    assert HARRIER_HF_BASE_URL.endswith(f"/resolve/{HARRIER_HF_REVISION}")
    assert len(HARRIER_ARTIFACT_MANIFEST) >= 8

    # 3-file fp32 check requires model.onnx, model.onnx_data, AND model.onnx_data_1
    fp32_dir = tmp_path / "fp32_check"
    (fp32_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (fp32_dir / "onnx" / "model.onnx").write_bytes(b"g")
    (fp32_dir / "onnx" / "model.onnx_data").write_bytes(b"d0")
    assert _detect_installed_variant(fp32_dir) is None
    (fp32_dir / "onnx" / "model.onnx_data_1").write_bytes(b"d1")
    assert _detect_installed_variant(fp32_dir) == "onnx/model.onnx"

    # Truncated Content-Length and tampered SHA-256 must fail before replacing dest and clean up .part
    good_payload = b"verified-harrier-artifact"
    good_sha = hashlib.sha256(good_payload).hexdigest()
    test_manifest = {
        rel: (len(good_payload), good_sha)
        for rel in (
            "config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "onnx/model_quantized.onnx",
            "onnx/model_quantized.onnx_data",
        )
    }

    class _MockHttpResp:
        def __init__(self, body: bytes, content_length: int | None = None) -> None:
            self._buf = io.BytesIO(body)
            self.headers = {"Content-Length": str(len(body) if content_length is None else content_length)}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    verify_eidos = tmp_path / "verify_dl_eidos"
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(b"short", content_length=99))
    with pytest.raises(ValueError, match="Truncated download"):
        setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert list(resolve_semantic_model_dir(verify_eidos).rglob("*.part")) == []

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(b"tampered-harrier-artifact"))
    with pytest.raises(ValueError, match="SHA-256 verification failed"):
        setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert list(resolve_semantic_model_dir(verify_eidos).rglob("*.part")) == []

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(good_payload))
    dl_ok = setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert len(dl_ok["downloaded"]) == 5

    # Corrupting a cached file (zero bytes or tampered contents) forces re-download on next setup call
    cfg_file = resolve_semantic_model_dir(verify_eidos) / "config.json"
    cfg_file.write_bytes(b"")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _MockHttpResp(good_payload))
    dl_healed = setup_semantic_model(verify_eidos, variant="quantized", expected_manifest=test_manifest)
    assert dl_healed["downloaded"] == ["config.json"] and len(dl_healed["skipped"]) == 4

    # Foreground sync_spec_embeddings serializes via _semantic_sync_lock and commits batches atomically
    # under _advisory_db_lock + _immediate_write_transaction (strictly acyclic lock order).
    import contextlib

    import eidos.core.index.semantic.sync as sem_sync

    idx_lock_test = ArchitecturalIndex(
        db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir
    )
    try:
        conn_l = idx_lock_test._get_connection()
        conn_l.execute(
            "UPDATE spec_embeddings SET content_sha256 = 'force_stale' WHERE entity_id = 'CMP-HERMETIC-GUARD';"
        )
        conn_l.commit()

        # While _semantic_sync_lock is held, _is_semantic_sync_locked_by_other reports True and inline refresh skips
        with _semantic_sync_lock(eidos_dir):
            assert _is_semantic_sync_locked_by_other(eidos_dir) is True
            assert sem_mod._refresh_stale_embeddings_for_query(conn_l, eidos_dir) == 0
        assert _is_semantic_sync_locked_by_other(eidos_dir) is False

        # Verify atomic lock ordering: _semantic_sync_lock -> _advisory_db_lock -> _immediate_write_transaction
        order_log: list[str] = []
        orig_sem_lock = sem_sync._semantic_sync_lock
        orig_db_lock = sem_sync._advisory_db_lock
        orig_imm_tx = sem_sync._immediate_write_transaction

        @contextlib.contextmanager
        def _trace_sem_lock(ed: Path, *, non_blocking: bool = False):
            order_log.append("sem_enter")
            with orig_sem_lock(ed, non_blocking=non_blocking) as acquired:
                yield acquired
            order_log.append("sem_exit")

        @contextlib.contextmanager
        def _trace_db_lock(db_p: Path | None):
            order_log.append("db_enter")
            with orig_db_lock(db_p):
                yield
            order_log.append("db_exit")

        @contextlib.contextmanager
        def _trace_imm_tx(c):
            order_log.append("tx_enter")
            with orig_imm_tx(c):
                yield
            order_log.append("tx_exit")

        class _TraceEngine:
            def encode_texts(self, texts: list[str], *, is_query: bool = False) -> list[bytes]:
                order_log.append("encode")
                return [pack_embedding_f32([1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1)) for _ in texts]

        with monkeypatch.context() as mp:
            mp.setattr(sem_sync, "_semantic_sync_lock", _trace_sem_lock)
            mp.setattr(sem_sync, "_advisory_db_lock", _trace_db_lock)
            mp.setattr(sem_sync, "_immediate_write_transaction", _trace_imm_tx)
            res_atomic = sem_sync.sync_spec_embeddings(
                conn_l,
                eidos_dir,
                force=False,
                _get_engine_fn=lambda _d: _TraceEngine(),
            )
        assert res_atomic["encoded_entities"] == 1
        # Exact sequence proves ONNX encode runs under _semantic_sync_lock WITHOUT holding _advisory_db_lock,
        # and both batch upsert and orphan prune each acquire _advisory_db_lock -> _immediate_write_transaction.
        assert order_log == [
            "sem_enter",
            "encode",
            "db_enter",
            "tx_enter",
            "tx_exit",
            "db_exit",
            "db_enter",
            "tx_enter",
            "tx_exit",
            "db_exit",
            "sem_exit",
        ]
        sha_after = conn_l.execute(
            "SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';"
        ).fetchone()
        assert sha_after is not None and sha_after[0] != "force_stale"
        assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    finally:
        idx_lock_test.close()


def test_semantic_engine_setup_onnx_protobuf_and_auto_refresh_coverage(tmp_path: Path, monkeypatch) -> None:
    """Cover ONNX protobuf wire types, model setup/progress, SemanticEmbeddingEngine session/tokenizer,
    lock detection, query-time inline refresh, NumPy BLAS cosine scan, and RRF edge cases."""  # eidos:fixture
    import builtins
    import importlib.util
    import io
    import struct
    import sys
    import types
    import urllib.request

    import pytest
    from rich.console import Console

    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.index.semantic import (
        _CUSTOM_ENCODE_FNS,
        _SESSION_CACHE,
        HARRIER_EMBEDDING_DIM,
        SemanticEmbeddingEngine,
        _detect_installed_variant,
        _encode_varint,
        _ensure_pruned_onnx_graph,
        _is_semantic_sync_locked_by_other,
        _refresh_stale_embeddings_for_query,
        _semantic_cli_progress,
        _semantic_sync_lock,
        _strip_unused_gqa_outputs,
        encode_semantic_query,
        format_harrier_query,
        fuse_hybrid_rrf,
        get_semantic_engine,
        pack_embedding_f32,
        query_semantic_embeddings,
        resolve_semantic_model_dir,
        setup_semantic_model,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    # 1. Already-prefixed query
    assert format_harrier_query("Instruct: custom\nQuery: hello") == "Instruct: custom\nQuery: hello"

    # 2. _detect_installed_variant across fp16, fp32, and quantized precedence
    m_dir = resolve_semantic_model_dir(tmp_path / "eidos")
    (m_dir / "onnx").mkdir(parents=True, exist_ok=True)
    assert _detect_installed_variant(m_dir) is None
    (m_dir / "onnx" / "model_fp16.onnx").write_bytes(b"fp16")
    (m_dir / "onnx" / "model_fp16.onnx_data").write_bytes(b"data")
    assert _detect_installed_variant(m_dir) == "onnx/model_fp16.onnx"
    (m_dir / "onnx" / "model.onnx").write_bytes(b"fp32")
    (m_dir / "onnx" / "model.onnx_data").write_bytes(b"data")
    assert _detect_installed_variant(m_dir) == "onnx/model_fp16.onnx"
    (m_dir / "onnx" / "model.onnx_data_1").write_bytes(b"data1")
    assert _detect_installed_variant(m_dir) == "onnx/model.onnx"
    (m_dir / "onnx" / "model_quantized.onnx").write_bytes(b"quant")
    (m_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"data")
    assert _detect_installed_variant(m_dir) == "onnx/model_quantized.onnx"

    # 3. _strip_unused_gqa_outputs and _ensure_pruned_onnx_graph across all protobuf wire types and edge cases
    assert _strip_unused_gqa_outputs(b"plain_bytes_without_dummy") == b"plain_bytes_without_dummy"

    def _len_field(field_num: int, payload: bytes) -> bytes:
        return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload

    varint_field = _encode_varint((1 << 3) | 0) + _encode_varint(300)  # wire_type 0, multi-byte varint
    fixed64_field = _encode_varint((3 << 3) | 1) + b"\x00" * 8  # wire_type 1
    fixed32_field = _encode_varint((4 << 3) | 5) + b"\x00" * 4  # wire_type 5
    clean_node = _len_field(2, b"/model/layers.0/output_0")
    dummy_node = (
        varint_field
        + fixed64_field
        + fixed32_field
        + _len_field(2, b"/model/layers.0/output_0")
        + _len_field(2, b"/model/layers.0/present_k_dummy")
    )
    graph_buf = varint_field + _len_field(1, clean_node) + _len_field(1, dummy_node)
    model_buf = varint_field + _len_field(7, graph_buf)
    pruned_buf = _strip_unused_gqa_outputs(model_buf)
    assert b"present_k_dummy" not in pruned_buf and b"output_0" in pruned_buf

    bad_wire = _encode_varint((1 << 3) | 3) + b"present_k_dummy"
    with pytest.raises(ValueError, match="Unsupported protobuf wire_type"):
        _strip_unused_gqa_outputs(bad_wire)

    already_pruned = m_dir / "onnx" / "x.pruned.onnx"
    assert _ensure_pruned_onnx_graph(already_pruned) == already_pruned.resolve()
    missing_onnx = m_dir / "onnx" / "does_not_exist.onnx"
    assert _ensure_pruned_onnx_graph(missing_onnx) == missing_onnx.resolve()
    no_dummy_onnx = m_dir / "onnx" / "model_fp16.onnx"
    assert _ensure_pruned_onnx_graph(no_dummy_onnx) == no_dummy_onnx.resolve()

    quant_onnx = m_dir / "onnx" / "model_quantized.onnx"
    quant_onnx.write_bytes(model_buf)
    pruned_1 = _ensure_pruned_onnx_graph(quant_onnx)
    assert pruned_1.name == "model_quantized.pruned.onnx"
    # Second call hits warm mtime/size check without rewriting
    assert _ensure_pruned_onnx_graph(quant_onnx) == pruned_1

    # 4. _is_semantic_sync_locked_by_other
    eidos_dir = tmp_path / "eidos"
    lock_path = eidos_dir / ".cache" / "semantic_sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    lock_path.write_text(str(os.getpid()), encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    lock_path.write_text("not-a-pid", encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    # Stale recycled live PID in an unlocked lockfile must NOT report as actively syncing
    lock_path.write_text(str(os.getppid()), encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False
    lock_path.unlink()

    # 5. setup_semantic_model + _semantic_cli_progress(mode="setup") and (mode="sync", total=0)
    with pytest.raises(ValueError, match="Unsupported Harrier ONNX variant"):
        setup_semantic_model(eidos_dir, variant="invalid-variant")

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data))}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    import hashlib

    from eidos.core.index.semantic import _METADATA_FILES, _VARIANT_FILES

    fake_payload = b"artifact-bytes"
    fake_sha = hashlib.sha256(fake_payload).hexdigest()

    fake_manifest = {fname: (len(fake_payload), fake_sha) for fname in (*_METADATA_FILES, *_VARIANT_FILES["quantized"])}
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _FakeResp(fake_payload))
    setup_dir = tmp_path / "setup_eidos"
    with _semantic_cli_progress(Console(quiet=True), mode="setup", enabled=True) as setup_prog:
        res_dl = setup_semantic_model(
            setup_dir,
            variant="quantized",
            force=False,
            base_url="https://mirror.example/harrier",
            expected_manifest=fake_manifest,
            progress_cb=setup_prog.callback,
        )
    assert len(res_dl["downloaded"]) == 5 and res_dl["skipped"] == []
    res_skip = setup_semantic_model(
        setup_dir,
        variant="quantized",
        force=False,
        base_url="https://mirror.example/harrier",
        expected_manifest=fake_manifest,
    )
    assert res_skip["downloaded"] == [] and len(res_skip["skipped"]) == 5

    with _semantic_cli_progress(Console(quiet=True), mode="sync", enabled=True) as sync_prog:
        sync_prog._on_event({"phase": "sync_start", "total": 0})
        sync_prog._on_event({"phase": "batch_start", "total": 2, "batch_ids": ["A", "B"]})

    # 6. Stub onnxruntime, tokenizers, and numpy to exercise SemanticEmbeddingEngine, get_semantic_engine,
    #    encode_semantic_query, and NumPy BLAS path in query_semantic_embeddings
    class _FakeEncoding:
        def __init__(self) -> None:
            self.ids = [1, 2, 151643]
            self.attention_mask = [1, 1, 0]

    class _FakeTokenizer:
        @classmethod
        def from_file(cls, path: str):
            return cls()

        def enable_padding(self, **kwargs) -> None:
            pass

        def enable_truncation(self, **kwargs) -> None:
            pass

        def encode_batch(self, texts: list[str]):
            return [_FakeEncoding() for _ in texts]

    class _FakeSessionOptions:
        def __init__(self) -> None:
            self.intra_op_num_threads = 1
            self.enable_cpu_mem_arena = True
            self.enable_mem_pattern = True
            self.graph_optimization_level = None

    class _FakeInferenceSession:
        def __init__(self, path: str, sess_options=None, providers=None) -> None:
            self.path = path

        def run(self, output_names, feeds):
            batch_n = len(feeds["input_ids"])
            return ([[1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1) for _ in range(batch_n)],)

    class _FakeVec:
        def __init__(self, rows: list[list[float]]) -> None:
            self.rows = rows
            self.shape = (len(rows), len(rows[0]) if rows else 0)

        def __truediv__(self, other):
            return self

        def __getitem__(self, idx: int):
            row = self.rows[idx]
            return types.SimpleNamespace(tobytes=lambda: pack_embedding_f32(row))

        def __matmul__(self, q_vec):
            return [sum(a * b for a, b in zip(r, q_vec.rows[0], strict=False)) for r in self.rows]

        def reshape(self, n: int, d: int):
            flat = self.rows[0]
            return _FakeVec([flat[i * d : (i + 1) * d] for i in range(n)])

    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = _FakeSessionOptions
    fake_ort.GraphOptimizationLevel = types.SimpleNamespace(ORT_ENABLE_ALL=99, ORT_ENABLE_BASIC=1)
    fake_ort.InferenceSession = _FakeInferenceSession

    fake_tok = types.ModuleType("tokenizers")
    fake_tok.Tokenizer = _FakeTokenizer

    fake_np = types.ModuleType("numpy")
    fake_np.int64 = "int64"
    fake_np.float32 = "float32"
    fake_np.array = lambda seq, dtype=None: list(seq)
    fake_np.asarray = lambda arr, dtype=None: _FakeVec(arr)
    fake_np.ascontiguousarray = lambda v, dtype=None: v
    fake_np.clip = lambda norms, a_min=None, a_max=None: norms
    fake_np.frombuffer = lambda buf, dtype=None: _FakeVec([list(struct.unpack(f"<{len(buf) // 4}f", buf))])
    fake_np.linalg = types.SimpleNamespace(
        norm=lambda v, axis=None, keepdims=False: 1.0 if axis is None else [[1.0] for _ in v.rows]
    )

    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "tokenizers", fake_tok)
    monkeypatch.setitem(sys.modules, "numpy", fake_np)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    _SESSION_CACHE.clear()

    # Missing tokenizer.json raises FileNotFoundError
    empty_eng = SemanticEmbeddingEngine(tmp_path / "missing_model_dir")
    with pytest.raises(FileNotFoundError, match="Harrier ONNX artifacts not found"):
        empty_eng._ensure_loaded()
    assert get_semantic_engine(tmp_path / "missing_eidos") is None

    # Populate tokenizer.json in m_dir and test both quantized and fp32 engines
    (m_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    eng_fp32 = SemanticEmbeddingEngine(m_dir, onnx_rel_path="onnx/model.onnx")
    assert eng_fp32.encode_texts([]) == []
    blobs_fp32 = eng_fp32.encode_texts(["hello world"], is_query=True)
    assert len(blobs_fp32) == 1 and len(blobs_fp32[0]) == HARRIER_EMBEDDING_DIM * 4
    eng_fp32._ensure_loaded()  # already loaded no-op

    eng_cached = get_semantic_engine(eidos_dir)
    assert eng_cached is not None
    assert get_semantic_engine(eidos_dir) is eng_cached

    # encode_semantic_query edge cases
    assert encode_semantic_query("", eidos_dir) is None
    assert encode_semantic_query("query text", None) is None
    _CUSTOM_ENCODE_FNS[str(eidos_dir.resolve())] = lambda _t: (_ for _ in ()).throw(RuntimeError("boom"))
    assert encode_semantic_query("query text", eidos_dir) is None
    _CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
    q_blob = encode_semantic_query("query text", eidos_dir)
    assert q_blob is not None and len(q_blob) == HARRIER_EMBEDDING_DIM * 4

    # 7. sync_spec_embeddings with encode_fn=None, _refresh_stale_embeddings_for_query,
    #    query_semantic_embeddings (NumPy BLAS + filters), and fuse_hybrid_rrf edge cases
    init_repository(tmp_path, title="sem-cov-repo")
    create_spec(eidos_dir, "domain", "DOM-SEM", title="Semantic Domain")
    cnt_p = create_spec(eidos_dir, "container", "CNT-SEM", title="Semantic Container")
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        assert _refresh_stale_embeddings_for_query(conn, None) == 0
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0  # spec_embeddings is empty

        # sync_spec_embeddings with encode_fn=None uses get_semantic_engine
        sync_out = sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=None)
        assert sync_out["encoded_entities"] >= 2

        # Mark one row stale and verify _refresh_stale_embeddings_for_query skips under contention and refreshes once unlocked
        conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale' WHERE entity_id = 'CNT-SEM';")
        conn.commit()
        with _semantic_sync_lock(eidos_dir):
            assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 1

        # query_semantic_embeddings edge cases + NumPy BLAS path
        assert query_semantic_embeddings(conn, b"") == []
        assert query_semantic_embeddings(conn, q_blob, include_types=[]) == []
        assert query_semantic_embeddings(conn, b"\x00" * 8) == []  # dimension mismatch
        blas_hits = query_semantic_embeddings(
            conn,
            [1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1),
            include_types=("tech/container", "product/domain"),
            exclude_types=("product/domain",),
        )
        assert [h["id"] for h in blas_hits] == ["CNT-SEM"]

        # fuse_hybrid_rrf edge cases
        lex_only = [{"id": "CNT-SEM", "rank": -1.0}]
        assert fuse_hybrid_rrf(lex_only, []) == lex_only
        assert fuse_hybrid_rrf(lex_only, [{"id": "DOM-SEM", "semantic_score": 0.10}], tau_min=0.50) == lex_only

        # Runtime unavailable branch in sync_spec_embeddings(encode_fn=None) and Rich CLI status markup
        monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
        with pytest.raises(RuntimeError, match="Harrier ONNX runtime or model artifacts are not available"):
            sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=None)
        from typer.testing import CliRunner

        from eidos.cli.main import app

        no_rt_out = CliRunner().invoke(app, ["index", "semantic", "status", "--path", str(eidos_dir)]).output
        assert "NO (Install eidos-ai[semantic])" in no_rt_out
    finally:
        idx.close()
        _SESSION_CACHE.clear()
        _CUSTOM_ENCODE_FNS.clear()
        _ = cnt_p, builtins


def test_partial_semantic_embeddings_fall_back_to_bm25(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-SEMANTIC-COMPLETE-RRF-GATE: data-derived SQL completeness decoupled from max_inline_refresh,
    Ctrl+C / 1-spec interruption resilience, configurable inline refresh (including 0 opt-out), PRAGMA query_only
    safety, zero detached background workers, and deterministic FTS5 BM25 fallback."""
    from eidos.core.index.graph.fts_query import execute_fts_query
    from eidos.core.index.semantic import (
        HARRIER_EMBEDDING_DIM,
        _refresh_stale_embeddings_for_query,
        get_semantic_index_status,
        is_semantic_index_complete,
        pack_embedding_f32,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    init_repository(tmp_path, title="partial-semantic-repo")
    eidos_dir = tmp_path / "eidos"
    for i in range(1, 7):
        create_spec(eidos_dir, "container", f"CNT-SVC-{i:02d}", title=f"Service Container {i:02d}")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Empty spec_embeddings -> incomplete
        assert is_semantic_index_complete(None) is False
        assert is_semantic_index_complete(conn) is False
        assert get_semantic_index_status(conn, eidos_dir)["is_complete"] is False

        unit_vec = pack_embedding_f32([1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1))

        # 2. Simulate an interrupted mid-batch sync (batch 1 commits atomically, batch 2 raises RuntimeError)
        batch_calls = 0

        def _failing_encode(texts: list[str]) -> list[bytes]:
            nonlocal batch_calls
            batch_calls += 1
            if batch_calls == 2:
                raise RuntimeError("simulated mid-sync interruption")
            return [unit_vec for _ in texts]

        with pytest.raises(RuntimeError, match="simulated mid-sync interruption"):
            sync_spec_embeddings(conn, eidos_dir, force=True, batch_size=2, encode_fn=_failing_encode)

        # Partial rows persisted from batch 1, and SQL coverage (< 85%) marks index incomplete
        partial_rows = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0]
        assert partial_rows >= 2
        assert is_semantic_index_complete(conn) is False
        assert get_semantic_index_status(conn, eidos_dir)["is_complete"] is False

        # Hybrid RRF is gated off; execute_fts_query falls back cleanly to pure FTS5 BM25
        bm25_hits = execute_fts_query(
            conn,
            "Service Container",
            limit=5,
            use_semantic=True,
            eidos_dir=eidos_dir,
            query_embedding=unit_vec,
        )
        assert bm25_hits
        assert all(hit["provenance"] == "fts_bm25" for hit in bm25_hits)
        assert all(hit["confidence"] == "observed" for hit in bm25_hits)
        assert all("semantic_score" not in hit for hit in bm25_hits)

        # 3. Complete sync cleanly -> data-derived completeness becomes True, Hybrid RRF activates
        res_ok = sync_spec_embeddings(
            conn,
            eidos_dir,
            force=False,
            batch_size=2,
            encode_fn=lambda texts: [unit_vec for _ in texts],
        )
        assert res_ok["encoded_entities"] > 0
        assert res_ok["reused_entities"] >= 2
        assert is_semantic_index_complete(conn) is True
        assert get_semantic_index_status(conn, eidos_dir)["is_complete"] is True

        hybrid_hits = execute_fts_query(
            conn,
            "Service Container",
            limit=5,
            use_semantic=True,
            eidos_dir=eidos_dir,
            query_embedding=unit_vec,
        )
        assert hybrid_hits
        assert any(hit["provenance"] in ("hybrid_rrf", "semantic_rrf") for hit in hybrid_hits)

        # 4. Ctrl+C / 1-spec interruption resilience: failing while re-encoding 1 edited spec NEVER poisons completeness
        with conn:
            conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale_ctrl_c' WHERE entity_id = 'CNT-SVC-01';")
        with pytest.raises(KeyboardInterrupt):
            sync_spec_embeddings(
                conn,
                eidos_dir,
                force=False,
                encode_fn=lambda _texts: (_ for _ in ()).throw(KeyboardInterrupt()),
            )
        assert is_semantic_index_complete(conn) is True
        sync_spec_embeddings(conn, eidos_dir, force=False, encode_fn=lambda texts: [unit_vec for _ in texts])

        # 5. Exact incremental gap boundary: missing == 10 (with >=85% or small corpus? add enough specs so >=85%!)
        #    Add enough containers first so 10 missing stays >= 85% coverage, then add 10 new specs.
        for base_i in range(7, 68):
            create_spec(eidos_dir, "container", f"CNT-BASE-{base_i:02d}", title=f"Base Container {base_i:02d}")
        idx.sync(force=False)
        sync_spec_embeddings(conn, eidos_dir, force=False, encode_fn=lambda texts: [unit_vec for _ in texts])
        for extra_i in range(1, 11):
            create_spec(eidos_dir, "container", f"CNT-INC-{extra_i:02d}", title=f"Incremental Container {extra_i:02d}")
        idx.sync(force=False)
        assert is_semantic_index_complete(conn) is True

        refreshed_10 = _refresh_stale_embeddings_for_query(conn, eidos_dir)
        assert refreshed_10 == 10
        assert get_semantic_index_status(conn, eidos_dir)["stale_or_missing_embeddings"] == 0

        # 6. Decoupled completeness with max_inline_refresh: 0:
        #    Adding 1 new spec skips inline refresh (returns 0), yet is_semantic_index_complete stays True & Hybrid RRF works!
        cfg_path = eidos_dir / "eidos.yaml"
        cfg_path.write_text(
            "version: 1\ncontext:\n  semantic:\n    max_inline_refresh: 0\n",
            encoding="utf-8",
        )
        create_spec(eidos_dir, "container", "CNT-DEC-01", title="Decoupled Container 01")
        idx.sync(force=False)
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
        assert is_semantic_index_complete(conn) is True
        st_zero = get_semantic_index_status(conn, eidos_dir)
        assert st_zero["max_inline_refresh"] == 0 and st_zero["is_complete"] is True
        hybrid_zero = execute_fts_query(
            conn,
            "Service Container",
            limit=5,
            use_semantic=True,
            eidos_dir=eidos_dir,
            query_embedding=unit_vec,
        )
        assert any(hit["provenance"] in ("hybrid_rrf", "semantic_rrf") for hit in hybrid_zero)
        cfg_path.unlink()
        sync_spec_embeddings(conn, eidos_dir, force=False, encode_fn=lambda texts: [unit_vec for _ in texts])

        # 7. Default max_inline_refresh=10 skips inline refresh when 11 specs are stale (no background worker spawned);
        #    raising context.semantic.max_inline_refresh: 12 refreshes all 11 inline.
        stale_ids = [
            r[0] for r in conn.execute("SELECT entity_id FROM spec_embeddings ORDER BY entity_id LIMIT 11;").fetchall()
        ]
        assert len(stale_ids) == 11
        with conn:
            conn.executemany(
                "UPDATE spec_embeddings SET content_sha256 = 'stale_many' WHERE entity_id = ?;",
                [(eid,) for eid in stale_ids],
            )
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0

        cfg_path.write_text(
            "version: 1\ncontext:\n  semantic:\n    max_inline_refresh: 12\n",
            encoding="utf-8",
        )
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 11
        cfg_path.unlink()

        # 8. Incomplete index (missing == 11 > _SEMANTIC_MAX_MISSING_GAP=10) falls back deterministically to BM25
        with conn:
            conn.executemany(
                "DELETE FROM spec_embeddings WHERE entity_id = ?;",
                [(eid,) for eid in stale_ids],
            )
        assert is_semantic_index_complete(conn) is False
        bm25_inc = execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
        assert bm25_inc and all(h["provenance"] == "fts_bm25" for h in bm25_inc)

        # 9. PRAGMA query_only = ON never mutates spec_embeddings even when 1 spec is stale
        sync_spec_embeddings(conn, eidos_dir, force=False, encode_fn=lambda texts: [unit_vec for _ in texts])
        with conn:
            conn.execute("UPDATE spec_embeddings SET content_sha256 = 'ro_stale' WHERE entity_id = 'CNT-SVC-01';")
        conn.execute("PRAGMA query_only = ON;")
        try:
            assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
            execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
            sha_ro = conn.execute(
                "SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CNT-SVC-01';"
            ).fetchone()[0]
            assert sha_ro == "ro_stale"
        finally:
            conn.execute("PRAGMA query_only = OFF;")

        # 10. use_semantic=False and empty spec_embeddings never trigger inline refresh
        execute_fts_query(conn, "Service Container", limit=5, use_semantic=False, eidos_dir=eidos_dir)
        assert (
            conn.execute("SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CNT-SVC-01';").fetchone()[0]
            == "ro_stale"
        )
        with conn:
            conn.execute("DELETE FROM spec_embeddings;")
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
    finally:
        idx.close()
        import eidos.core.index.graph.graph_index as gi
        import eidos.core.index.semantic as sem_mod

        gi._INDEX_INSTANCES.pop(eidos_dir.resolve(), None)
        sem_mod._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)


def test_spec_embeddings_preserved_across_schema_migration_and_invalidated_on_embedding_version_bump(
    tmp_path, monkeypatch
):
    """Verify INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION: atomic guarded spec_embeddings preservation and invalidation."""
    from eidos.core.index.graph import storage as storage_mod
    from eidos.core.index.graph.storage import (
        EMBEDDING_SCHEMA_VERSION,
        SCHEMA_VERSION,
        _is_schema_current,
        _read_metadata_value_safe,
        ensure_cache_schema,
        open_cache_connection,
    )
    from eidos.core.index.semantic import HARRIER_MODEL_ID, is_semantic_index_complete

    repo = tmp_path / "emb_mig_repo"
    eidos_dir = repo / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cnt_dir.mkdir(parents=True)
    for i in range(10):
        src_dir = repo / "src" / f"svc_{i:02d}"
        src_dir.mkdir(parents=True)
        (src_dir / "mod.py").write_text(f"def handler_{i:02d}():\n    return {i}\n", encoding="utf-8")
        (cnt_dir / f"svc-{i:02d}.adoc").write_text(
            f"""---
type: tech/container
id: CNT-ITEM-{i:02d}
title: "Service Item {i:02d}"
status: active
container_type: "service"
runtime: "Python 3.12"
source_path: "src/svc_{i:02d}"
---
= Container: Service Item {i:02d}
""",
            encoding="utf-8",
        )

    db_path = eidos_dir / ".cache" / "index.db"
    dummy_blob = b"\x00\x00\x80\x3f" * 4

    def _seed_embeddings(conn: sqlite3.Connection, count: int = 9) -> None:
        conn.executemany(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            [(f"CNT-ITEM-{i:02d}", f"sha-{i:02d}", HARRIER_MODEL_ID, dummy_blob) for i in range(count)],
        )

    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()

        # 1. Fresh DB stamps EMBEDDING_SCHEMA_VERSION, has entities.embed_sha256, and passes _is_schema_current
        assert (
            conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0]
            == EMBEDDING_SCHEMA_VERSION
            == "1"
        )
        assert SCHEMA_VERSION == "2.27.0"
        entity_cols = {r[1] for r in conn.execute("PRAGMA table_info(entities);").fetchall()}
        assert "embed_sha256" in entity_cols
        assert _is_schema_current(conn)

        # 2. One-time non-destructive adoption on current SCHEMA_VERSION (strictly missing key)
        _seed_embeddings(conn, count=9)
        conn.execute("DELETE FROM metadata WHERE key = 'embedding_schema_ver';")
        conn.commit()
        assert not _is_schema_current(conn)
        with pytest.raises(sqlite3.OperationalError):
            open_cache_connection(db_path, allow_ddl=False)

        ensure_cache_schema(conn, db_path=db_path)
        assert (
            conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0]
            == EMBEDDING_SCHEMA_VERSION
        )
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 9

        # 3. Empty string embedding_schema_ver ('') must NOT be adopted (fails closed on same SCHEMA_VERSION)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10

        # 3b. Missing embedding_schema_ver must NOT be adopted once EMBEDDING_SCHEMA_VERSION advances past "1"
        _seed_embeddings(conn, count=4)
        conn.execute("DELETE FROM metadata WHERE key = 'embedding_schema_ver';")
        conn.commit()
        monkeypatch.setattr(storage_mod, "EMBEDDING_SCHEMA_VERSION", "2")
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0] == "2"
        monkeypatch.undo()
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', ?);",
            (EMBEDDING_SCHEMA_VERSION,),
        )
        conn.commit()

        # 4. SCHEMA_VERSION 2.26.0 -> 2.27.0 migration preserves spec_embeddings intact while recreating entities with embed_sha256
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.26.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 0  # rebuilt clean
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 9  # preserved!

        idx.sync()
        # Data-derived completeness: 9/10 specs (90% >= 85%, missing=1 <= 10) is complete; 5/10 (50%) is incomplete.
        assert is_semantic_index_complete(conn) is True
        assert all(
            len(r[0]) == 64
            for r in conn.execute("SELECT embed_sha256 FROM entities WHERE type = 'tech/container';").fetchall()
        )
        conn.execute(
            "DELETE FROM spec_embeddings WHERE entity_id IN ('CNT-ITEM-05', 'CNT-ITEM-06', 'CNT-ITEM-07', 'CNT-ITEM-08');"
        )
        conn.commit()
        assert is_semantic_index_complete(conn) is False
        _seed_embeddings(conn, count=9)
        conn.commit()
        assert is_semantic_index_complete(conn) is True

        # 5. EMBEDDING_SCHEMA_VERSION mismatch on same SCHEMA_VERSION drops only spec_embeddings
        idx.sync()
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.commit()
        with pytest.raises(sqlite3.OperationalError):
            open_cache_connection(db_path, allow_ddl=False)
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10

        # 6. EMBEDDING_SCHEMA_VERSION mismatch + SCHEMA_VERSION mismatch drops spec_embeddings cleanly
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0

        # 7. Incompatible spec_embeddings schema (missing PRIMARY KEY on same version, wrong type on cross version)
        idx.sync()
        conn.execute("DROP TABLE spec_embeddings;")
        conn.execute(
            "CREATE TABLE spec_embeddings (entity_id TEXT, content_sha256 TEXT NOT NULL, model_id TEXT NOT NULL, embedding BLOB NOT NULL);"
        )
        _seed_embeddings(conn, count=3)
        conn.commit()
        assert not _is_schema_current(conn)
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10
        assert _is_schema_current(conn)

        conn.execute("DROP TABLE spec_embeddings;")
        conn.execute(
            "CREATE TABLE spec_embeddings (entity_id TEXT PRIMARY KEY, content_sha256 TEXT NOT NULL, model_id TEXT NOT NULL, embedding TEXT NOT NULL);"
        )
        conn.execute("INSERT INTO spec_embeddings VALUES ('CNT-ITEM-00', 'sha-00', 'm', 'not-a-blob');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert _is_schema_current(conn)

        # 8. Partial managed-table subset (user_tables < _MANAGED_TABLES) + extra unmanaged table guards
        idx.sync()
        _seed_embeddings(conn, count=4)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert _is_schema_current(conn)

        # Partial subset with missing spec_embeddings recreates spec_embeddings cleanly
        conn.execute("DROP TABLE spec_embeddings;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert _is_schema_current(conn)

        # Partial subset + extra unmanaged table simultaneously drops extra table while preserving valid spec_embeddings
        _seed_embeddings(conn, count=5)
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.execute('CREATE TABLE "legacy-extra" (x TEXT);')
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        tables_now = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
        assert "legacy-extra" not in tables_now
        assert "memory_freshness_cache" in tables_now
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 5

        # 9. Unversioned legacy SCHEMA_VERSION mismatch & ancient metadata lacking (key, value) fail closed
        conn.execute("DELETE FROM metadata WHERE key = 'embedding_schema_ver';")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0

        _seed_embeddings(conn, count=3)
        conn.execute("DROP TABLE metadata;")
        conn.execute("CREATE TABLE metadata (legacy_col TEXT);")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert _is_schema_current(conn)

        # 10. Atomic rollback on mid-migration failure leaves spec_embeddings and metadata intact
        idx.sync()
        _seed_embeddings(conn, count=6)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        monkeypatch.setattr(
            storage_mod,
            "_CACHE_SCHEMA_STATEMENTS",
            (*storage_mod._CACHE_SCHEMA_STATEMENTS, "CREATE TABLE INVALID SYNTAX ("),
        )
        with pytest.raises(sqlite3.OperationalError):
            ensure_cache_schema(conn, db_path=db_path)
        monkeypatch.undo()
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 6
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.22.0"

        # Short-circuit check: migrating cleanly and re-invoking _apply_cache_schema_ddl performs zero writes
        storage_mod._apply_cache_schema_ddl(conn)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 6
        storage_mod._apply_cache_schema_ddl(conn)

        # 11. Post-migration orphan pruning deletes only removed specs across a SCHEMA_VERSION bump
        (cnt_dir / "svc-00.adoc").unlink()
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 6
        idx.sync()
        remaining_ids = {r[0] for r in conn.execute("SELECT entity_id FROM spec_embeddings;").fetchall()}
        assert remaining_ids == {f"CNT-ITEM-{i:02d}" for i in range(1, 6)}

        # 12. _read_metadata_value_safe propagates transient/corrupt OperationalErrors (only missing column/table returns None)
        class _RaisingConn:
            def __init__(self, msg: str) -> None:
                self._msg = msg

            def execute(self, *_args, **_kwargs):
                raise sqlite3.OperationalError(self._msg)

        for err_text in (
            "database disk image is malformed",
            "database is locked",
            "database schema has changed",
        ):
            with pytest.raises(sqlite3.OperationalError, match=err_text):
                _read_metadata_value_safe(_RaisingConn(err_text), "schema_version")
        assert _read_metadata_value_safe(_RaisingConn("no such column: key"), "schema_version") is None
        assert _read_metadata_value_safe(_RaisingConn("no such table: metadata"), "schema_version") is None
    finally:
        idx.close()

    # 13. Genuine SQLITE_NOTADB corruption still unlinks and rebuilds index.db cleanly
    db_path.write_bytes(b"corrupted non-sqlite header bytes")
    recovered = open_cache_connection(db_path)
    try:
        assert (
            recovered.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0]
            == EMBEDDING_SCHEMA_VERSION
        )
        assert recovered.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
    finally:
        recovered.close()


def test_semantic_status_cli_doctor_progress_cb_and_windows_blocking_lock(tmp_path: Path, monkeypatch) -> None:
    """Verify config-aware max_inline_refresh hints in CLI status/doctor, explicit progress_cb, and Windows LK_NBLCK retry."""
    import errno
    import json
    import struct
    import types

    from typer.testing import CliRunner

    import eidos.core.index.graph.storage as storage_mod
    import eidos.core.index.semantic as sem_mod
    from eidos.cli.doctor_commands import _check_semantic_index
    from eidos.cli.main import app
    from eidos.core.index.semantic import (
        HARRIER_EMBEDDING_DIM,
        get_semantic_index_status,
        pack_embedding_f32,
        resolve_semantic_model_dir,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "sem_status_repo"
    init_repository(repo, title="Semantic Status Repo")
    eidos_dir = repo / "eidos"
    db_path = eidos_dir / ".cache" / "index.db"

    model_dir = resolve_semantic_model_dir(eidos_dir)
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "onnx" / "model_quantized.onnx").write_bytes(b"q")
    (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"qd")
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        sem_mod,
        "is_semantic_runtime_available",
        lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
    )

    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Explicit progress_cb receives sync_start, batch_start, and batch_done events
        events: list[str] = []
        unit_vec = pack_embedding_f32([1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1))
        sync_spec_embeddings(
            conn,
            eidos_dir,
            force=True,
            encode_fn=lambda texts: [unit_vec for _ in texts],
            progress_cb=lambda ev: events.append(str(ev.get("phase"))),
        )
        assert "sync_start" in events and "batch_start" in events and events[-1] == "batch_done"

        # 2. get_semantic_index_status exposes max_inline_refresh (no last_sync_error / last_sync_error_log)
        (eidos_dir / "eidos.yaml").write_text(
            "version: 1\ncontext:\n  semantic:\n    max_inline_refresh: 0\n",
            encoding="utf-8",
        )
        st = get_semantic_index_status(conn, eidos_dir)
        assert st["max_inline_refresh"] == 0
        assert "last_sync_error" not in st and "last_sync_error_log" not in st

        # Mark 1 row stale with max_inline_refresh: 0 -> CLI status & doctor recommend eidos index sync (not auto-refresh)
        first_id = conn.execute("SELECT entity_id FROM spec_embeddings LIMIT 1;").fetchone()[0]
        conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale_zero' WHERE entity_id = ?;", (first_id,))
        conn.commit()

        runner = CliRunner()
        res_status_json = runner.invoke(app, ["index", "status", "-p", str(eidos_dir), "--json"])
        assert res_status_json.exit_code == 0, res_status_json.output
        payload_status = json.loads(res_status_json.output)
        assert payload_status["semantic"]["max_inline_refresh"] == 0
        assert "last_sync_error" not in payload_status["semantic"]

        res_status_rich = runner.invoke(app, ["index", "status", "-p", str(eidos_dir)])
        assert res_status_rich.exit_code == 0, res_status_rich.output
        assert "run 'eidos index semantic sync'" in " ".join(res_status_rich.output.replace("│", " ").split())

        res_sem_rich = runner.invoke(app, ["index", "semantic", "status", "-p", str(eidos_dir)])
        assert res_sem_rich.exit_code == 0, res_sem_rich.output
        assert "Inline Refresh Cap:" in res_sem_rich.output

        # 3. Verify doctor _check_semantic_index covers unavailable and every semantic state & stale cap branch
        assert _check_semantic_index(None, repo)["status"] == "unavailable"
        stale_inline = _check_semantic_index(
            {
                "state": "stale",
                "fresh_entities": 8,
                "total_embeddable_entities": 10,
                "stale_or_missing_entities": 2,
                "max_inline_refresh": 10,
            },
            repo,
        )
        assert stale_inline["status"] == "stale" and "refreshes inline on next semantic query" in stale_inline["detail"]

        stale_over = _check_semantic_index(
            {
                "state": "stale",
                "fresh_entities": 8,
                "total_embeddable_entities": 20,
                "stale_or_missing_entities": 12,
                "max_inline_refresh": 10,
            },
            repo,
        )
        assert stale_over["status"] == "stale" and "run 'eidos index semantic sync'" in stale_over["detail"]

        stale_zero = _check_semantic_index(
            {
                "state": "stale",
                "fresh_entities": 9,
                "total_embeddable_entities": 10,
                "stale_or_missing_entities": 1,
                "max_inline_refresh": 0,
            },
            repo,
        )
        assert stale_zero["status"] == "stale" and "run 'eidos index semantic sync'" in stale_zero["detail"]

        for state_name in (
            "ready",
            "syncing",
            "incomplete",
            "not_synced",
            "not_provisioned",
            "not_installed",
            "disabled",
        ):
            chk = _check_semantic_index(
                {
                    "state": state_name,
                    "fresh_entities": 2,
                    "total_embeddable_entities": 4,
                    "stale_or_missing_entities": 2,
                    "max_inline_refresh": 10,
                },
                repo,
            )
            assert chk["status"] == state_name and chk["ok"] is True

        # 4. Verify Windows blocking _acquire_os_file_lock retries LK_NBLCK cleanly instead of hitting 10s LK_LOCK timeout
        attempts = {"n": 0}
        sleeps: list[float] = []

        def _fake_locking(_fd: int, mode: int, _nbytes: int) -> None:
            assert mode == 2  # LK_NBLCK
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise OSError(errno.EACCES, "locked")

        fake_msvcrt = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=_fake_locking)
        lock_probe = tmp_path / "win_retry.lock"
        fd = os.open(str(lock_probe), os.O_CREAT | os.O_RDWR, 0o666)
        try:
            with monkeypatch.context() as mp:
                mp.setattr(storage_mod.os, "name", "nt")
                mp.setitem(sys.modules, "msvcrt", fake_msvcrt)
                mp.setattr(storage_mod.time, "sleep", lambda d: sleeps.append(d))
                assert storage_mod._acquire_os_file_lock(fd, blocking=True) is True
                assert attempts["n"] == 3 and len(sleeps) == 2

                # Non-blocking returns False immediately on contention
                attempts["n"] = 0
                sleeps.clear()
                assert storage_mod._acquire_os_file_lock(fd, blocking=False) is False
                assert attempts["n"] == 1 and sleeps == []

                # Unexpected OSError (e.g. EBADF) propagates immediately without infinite spin
                def _ebadf_locking(_fd: int, _mode: int, _nbytes: int) -> None:
                    raise OSError(errno.EBADF, "bad fd")

                mp.setattr(fake_msvcrt, "locking", _ebadf_locking)
                with pytest.raises(OSError):
                    storage_mod._acquire_os_file_lock(fd, blocking=True)
        finally:
            os.close(fd)
        _ = struct
    finally:
        idx.close()


def test_index_sync_non_json_prints_semantic_error_warning(tmp_path: Path, monkeypatch) -> None:
    """Verify non-JSON `eidos index sync` surfaces semantic sync exceptions instead of swallowing them silently."""
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "sync_err_repo"
    init_repository(repo, title="Sync Err Repo")
    eidos_dir = repo / "eidos"

    monkeypatch.setattr(
        ArchitecturalIndex,
        "get_semantic_status",
        lambda self: {"runtime_available": True, "model_ready": True, "stale_or_missing_embeddings": 3},
    )

    def _boom(self, force: bool = False, progress_cb=None):
        raise RuntimeError("ONNX session exploded at [/model/st/0]")

    monkeypatch.setattr(ArchitecturalIndex, "sync_semantic", _boom)

    runner = CliRunner()
    res = runner.invoke(app, ["index", "sync", "-p", str(eidos_dir)])
    assert res.exit_code == 0, res.output
    assert "Semantic sync failed" in res.output
    assert "[/model/st/0]" in res.output


def _build_synthetic_harrier_onnx_bytes() -> bytes:
    """Build a valid ~8.8 KiB ONNX opset-13 model matching Harrier's exact I/O and GQA dummy-output contract."""
    import numpy as np

    def _varint(n: int) -> bytes:
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            if n:
                out.append(b | 0x80)
            else:
                out.append(b)
                break
        return bytes(out)

    def _tag(field: int, wt: int) -> bytes:
        return _varint((field << 3) | wt)

    def _bytes_field(field: int, data: bytes) -> bytes:
        return _tag(field, 2) + _varint(len(data)) + data

    def _str_field(field: int, s: str) -> bytes:
        return _bytes_field(field, s.encode("utf-8"))

    def _int_field(field: int, v: int) -> bytes:
        return _tag(field, 0) + _varint(v)

    def _attr_int(name: str, v: int) -> bytes:
        return _str_field(1, name) + _int_field(3, v) + _int_field(20, 2)

    def _node(op_type: str, inputs: list[str], outputs: list[str], name: str, attrs: list[bytes] = ()) -> bytes:
        buf = b"".join(_str_field(1, i) for i in inputs)
        buf += b"".join(_str_field(2, o) for o in outputs)
        buf += _str_field(3, name) + _str_field(4, op_type)
        buf += b"".join(_bytes_field(5, a) for a in attrs)
        return buf

    def _value_info(name: str, elem_type: int, dims: list[int | str]) -> bytes:
        dim_msgs = [_bytes_field(1, _int_field(1, d) if isinstance(d, int) else _str_field(2, d)) for d in dims]
        tensor_type = _int_field(1, elem_type) + _bytes_field(2, b"".join(dim_msgs))
        return _str_field(1, name) + _bytes_field(2, _bytes_field(1, tensor_type))

    def _tensor_init(name: str, elem_type: int, dims: list[int], raw_data: bytes) -> bytes:
        return (
            b"".join(_int_field(1, d) for d in dims)
            + _int_field(2, elem_type)
            + _str_field(8, name)
            + _bytes_field(9, raw_data)
        )

    weights = np.zeros((2, 1024), dtype=np.float32)
    weights[0, 0] = 1.0
    weights[1, 1] = 10.0
    axes_1 = np.array([1], dtype=np.int64)
    zero_ratio = np.array(0.0, dtype=np.float32)

    nodes = [
        _node("Cast", ["input_ids"], ["ids_f"], "cast_ids", [_attr_int("to", 1)]),
        _node("Cast", ["attention_mask"], ["mask_f"], "cast_mask", [_attr_int("to", 1)]),
        _node("Mul", ["ids_f", "mask_f"], ["masked_ids"], "mul_mask"),
        _node("ReduceSum", ["masked_ids", "axes_1"], ["f0"], "sum_ids", [_attr_int("keepdims", 1)]),
        _node("ReduceSum", ["mask_f", "axes_1"], ["f1"], "sum_mask", [_attr_int("keepdims", 1)]),
        _node("Concat", ["f0", "f1"], ["feats"], "concat_feats", [_attr_int("axis", 1)]),
        _node("MatMul", ["feats", "W"], ["raw_emb"], "proj_emb"),
        _node("Dropout", ["raw_emb", "zero_ratio"], ["sentence_embedding", "/layer0/present_k_dummy"], "drop_gqa"),
    ]
    inits = [
        _tensor_init("W", 1, [2, 1024], weights.tobytes()),
        _tensor_init("axes_1", 7, [1], axes_1.tobytes()),
        _tensor_init("zero_ratio", 1, [], zero_ratio.tobytes()),
    ]
    inputs = [
        _value_info("input_ids", 7, ["batch", "seq"]),
        _value_info("attention_mask", 7, ["batch", "seq"]),
    ]
    outputs = [
        _value_info("sentence_embedding", 1, ["batch", 1024]),
    ]
    graph = (
        b"".join(_bytes_field(1, n) for n in nodes)
        + _str_field(2, "synthetic_harrier")
        + b"".join(_bytes_field(5, i) for i in inits)
        + b"".join(_bytes_field(11, x) for x in inputs)
        + b"".join(_bytes_field(12, o) for o in outputs)
    )
    opset = _str_field(1, "") + _int_field(2, 13)
    return _int_field(1, 7) + _bytes_field(7, graph) + _bytes_field(8, opset)


def test_real_onnx_runtime_end_to_end_sync_and_inline_refresh(tmp_path: Path, monkeypatch) -> None:
    """Exercise real onnxruntime + tokenizers + numpy end-to-end (pruning, sync, cosine search, and query-time inline refresh)."""
    np = pytest.importorskip("numpy")
    pytest.importorskip("onnxruntime")
    tokenizers = pytest.importorskip("tokenizers")

    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace

    from eidos.core.index.semantic import (
        _SESSION_CACHE,
        encode_semantic_query,
        get_semantic_index_status,
        query_semantic_embeddings,
        resolve_semantic_model_dir,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    _ = tokenizers  # imported via importorskip
    repo = tmp_path / "real_onnx_repo"
    init_repository(repo, title="Real ONNX Repo")
    eidos_dir = repo / "eidos"
    db_path = eidos_dir / ".cache" / "index.db"

    cap_billing = create_spec(eidos_dir, "capability", "CAP-BILLING", title="billing invoice")
    cap_billing.write_text(
        cap_billing.read_text(encoding="utf-8") + "\nbilling invoice payment\n",
        encoding="utf-8",
    )
    cap_oauth = create_spec(eidos_dir, "capability", "CAP-OAUTH", title="oauth token")
    cap_oauth.write_text(
        cap_oauth.read_text(encoding="utf-8") + "\noauth token jwt session\n",
        encoding="utf-8",
    )

    model_dir = resolve_semantic_model_dir(eidos_dir)
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "onnx" / "model_quantized.onnx").write_bytes(_build_synthetic_harrier_onnx_bytes())
    (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"unused")

    vocab = {
        "<unk>": 1,
        "billing": 2,
        "invoice": 3,
        "payment": 4,
        "oauth": 60,
        "token": 70,
        "jwt": 80,
        "session": 90,
        "<|endoftext|>": 151643,
    }
    tok = Tokenizer(WordLevel(vocab=vocab, unk_token="<unk>"))
    tok.pre_tokenizer = Whitespace()
    tok.save(str(model_dir / "tokenizer.json"))

    cache_key = (str(model_dir.resolve()), "onnx/model_quantized.onnx")
    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Real unmocked foreground sync through onnxruntime + tokenizers + GQA protobuf pruner
        res = sync_spec_embeddings(conn, eidos_dir, force=True)
        assert res["encoded_entities"] >= 3
        assert (model_dir / "onnx" / "model_quantized.pruned.onnx").is_file()

        st = get_semantic_index_status(conn, eidos_dir)
        assert st["state"] == "ready"
        assert st["stale_or_missing_entities"] == 0

        # Verify persisted SQLite BLOBs are finite, unit-norm 1,024-dim float32 vectors
        rows = conn.execute("SELECT entity_id, embedding FROM spec_embeddings;").fetchall()
        assert len(rows) >= 3
        for row in rows:
            blob = row["embedding"]
            assert len(blob) == 1024 * 4
            vec = np.frombuffer(blob, dtype=np.float32)
            assert np.all(np.isfinite(vec))
            assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-4

        # 2. Real unmocked query encoding + right-padding mask verification + cosine scan + Hybrid RRF search
        from eidos.core.index.semantic import get_semantic_engine

        live_engine = get_semantic_engine(eidos_dir)
        assert live_engine is not None
        padded_blobs = live_engine.encode_texts(["billing", "billing invoice payment oauth token jwt session"])
        assert len(padded_blobs) == 2
        v_short = np.frombuffer(padded_blobs[0], dtype=np.float32)
        v_single = np.frombuffer(live_engine.encode_texts(["billing"])[0], dtype=np.float32)
        # Right-padded tokens (pad_id=151643) must be masked out identically to an unpadded single-item batch
        assert float(np.dot(v_short, v_single)) > 0.9999

        q_blob = encode_semantic_query("billing invoice", eidos_dir)
        assert q_blob is not None and len(q_blob) == 1024 * 4
        sem_hits = query_semantic_embeddings(conn, q_blob, limit=10, tau_min=0.0)
        scores_by_id = {h["id"]: h["semantic_score"] for h in sem_hits}
        assert scores_by_id["CAP-BILLING"] > scores_by_id["CAP-OAUTH"]

        hybrid_hits = idx.query_fts("billing invoice", use_semantic=True)
        assert hybrid_hits and hybrid_hits[0]["id"] == "CAP-BILLING"

        # 3. Real unmocked query-time inline refresh re-embeds a modified spec synchronously
        cap_oauth.write_text(
            cap_oauth.read_text(encoding="utf-8") + "\noauth token jwt refreshed\n",
            encoding="utf-8",
        )
        idx.sync(force=True)
        assert get_semantic_index_status(conn, eidos_dir)["stale_or_missing_entities"] == 1

        refreshed_hits = idx.query_fts("oauth token", use_semantic=True)
        assert refreshed_hits
        final_st = get_semantic_index_status(conn, eidos_dir)
        assert final_st["state"] == "ready", final_st
        assert final_st["stale_or_missing_entities"] == 0
    finally:
        _SESSION_CACHE.pop(cache_key, None)
        idx.close()


def test_stale_recycled_pid_in_unlocked_semantic_lock_does_not_report_syncing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unlocked semantic_sync.lock containing a stale recycled live PID must not stick status at SYNCING."""
    import sqlite3
    import struct

    import eidos.core.index.semantic as sem_mod
    from eidos.core.index.graph.storage import ensure_cache_schema
    from eidos.core.index.semantic import (
        _is_semantic_sync_locked_by_other,
        _semantic_sync_lock,
        get_semantic_index_status,
        resolve_semantic_model_dir,
    )

    eidos_dir = tmp_path / "eidos"
    cache_dir = eidos_dir / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cache_dir / "semantic_sync.lock"

    # 1. Simulate a crashed/OOM-killed process whose PID was later recycled by an unrelated live process (os.getppid())
    other_live_pid = os.getppid()
    assert other_live_pid > 0 and other_live_pid != os.getpid()
    lock_path.write_text(f"{other_live_pid}\n", encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    # End-to-end get_semantic_index_status must report incomplete (NOT syncing)
    model_dir = resolve_semantic_model_dir(eidos_dir)
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    (model_dir / "onnx" / "model_quantized.onnx").write_bytes(b"q")
    (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"qd")
    monkeypatch.setattr(
        sem_mod,
        "is_semantic_runtime_available",
        lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
    )
    monkeypatch.setattr(sem_mod, "resolve_semantic_model_dir", lambda _d: model_dir)

    conn = sqlite3.connect(":memory:")
    try:
        ensure_cache_schema(conn)
        # Insert 12 specs (leaving embed_sha256='' to also exercise empty-hash SQL fallback), embed only 1 -> incomplete
        for i in range(12):
            eid = f"CMP-STALE-{i:02d}"
            conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES (?, 'tech/component', ?, 'active', 'DOM-TEST', 'eidos/a.adoc', '{}');",
                (eid, f"Component {i}"),
            )
            conn.execute(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) "
                "VALUES (?, ?, '', 'body', '', '');",
                (eid, f"Component {i}"),
            )
        conn.execute(
            "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            ("CMP-STALE-00", "old", sem_mod.HARRIER_MODEL_ID, struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)),
        )
        conn.commit()

        st = get_semantic_index_status(conn, eidos_dir)
        assert st["sync_in_progress"] is False
        assert st["state"] == "incomplete", st
        assert st["stale_or_missing_entities"] == 12
    finally:
        conn.close()

    # 2. Active OS lock held by _semantic_sync_lock MUST report True
    with _semantic_sync_lock(eidos_dir):
        assert _is_semantic_sync_locked_by_other(eidos_dir) is True
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    # 3. POSIX flock EAGAIN vs EOPNOTSUPP handling in _is_semantic_sync_locked_by_other
    if os.name != "nt":
        import errno
        import fcntl

        lock_path.write_text(f"{other_live_pid}\n", encoding="utf-8")
        with monkeypatch.context() as mp:
            mp.setattr(
                fcntl,
                "flock",
                lambda *_a: (_ for _ in ()).throw(OSError(errno.EAGAIN, "temporarily unavailable")),
            )
            assert _is_semantic_sync_locked_by_other(eidos_dir) is True
        with monkeypatch.context() as mp:
            mp.setattr(
                fcntl,
                "flock",
                lambda *_a: (_ for _ in ()).throw(OSError(errno.EOPNOTSUPP, "unsupported")),
            )
            assert _is_semantic_sync_locked_by_other(eidos_dir) is False


def test_embed_sha256_parity_across_specs_invariants_memories_and_empty_hash_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pure-stdlib verification of entities.embed_sha256 parity, model_id completeness, TOCTOU guards, and fallbacks."""  # eidos:fixture
    import sqlite3

    import eidos.core.index.semantic as sem_mod
    from eidos.core.index.graph.storage import ensure_cache_schema
    from eidos.core.index.semantic import HARRIER_MODEL_ID, is_semantic_index_complete, sync_spec_embeddings
    from eidos.core.index.semantic.model import build_spec_embedding_doc_and_sha256
    from eidos.core.index.semantic.sync import (
        _collect_pending_spec_records,
        _query_embeddable_freshness_counts,
        _refresh_stale_embeddings_for_query,
        _semantic_sync_lock,
    )
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    repo = tmp_path / "hash_parity_repo"
    init_repository(repo, title="Hash Parity Repo")
    eidos_dir = repo / "eidos"

    cap_path = create_spec(eidos_dir, "capability", "CAP-PARITY", title="CamelCase PaymentGateway")
    cap_path.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-PARITY\n"
        "title: CamelCase PaymentGateway\n"
        "status: active\n"
        "technical:\n"
        "  invariants:\n"
        "    - id: INV-PARITY-CHECK\n"
        "      rule: 'Enforce snake_case_token validation across PaymentGateway'\n"
        "      test_binding: 'tests/test_semantic_index.py::test_embed_sha256_parity_across_specs_invariants_memories_and_empty_hash_fallback'\n"
        "---\n"
        "= Capability: CamelCase PaymentGateway\n\n"
        "== Job To Be Done (JTBD)\n"
        "Verify hash_parity_engine stability.\n",
        encoding="utf-8",
    )
    mem_dir = eidos_dir / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    (mem_dir / "mem-archived.adoc").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-ARCHIVED-TEST\n"
        "title: Archived Note\n"
        "category: feedback\n"
        "status: archived\n"
        "summary: Retired operational note\n"
        "---\n"
        "= Memory: Archived Note\n",
        encoding="utf-8",
    )
    dlt_dir = eidos_dir / "deltas"
    dlt_dir.mkdir(parents=True, exist_ok=True)
    (dlt_dir / "dlt-2026-999.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-999\ntitle: Sample Delta\nstatus: proposed\n"
        "intent:\n  kind: enabler\n  motivation: test\nmutations: []\n---\n= Delta\n",
        encoding="utf-8",
    )
    exp_dir = eidos_dir / "explorations"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "exp-2026-999.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-999\ntitle: Sample Spike\nstatus: active\n---\n= Spike\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # 1. Byte-for-byte parity for both regular capability spec AND child invariant
        for target_id in ("CAP-PARITY", "INV-PARITY-CHECK"):
            row = conn.execute(
                "SELECT e.type, e.title, e.domain, e.embed_sha256, f.jtbd_or_rule, f.body_text "
                "FROM entities e JOIN specs_fts f ON f.entity_id = e.id WHERE e.id = ?;",
                (target_id,),
            ).fetchone()
            assert row is not None
            _, expected_sha = build_spec_embedding_doc_and_sha256(
                entity_id=target_id,
                entity_type=row["type"],
                title=row["title"],
                domain=row["domain"] or "",
                jtbd_or_rule=row["jtbd_or_rule"],
                body_text=row["body_text"],
            )
            assert row["embed_sha256"] == expected_sha and len(expected_sha) == 64

        # Non-embeddable entities (archived memory, delta/mutation, product/exploration) store empty embed_sha256
        for non_emb_id in ("MEM-ARCHIVED-TEST", "DLT-2026-999", "EXP-2026-999"):
            ne_row = conn.execute("SELECT embed_sha256 FROM entities WHERE id = ?;", (non_emb_id,)).fetchone()
            assert ne_row is not None and ne_row["embed_sha256"] == ""

        # 2. Syncing embeddings, explicit model_id completeness check, and warm-path fast short-circuit
        unit_vec = b"\x00\x00\x80\x3f" * 4
        sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=lambda texts: [unit_vec for _ in texts])
        total, covered, fresh = _query_embeddable_freshness_counts(conn, model_id=HARRIER_MODEL_ID)
        assert total > 0 and covered == total and fresh == total
        assert is_semantic_index_complete(conn, model_id=HARRIER_MODEL_ID) is True
        assert is_semantic_index_complete(conn, model_id="other/model") is False

        # Warm-cache path (stale_count == 0) returns 0 before probing lockfile or engine
        assert (
            _refresh_stale_embeddings_for_query(
                conn,
                eidos_dir,
                _is_locked_fn=lambda _d: (_ for _ in ()).throw(AssertionError("lock probe should not run when fresh")),
                _get_engine_fn=lambda _d: (_ for _ in ()).throw(
                    AssertionError("engine lookup should not run when fresh")
                ),
            )
            == 0
        )
        # Explicit max_stale=0 short-circuits cleanly
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir, max_stale=0) == 0

        # 3. TOCTOU guards: _non_blocking_lock skips when contended, and _max_pending aborts when pending > cap
        class _NeverEncodeEngine:
            def encode_texts(self, texts: list[str], *, is_query: bool = False) -> list[bytes]:
                raise AssertionError("encode_texts must not run when TOCTOU guard short-circuits")

        conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale_toctou' WHERE entity_id = 'CAP-PARITY';")
        conn.commit()
        with _semantic_sync_lock(eidos_dir) as held:
            assert held is True
            with _semantic_sync_lock(eidos_dir, non_blocking=True) as second_acq:
                assert second_acq is False
            contended_res = sem_mod._semantic_sync.sync_spec_embeddings(
                conn,
                eidos_dir,
                force=False,
                _get_engine_fn=lambda _d: _NeverEncodeEngine(),
                _non_blocking_lock=True,
                _max_pending=10,
            )
            assert contended_res["encoded_entities"] == 0

        capped_res = sem_mod._semantic_sync.sync_spec_embeddings(
            conn,
            eidos_dir,
            force=False,
            _get_engine_fn=lambda _d: _NeverEncodeEngine(),
            _non_blocking_lock=True,
            _max_pending=0,
        )
        assert capped_res["encoded_entities"] == 0

        # 4. ArchitecturalIndex.setup_semantic forwards progress_cb cleanly
        seen_cb: list[object] = []
        with monkeypatch.context() as mp:
            mp.setattr(
                sem_mod,
                "setup_semantic_model",
                lambda ed, variant=None, force=False, progress_cb=None: (
                    seen_cb.append(progress_cb) or {"variant": variant or "quantized", "downloaded": [], "skipped": []}
                ),
            )
            sentinel_cb = lambda _ev: None  # noqa: E731
            idx.setup_semantic(variant="quantized", progress_cb=sentinel_cb)
            assert seen_cb == [sentinel_cb]

        # 5. Small-corpus exact 85% completeness boundaries, sqlite3.Error handler, empty DB,
        #    raw-SQL empty-hash fallback (fresh + stale), and legacy table missing embed_sha256 fallback
        raw_conn = sqlite3.connect(":memory:")
        try:
            # Missing tables -> sqlite3.Error -> False
            assert is_semantic_index_complete(raw_conn) is False

            ensure_cache_schema(raw_conn)
            # Empty embeddable set -> (0, [], 0)
            assert _collect_pending_spec_records(raw_conn, force=False) == (0, [], 0)

            # Seed 1 raw entity with embed_sha256='' -> fresh when hash matches, stale when mismatched
            raw_conn.execute(
                "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                "VALUES ('CMP-RAW', 'tech/component', 'Raw Fixture', 'active', 'DOM-A', 'eidos/raw.adoc', '{}');"
            )
            raw_conn.execute(
                "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) "
                "VALUES ('CMP-RAW', 'Raw Fixture', '', 'Raw body text', '', '');"
            )
            _, raw_sha = build_spec_embedding_doc_and_sha256(
                entity_id="CMP-RAW",
                entity_type="tech/component",
                title="Raw Fixture",
                domain="DOM-A",
                jtbd_or_rule="",
                body_text="Raw body text",
            )
            raw_conn.execute(
                "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
                ("CMP-RAW", raw_sha, HARRIER_MODEL_ID, unit_vec),
            )
            raw_conn.commit()
            assert _query_embeddable_freshness_counts(raw_conn, model_id=HARRIER_MODEL_ID) == (1, 1, 1)
            assert _collect_pending_spec_records(raw_conn, force=False) == (1, [], 1)

            raw_conn.execute("UPDATE spec_embeddings SET content_sha256 = 'mismatch' WHERE entity_id = 'CMP-RAW';")
            raw_conn.commit()
            assert _query_embeddable_freshness_counts(raw_conn, model_id=HARRIER_MODEL_ID) == (1, 1, 0)
            total_stale, pending_stale, reused_stale = _collect_pending_spec_records(raw_conn, force=False)
            assert total_stale == 1 and len(pending_stale) == 1 and reused_stale == 0

            # Exact 85% boundaries: 5/6 (83.3%) -> False, 6/7 (85.7%) -> True, 17/20 (85.0%) -> True
            for total_n, cov_n, expected_complete in ((6, 5, False), (7, 6, True), (20, 17, True)):
                raw_conn.execute("DELETE FROM entities;")
                raw_conn.execute("DELETE FROM specs_fts;")
                raw_conn.execute("DELETE FROM spec_embeddings;")
                for i in range(total_n):
                    eid = f"CMP-B-{i:02d}"
                    raw_conn.execute(
                        "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) "
                        "VALUES (?, 'tech/component', ?, 'active', 'DOM-A', 'eidos/b.adoc', '{}');",
                        (eid, f"Comp {i}"),
                    )
                    raw_conn.execute(
                        "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, keywords, symbols) "
                        "VALUES (?, ?, '', '', '', '');",
                        (eid, f"Comp {i}"),
                    )
                    if i < cov_n:
                        raw_conn.execute(
                            "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, 's', ?, ?);",
                            (eid, HARRIER_MODEL_ID, unit_vec),
                        )
                raw_conn.commit()
                assert is_semantic_index_complete(raw_conn) is expected_complete
                assert is_semantic_index_complete(raw_conn, model_id=HARRIER_MODEL_ID) is expected_complete
        finally:
            raw_conn.close()

        # Legacy SQLite DB whose entities table lacks embed_sha256 column exercises OperationalError fallback cleanly
        legacy_conn = sqlite3.connect(":memory:")
        try:
            legacy_conn.execute(
                "CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT, title TEXT, status TEXT, domain TEXT, file_path TEXT, data_json TEXT);"
            )
            legacy_conn.execute(
                "CREATE VIRTUAL TABLE specs_fts USING fts5(entity_id UNINDEXED, title, jtbd_or_rule, body_text, keywords, symbols);"
            )
            legacy_conn.execute(
                "CREATE TABLE spec_embeddings (entity_id TEXT PRIMARY KEY, content_sha256 TEXT NOT NULL, model_id TEXT NOT NULL, embedding BLOB NOT NULL);"
            )
            legacy_conn.execute(
                "INSERT INTO entities VALUES ('CMP-LEG', 'tech/component', 'Legacy Comp', 'active', 'DOM-A', 'eidos/leg.adoc', '{}');"
            )
            legacy_conn.execute("INSERT INTO specs_fts VALUES ('CMP-LEG', 'Legacy Comp', '', 'body', '', '');")
            _, leg_sha = build_spec_embedding_doc_and_sha256(
                entity_id="CMP-LEG",
                entity_type="tech/component",
                title="Legacy Comp",
                domain="DOM-A",
                jtbd_or_rule="",
                body_text="body",
            )
            legacy_conn.execute(
                "INSERT INTO spec_embeddings VALUES ('CMP-LEG', ?, ?, ?);",
                (leg_sha, HARRIER_MODEL_ID, unit_vec),
            )
            legacy_conn.commit()
            assert _query_embeddable_freshness_counts(legacy_conn, model_id=HARRIER_MODEL_ID) == (1, 1, 1)
            assert _collect_pending_spec_records(legacy_conn, force=False) == (1, [], 1)
        finally:
            legacy_conn.close()
    finally:
        idx.close()


def test_track4_semantic_model_id_post_migration_fresh_path_and_delta_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Track 4 fixes: post-migration not_synced telemetry, model_id isolation, zero eidos.yaml I/O on fresh queries, and unambiguous DLT-2026-226/230 prefixes."""
    import sqlite3
    import struct

    from eidos.core.index import semantic as sem_mod
    from eidos.core.index.graph.storage import ensure_cache_schema
    from eidos.core.index.semantic import (
        HARRIER_MODEL_ID,
        _refresh_stale_embeddings_for_query,
        get_semantic_index_status,
        is_semantic_index_complete,
        query_semantic_embeddings,
    )
    from eidos.core.index.semantic import sync as sync_mod
    from eidos.core.lifecycle.catalog import find_spec_by_id_or_path

    eidos_dir = tmp_path / "eidos"
    (eidos_dir / ".cache").mkdir(parents=True)
    model_dir = tmp_path / "model"
    (model_dir / "onnx").mkdir(parents=True)
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    (model_dir / "onnx" / "model_quantized.onnx").write_bytes(b"q")
    (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"qd")

    monkeypatch.setattr(sem_mod, "is_semantic_runtime_available", lambda: {"available": True})
    monkeypatch.setattr(sem_mod, "resolve_semantic_model_dir", lambda _p: model_dir)
    monkeypatch.setattr(sem_mod, "_is_semantic_sync_locked_by_other", lambda _p: False)

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_cache_schema(conn)
    unit_vec = struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)
    try:
        # 1. Post-migration empty entities + preserved spec_embeddings -> not_synced (not false 'incomplete')
        conn.execute(
            "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES ('CMP-1', 'sha1', ?, ?);",
            (HARRIER_MODEL_ID, unit_vec),
        )
        conn.commit()
        st_post_mig = get_semantic_index_status(conn, eidos_dir)
        assert st_post_mig["state"] == "not_synced", st_post_mig

        # 2. Cross-model embeddings are ignored by completeness and query_semantic_embeddings
        conn.execute("DELETE FROM spec_embeddings;")
        conn.execute(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json, embed_sha256) "
            "VALUES ('CMP-1', 'tech/component', 'Comp 1', 'active', 'DOM-A', 'eidos/c1.adoc', '{}', 'sha1');"
        )
        conn.execute("INSERT INTO specs_fts VALUES ('CMP-1', 'Comp 1', '', 'body', '', '');")
        conn.execute(
            "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES ('CMP-1', 'sha1', 'other/model', ?);",
            (unit_vec,),
        )
        conn.commit()
        assert is_semantic_index_complete(conn) is False
        assert query_semantic_embeddings(conn, unit_vec, tau_min=0.5) == []

        # 3. Fresh index skips _resolve_semantic_config_settings on query path
        conn.execute("UPDATE spec_embeddings SET model_id = ? WHERE entity_id = 'CMP-1';", (HARRIER_MODEL_ID,))
        conn.commit()
        assert is_semantic_index_complete(conn) is True
        assert len(query_semantic_embeddings(conn, unit_vec, tau_min=0.5)) == 1
        cfg_calls: list[Path] = []
        monkeypatch.setattr(
            sync_mod, "_resolve_semantic_config_settings", lambda p: cfg_calls.append(p) or (True, None, 10)
        )
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
        assert cfg_calls == []
    finally:
        conn.close()

    # 4. Short-prefix lookups for DLT-2026-226 and DLT-2026-230 resolve unambiguously on the live repo
    repo_eidos = Path(__file__).resolve().parent.parent / "eidos"
    p226 = find_spec_by_id_or_path(repo_eidos, "DLT-2026-226")
    p230 = find_spec_by_id_or_path(repo_eidos, "DLT-2026-230")
    assert p226 is not None and "sgroot-ast-chokepoint" in p226.name
    assert p230 is not None and "simplify-semantic-embedding-sync" in p230.name


def test_semantic_embedding_engine_supports_tokenizers_v1_api(tmp_path: Path, monkeypatch) -> None:
    """Verify SemanticEmbeddingEngine works with tokenizers 1.x (Padding, Truncation, compile().encode_batch)."""
    import struct
    import types

    from eidos.core.index.semantic import (
        HARRIER_DOC_MAX_LENGTH,
        HARRIER_EMBEDDING_DIM,
        HARRIER_PAD_TOKEN,
        HARRIER_PAD_TOKEN_ID,
        SemanticEmbeddingEngine,
    )

    m_dir = tmp_path / "harrier_v1_tok"
    (m_dir / "onnx").mkdir(parents=True)
    (m_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    (m_dir / "onnx" / "model_quantized.onnx").write_bytes(b"q")

    recorded: dict[str, object] = {}

    class _FakePadding:
        def __init__(self, *, direction: str, pad_id: int, pad_token: str) -> None:
            self.direction = direction
            self.pad_id = pad_id
            self.pad_token = pad_token

    class _FakeTruncation:
        def __init__(self, *, max_length: int) -> None:
            self.max_length = max_length

    class _FakeCompiledTokenizer:
        def __init__(self, padding: _FakePadding | None, truncation: _FakeTruncation | None) -> None:
            self.padding = padding
            self.truncation = truncation

        def encode_batch(self, texts: list[str]) -> list[types.SimpleNamespace]:
            recorded["encoded_texts"] = list(texts)
            return [types.SimpleNamespace(ids=[10, 20, HARRIER_PAD_TOKEN_ID], attention_mask=[1, 1, 1]) for _ in texts]

    class _FakeV1Tokenizer:
        """Mimics tokenizers 1.0 Tokenizer: no enable_padding, enable_truncation, or encode_batch."""

        def __init__(self) -> None:
            self._padding: _FakePadding | None = None
            self._truncation: _FakeTruncation | None = None

        @classmethod
        def from_file(cls, path: str) -> "_FakeV1Tokenizer":
            recorded["from_file"] = path
            return cls()

        @property
        def padding(self) -> _FakePadding | None:
            return self._padding

        @padding.setter
        def padding(self, value: _FakePadding | None) -> None:
            if value is not None and not isinstance(value, _FakePadding):
                raise TypeError("expected Padding instance")
            self._padding = value

        @property
        def truncation(self) -> _FakeTruncation | None:
            return self._truncation

        @truncation.setter
        def truncation(self, value: _FakeTruncation | None) -> None:
            if value is not None and not isinstance(value, _FakeTruncation):
                raise TypeError("expected Truncation instance")
            self._truncation = value

        def compile(self) -> _FakeCompiledTokenizer:
            recorded["compiled"] = True
            recorded["padding"] = self._padding
            recorded["truncation"] = self._truncation
            return _FakeCompiledTokenizer(self._padding, self._truncation)

    class _FakeSessionOptions:
        intra_op_num_threads = 1
        enable_cpu_mem_arena = True
        enable_mem_pattern = True
        graph_optimization_level = 0

    class _FakeInferenceSession:
        def __init__(self, _path: str, sess_options=None, providers=None) -> None:
            self.sess_options = sess_options
            self.providers = providers

        def run(self, _outputs: list[str], feeds: dict[str, object]) -> list[list[list[float]]]:
            n = len(feeds["input_ids"])  # type: ignore[arg-type]
            return [[[1.0] + [0.0] * (HARRIER_EMBEDDING_DIM - 1) for _ in range(n)]]

    class _FakeVec:
        def __init__(self, rows: list[list[float]]) -> None:
            self.rows = rows
            self.shape = (len(rows), len(rows[0]) if rows else 0)

        def __truediv__(self, _other: object) -> "_FakeVec":
            return self

        def __getitem__(self, idx: int) -> types.SimpleNamespace:
            row = self.rows[idx]
            return types.SimpleNamespace(tobytes=lambda: struct.pack(f"<{len(row)}f", *row))

    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = _FakeSessionOptions  # type: ignore[attr-defined]
    fake_ort.GraphOptimizationLevel = types.SimpleNamespace(ORT_ENABLE_ALL=99, ORT_ENABLE_BASIC=1)  # type: ignore[attr-defined]
    fake_ort.InferenceSession = _FakeInferenceSession  # type: ignore[attr-defined]

    fake_tok = types.ModuleType("tokenizers")
    fake_tok.Tokenizer = _FakeV1Tokenizer  # type: ignore[attr-defined]
    fake_tok.Padding = _FakePadding  # type: ignore[attr-defined]
    fake_tok.Truncation = _FakeTruncation  # type: ignore[attr-defined]

    fake_np = types.ModuleType("numpy")
    fake_np.int64 = "int64"  # type: ignore[attr-defined]
    fake_np.float32 = "float32"  # type: ignore[attr-defined]
    fake_np.array = lambda seq, dtype=None: list(seq)  # type: ignore[attr-defined]
    fake_np.asarray = lambda arr, dtype=None: _FakeVec(arr)  # type: ignore[attr-defined]
    fake_np.ascontiguousarray = lambda v, dtype=None: v  # type: ignore[attr-defined]
    fake_np.clip = lambda norms, a_min=None, a_max=None: norms  # type: ignore[attr-defined]
    fake_np.linalg = types.SimpleNamespace(norm=lambda v, axis=None, keepdims=False: [[1.0] for _ in v.rows])  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "tokenizers", fake_tok)
    monkeypatch.setitem(sys.modules, "numpy", fake_np)

    eng = SemanticEmbeddingEngine(m_dir, onnx_rel_path="onnx/model_quantized.onnx")
    blobs = eng.encode_texts(["semantic search query"], is_query=True)
    assert len(blobs) == 1
    assert len(blobs[0]) == HARRIER_EMBEDDING_DIM * 4
    assert recorded["compiled"] is True
    pad = recorded["padding"]
    trunc = recorded["truncation"]
    assert isinstance(pad, _FakePadding)
    assert pad.direction == "right"
    assert pad.pad_id == HARRIER_PAD_TOKEN_ID
    assert pad.pad_token == HARRIER_PAD_TOKEN
    assert isinstance(trunc, _FakeTruncation)
    assert trunc.max_length == HARRIER_DOC_MAX_LENGTH
    assert isinstance(eng._tokenizer, _FakeCompiledTokenizer)
