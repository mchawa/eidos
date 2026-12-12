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

        with _semantic_cli_progress(console=Console(quiet=True), mode="sync", enabled=True):
            sync_res1 = idx.sync_semantic(force=False, encode_fn=_deterministic_encoder)
        assert sync_res1["encoded_entities"] > 0
        assert sync_res1["reused_entities"] == 0
        embedded_ids = {
            r[0] for r in idx._get_connection().execute("SELECT entity_id FROM spec_embeddings;").fetchall()
        }
        assert "CMP-HERMETIC-GUARD" in embedded_ids
        assert "DLT-2026-001" not in embedded_ids
        assert "EXP-2026-001" not in embedded_ids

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
    import importlib.util
    import io
    import re
    import subprocess
    import urllib.request

    import pytest

    import eidos.core.index.semantic as sem_mod
    from eidos.core.index.semantic import (
        HARRIER_ARTIFACT_MANIFEST,
        HARRIER_HF_BASE_URL,
        HARRIER_HF_REVISION,
        _detect_installed_variant,
        _release_semantic_worker_lock,
        _spawn_detached_semantic_worker,
        _try_acquire_semantic_worker_lock,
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

    # Atomic non-blocking semantic_sync.lock prevents duplicate background worker Popen spawns
    idx_lock_test = ArchitecturalIndex(
        db_path=eidos_dir / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=eidos_dir
    )
    try:
        conn_l = idx_lock_test._get_connection()
        conn_l.execute(
            "UPDATE spec_embeddings SET content_sha256 = 'force_stale' WHERE entity_id = 'CMP-HERMETIC-GUARD';"
        )
        conn_l.commit()
        sem_mod._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
        m_dir_lock = resolve_semantic_model_dir(eidos_dir)
        (m_dir_lock / "onnx").mkdir(parents=True, exist_ok=True)
        (m_dir_lock / "tokenizer.json").write_text("{}", encoding="utf-8")
        (m_dir_lock / "onnx" / "model_quantized.onnx").write_bytes(b"q")
        (m_dir_lock / "onnx" / "model_quantized.onnx_data").write_bytes(b"qd")
        monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(sem_mod, "_SUPPRESS_AUTO_SEMANTIC_REFRESH", 0)

        lock_file = eidos_dir / ".cache" / "semantic_sync.lock"
        held_fd = _try_acquire_semantic_worker_lock(lock_file)
        assert held_fd is not None
        real_popen = subprocess.Popen
        spawned_while_locked: list[list[str]] = []
        monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: spawned_while_locked.append(list(args)))
        try:
            assert _try_acquire_semantic_worker_lock(lock_file) is None
            _spawn_detached_semantic_worker(conn_l, eidos_dir, eidos_dir / ".cache" / "index.db")
            assert spawned_while_locked == []
        finally:
            _release_semantic_worker_lock(held_fd, lock_file)

        # Once unlocked, _spawn_detached_semantic_worker emits syntactically valid worker code that runs end-to-end
        # in a real child Python process, updates stale embeddings, flips semantic_sync_complete '0'->'1', and releases lock.
        import os
        import sys

        conn_l.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
        conn_l.commit()

        captured_spawns: list[tuple[list[str], dict[str, object]]] = []
        spawned_procs: list[subprocess.Popen[str]] = []

        def _capture_and_run_worker(args: list[str], **kw: object) -> object:
            captured_spawns.append((list(args), dict(kw)))
            worker_src = args[2]
            compile(worker_src, "<detached-semantic-worker>", "exec")
            # Execute the exact worker code in a real subprocess with a deterministic stub engine (no ONNX required).
            # Return immediately without blocking on communicate() so _spawn_detached_semantic_worker's finally block
            # releases the Windows parent byte-range lock before the child acquires it (matching real Popen semantics).
            stub_preamble = (
                "import eidos.core.index.semantic as _s\n"
                "class _StubEng:\n"
                "    def encode_texts(self, texts, is_query=False):\n"
                "        return [_s.pack_embedding_f32([1.0] + [0.0]*1023) for _ in texts]\n"
                "_s.get_semantic_engine = lambda _d: _StubEng()\n"
            )
            run_kwargs: dict[str, object] = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
            }
            if "pass_fds" in kw:
                run_kwargs["pass_fds"] = kw["pass_fds"]
            proc = real_popen([sys.executable, "-c", stub_preamble + worker_src], **run_kwargs)
            spawned_procs.append(proc)
            # Return a handle carrying child pid (for Windows lock payload) with returncode=0 so the
            # background reaper thread does not race with our explicit proc.communicate() call below.
            return type("_SpawnHandle", (), {"pid": proc.pid, "returncode": 0})()

        monkeypatch.setattr(subprocess, "Popen", _capture_and_run_worker)
        _spawn_detached_semantic_worker(conn_l, eidos_dir, eidos_dir / ".cache" / "index.db")
        assert len(captured_spawns) == 1
        assert len(spawned_procs) == 1
        out, err = spawned_procs[0].communicate(timeout=30)
        rc = spawned_procs[0].returncode
        assert rc == 0, f"Detached worker failed (rc={rc}): stdout={out!r} stderr={err!r}"
        sha_after = conn_l.execute(
            "SELECT content_sha256 FROM spec_embeddings WHERE entity_id = 'CMP-HERMETIC-GUARD';"
        ).fetchone()
        assert sha_after is not None and sha_after[0] != "force_stale"
        complete_row = conn_l.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()
        assert complete_row is not None and complete_row[0] == "1"
        assert sem_mod._is_semantic_sync_locked_by_other(eidos_dir) is False
        if os.name != "nt":
            assert lock_file.read_text(encoding="utf-8") == ""
        reacquired = _try_acquire_semantic_worker_lock(lock_file)
        assert reacquired is not None
        _release_semantic_worker_lock(reacquired, lock_file)
        assert sem_mod._is_semantic_sync_locked_by_other(eidos_dir) is False

        # When stale_count == 0 but semantic_sync_complete == '0', _spawn_detached_semantic_worker still heals the marker
        conn_l.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
        conn_l.commit()
        captured_spawns.clear()
        spawned_procs.clear()
        _spawn_detached_semantic_worker(conn_l, eidos_dir, eidos_dir / ".cache" / "index.db")
        assert len(captured_spawns) == 1 and len(spawned_procs) == 1
        out2, err2 = spawned_procs[0].communicate(timeout=30)
        assert spawned_procs[0].returncode == 0, (
            f"Marker-heal worker failed (rc={spawned_procs[0].returncode}): stdout={out2!r} stderr={err2!r}"
        )
        assert conn_l.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"

        # Verify _run_detached_semantic_worker still releases lock cleanly when sync_spec_embeddings raises
        err_fd = _try_acquire_semantic_worker_lock(lock_file)
        assert err_fd is not None
        if os.name == "nt":
            os.close(err_fd)
        monkeypatch.setattr(
            sem_mod, "sync_spec_embeddings", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        with pytest.raises(RuntimeError, match="boom"):
            sem_mod._run_detached_semantic_worker(
                eidos_dir / ".cache" / "index.db",
                eidos_dir,
                lock_file,
                lock_fd=err_fd if os.name != "nt" else None,
            )
        assert sem_mod._is_semantic_sync_locked_by_other(eidos_dir) is False
        if os.name != "nt":
            assert lock_file.read_text(encoding="utf-8") == ""
        reacquired_after_err = _try_acquire_semantic_worker_lock(lock_file)
        assert reacquired_after_err is not None
        _release_semantic_worker_lock(reacquired_after_err, lock_file)
    finally:
        idx_lock_test.close()


def test_semantic_engine_setup_onnx_protobuf_and_auto_refresh_coverage(tmp_path: Path, monkeypatch) -> None:
    """Cover ONNX protobuf wire types, model setup/progress, SemanticEmbeddingEngine session/tokenizer,
    lock detection, auto-refresh subprocess, NumPy BLAS cosine scan, and RRF edge cases."""  # eidos:fixture
    import builtins
    import importlib.util
    import io
    import struct
    import subprocess
    import sys
    import types
    import urllib.request

    import pytest
    from rich.console import Console

    import eidos.core.index.semantic as sem_mod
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
        _nullcontext,
        _refresh_stale_embeddings_for_query,
        _semantic_cli_progress,
        _spawn_detached_semantic_worker,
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

    # 1. Already-prefixed query and _nullcontext
    assert format_harrier_query("Instruct: custom\nQuery: hello") == "Instruct: custom\nQuery: hello"
    with _nullcontext("ctx_val") as v:
        assert v == "ctx_val"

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
    with _semantic_cli_progress(Console(quiet=True), mode="setup", enabled=True):
        res_dl = setup_semantic_model(
            setup_dir,
            variant="quantized",
            force=False,
            base_url="https://mirror.example/harrier",
            expected_manifest=fake_manifest,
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

        def encode_batch(self, texts):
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

    # 7. sync_spec_embeddings with encode_fn=None, _refresh_stale_embeddings_for_query, _spawn_detached_semantic_worker,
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

        # Mark one row stale and test _refresh_stale_embeddings_for_query + _spawn_detached_semantic_worker subprocess
        conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale' WHERE entity_id = 'CNT-SEM';")
        conn.commit()
        held_refresh_fd = sem_mod._try_acquire_semantic_worker_lock(lock_path)
        assert held_refresh_fd is not None
        try:
            assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
        finally:
            sem_mod._release_semantic_worker_lock(held_refresh_fd, lock_path)
        assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 1

        conn.execute("UPDATE spec_embeddings SET content_sha256 = 'stale' WHERE entity_id = 'CNT-SEM';")
        conn.commit()
        spawned: list[list[str]] = []
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: spawned.append(list(args)))
        sem_mod._SUPPRESS_AUTO_SEMANTIC_REFRESH = 0
        _spawn_detached_semantic_worker(conn, eidos_dir, eidos_dir / ".cache" / "index.db")
        assert len(spawned) == 1 and "_run_detached_semantic_worker" in spawned[0][2]
        compile(spawned[0][2], "<detached-semantic-worker>", "exec")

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
    """Verify INV-SEMANTIC-COMPLETE-RRF-GATE: interrupted mid-batch sync_spec_embeddings sets semantic_sync_complete='0',
    is_semantic_index_complete returns False, and execute_fts_query falls back deterministically to FTS5 BM25 until a full sync completes."""
    from eidos.core.index.graph.fts_query import execute_fts_query
    from eidos.core.index.semantic import (
        HARRIER_EMBEDDING_DIM,
        SEMANTIC_SYNC_COMPLETE_KEY,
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

        # 2. Simulate an interrupted mid-batch sync (batch 1 commits, batch 2 raises RuntimeError)
        batch_calls = 0

        def _failing_encode(texts: list[str]) -> list[bytes]:
            nonlocal batch_calls
            batch_calls += 1
            if batch_calls == 2:
                raise RuntimeError("simulated mid-sync interruption")
            return [unit_vec for _ in texts]

        with pytest.raises(RuntimeError, match="simulated mid-sync interruption"):
            sync_spec_embeddings(conn, eidos_dir, force=True, batch_size=2, encode_fn=_failing_encode)

        # Partial rows persisted from batch 1, but completeness marker is '0'
        partial_rows = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0]
        assert partial_rows >= 2
        marker = conn.execute("SELECT value FROM metadata WHERE key = ?;", (SEMANTIC_SYNC_COMPLETE_KEY,)).fetchone()[0]
        assert marker == "0"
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

        # 3. Also verify un-marked legacy DB with partial coverage falls back to BM25
        with conn:
            conn.execute("DELETE FROM metadata WHERE key = ?;", (SEMANTIC_SYNC_COMPLETE_KEY,))
        assert is_semantic_index_complete(conn) is False

        # 4. Complete sync cleanly -> marker flips to '1', is_semantic_index_complete becomes True, Hybrid RRF activates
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

        # 5. Exact incremental gap boundary: missing == 10 stays complete & refreshes inline; missing == 11 is incomplete
        for extra_i in range(1, 11):
            create_spec(eidos_dir, "container", f"CNT-INC-{extra_i:02d}", title=f"Incremental Container {extra_i:02d}")
        idx.sync(force=False)
        assert is_semantic_index_complete(conn) is True
        from eidos.core.index.semantic import _refresh_stale_embeddings_for_query

        refreshed_10 = _refresh_stale_embeddings_for_query(conn, eidos_dir)
        assert refreshed_10 == 10
        assert get_semantic_index_status(conn, eidos_dir)["stale_or_missing_embeddings"] == 0

        # 6. >10 stale specs defers to background catch-up worker instead of blocking query
        import eidos.core.index.semantic as sem_mod

        sem_mod._CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setattr(sem_mod, "_SUPPRESS_AUTO_SEMANTIC_REFRESH", 0)
        monkeypatch.setattr(
            sem_mod,
            "is_semantic_runtime_available",
            lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
        )
        monkeypatch.setattr(sem_mod, "get_semantic_engine", lambda _d: object())
        catchup_calls: list[tuple[Path, Path, bool]] = []
        monkeypatch.setattr(
            sem_mod,
            "_spawn_detached_semantic_worker",
            lambda _c, ed, dbp, **kw: catchup_calls.append((ed, dbp, bool(kw.get("_skip_staleness_check", False)))),
        )

        # Mark 11 specs stale (> default max_stale=10): inline refresh returns 0 and triggers background catch-up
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
        assert len(catchup_calls) == 1
        assert catchup_calls[0][1] == (eidos_dir / ".cache" / "index.db").resolve()
        assert catchup_calls[0][2] is True  # avoids duplicate catalog SHA-256 scan

        # 7. Incomplete index (missing == 11 OR semantic_sync_complete == '0') in execute_fts_query
        #    falls back to BM25 AND triggers background catch-up when use_semantic=True
        with conn:
            conn.executemany(
                "DELETE FROM spec_embeddings WHERE entity_id = ?;",
                [(eid,) for eid in stale_ids],
            )
        assert is_semantic_index_complete(conn) is False
        catchup_calls.clear()
        bm25_catchup = execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
        assert bm25_catchup and all(h["provenance"] == "fts_bm25" for h in bm25_catchup)
        assert len(catchup_calls) == 1

        # PRAGMA query_only = ON never mutates or spawns background catch-up workers
        catchup_calls.clear()
        conn.execute("PRAGMA query_only = ON;")
        try:
            assert _refresh_stale_embeddings_for_query(conn, eidos_dir) == 0
            execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
            assert catchup_calls == []
        finally:
            conn.execute("PRAGMA query_only = OFF;")

        # use_semantic=False never triggers background catch-up
        catchup_calls.clear()
        execute_fts_query(conn, "Service Container", limit=5, use_semantic=False, eidos_dir=eidos_dir)
        assert catchup_calls == []

        # context.semantic.enabled: false in eidos/eidos.yaml suppresses query-time catch-up
        (eidos_dir / "eidos.yaml").write_text(
            "version: 1\ncontext:\n  semantic:\n    enabled: false\n", encoding="utf-8"
        )
        execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
        assert catchup_calls == []
        (eidos_dir / "eidos.yaml").unlink()

        # Empty spec_embeddings never triggers background catch-up
        with conn:
            conn.execute("DELETE FROM spec_embeddings;")
        execute_fts_query(conn, "Service Container", limit=5, use_semantic=True, eidos_dir=eidos_dir)
        assert catchup_calls == []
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
        _normalize_semantic_sync_complete,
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

        # 1. Fresh DB stamps EMBEDDING_SCHEMA_VERSION and passes _is_schema_current
        assert (
            conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0]
            == EMBEDDING_SCHEMA_VERSION
            == "1"
        )
        assert _is_schema_current(conn)

        # 2. One-time non-destructive adoption on current SCHEMA_VERSION (strictly missing key)
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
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
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"

        # 3. Empty string embedding_schema_ver ('') must NOT be adopted (fails closed on same SCHEMA_VERSION)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10  # other 14 tables untouched

        # 3b. Missing embedding_schema_ver must NOT be adopted once EMBEDDING_SCHEMA_VERSION advances past "1"
        _seed_embeddings(conn, count=4)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("DELETE FROM metadata WHERE key = 'embedding_schema_ver';")
        conn.commit()
        monkeypatch.setattr(storage_mod, "EMBEDDING_SCHEMA_VERSION", "2")
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert conn.execute("SELECT value FROM metadata WHERE key = 'embedding_schema_ver';").fetchone()[0] == "2"
        monkeypatch.undo()
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', ?);",
            (EMBEDDING_SCHEMA_VERSION,),
        )
        conn.commit()

        # 4. SCHEMA_VERSION mismatch preserves spec_embeddings & normalized semantic_sync_complete (' 0 ' -> '0')
        #    Non-vacuously verifies INV-SEMANTIC-COMPLETE-RRF-GATE on 9/10 specs (90% >= 85%, missing=1 <= 4).
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', ' 0 ');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 0  # rebuilt clean
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 9  # preserved!
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"

        idx.sync()
        assert is_semantic_index_complete(conn) is False
        # Prove non-vacuity: removing preserved '0' flips the >=10 ratio heuristic to True
        conn.execute("DELETE FROM metadata WHERE key = 'semantic_sync_complete';")
        conn.commit()
        assert is_semantic_index_complete(conn) is True

        # Verify normalization variants across SCHEMA_VERSION migration (' 1 ' -> '1', 'partial' -> '0', '  ' -> None)
        assert _normalize_semantic_sync_complete(None) is None
        assert _normalize_semantic_sync_complete("   ") is None
        assert _normalize_semantic_sync_complete(" 1 ") == "1"
        assert _normalize_semantic_sync_complete("partial") == "0"

        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', ' 1 ');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 9

        # 5. EMBEDDING_SCHEMA_VERSION mismatch on same SCHEMA_VERSION drops only spec_embeddings
        idx.sync()
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.commit()
        with pytest.raises(sqlite3.OperationalError):
            open_cache_connection(db_path, allow_ddl=False)
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == 10

        # 6. EMBEDDING_SCHEMA_VERSION mismatch + SCHEMA_VERSION mismatch drops spec_embeddings cleanly
        _seed_embeddings(conn, count=9)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', '2.22.0');")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None

        # 7. Incompatible spec_embeddings schema (missing PRIMARY KEY on same version, wrong type on cross version)
        idx.sync()
        conn.execute("DROP TABLE spec_embeddings;")
        conn.execute(
            "CREATE TABLE spec_embeddings (entity_id TEXT, content_sha256 TEXT NOT NULL, model_id TEXT NOT NULL, embedding BLOB NOT NULL);"
        )
        _seed_embeddings(conn, count=3)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.commit()
        assert not _is_schema_current(conn)
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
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
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('embedding_schema_ver', '0');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert _is_schema_current(conn)

        # Partial subset with missing spec_embeddings still clears lingering semantic_sync_complete
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("DROP TABLE spec_embeddings;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None
        assert _is_schema_current(conn)

        # Partial subset with preserve_embeddings=True still normalizes malformed/blank semantic_sync_complete markers
        _seed_embeddings(conn, count=4)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', 'partial');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 4
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"

        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '   ');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 4
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone() is None

        # Partial subset + extra unmanaged table simultaneously drops extra table while preserving valid spec_embeddings
        _seed_embeddings(conn, count=5)
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
        conn.execute("DROP TABLE memory_freshness_cache;")
        conn.execute('CREATE TABLE "legacy-extra" (x TEXT);')
        conn.commit()
        ensure_cache_schema(conn, db_path=db_path)
        tables_now = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
        assert "legacy-extra" not in tables_now
        assert "memory_freshness_cache" in tables_now
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 5
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"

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
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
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
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "1"

        # 10b. TOCTOU safety: concurrent semantic worker committing semantic_sync_complete='0' right before
        #      _immediate_write_transaction is observed inside BEGIN IMMEDIATE and never clobbered back to stale '1'
        import contextlib as _ctxlib

        orig_imm_tx = storage_mod._immediate_write_transaction
        injected_race = {"done": False}

        @_ctxlib.contextmanager
        def _racy_imm_tx(c: sqlite3.Connection):
            if not injected_race["done"]:
                injected_race["done"] = True
                peer = sqlite3.connect(str(db_path), timeout=5.0)
                try:
                    peer.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
                    peer.commit()
                finally:
                    peer.close()
            with orig_imm_tx(c):
                yield

        monkeypatch.setattr(storage_mod, "_immediate_write_transaction", _racy_imm_tx)
        storage_mod._apply_cache_schema_ddl(conn)
        monkeypatch.undo()
        assert injected_race["done"] is True
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()[0] == 6
        assert conn.execute("SELECT value FROM metadata WHERE key = 'semantic_sync_complete';").fetchone()[0] == "0"
        # Short-circuit check: re-invoking _apply_cache_schema_ddl on an already-current DB performs zero writes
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


def test_detached_semantic_worker_stderr_log_capture_and_cli_surfacing(tmp_path: Path, monkeypatch) -> None:
    """Verify detached worker stderr is captured in semantic_sync.log, surfaced in status/doctor, and cleared on success."""
    import json

    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.semantic import (
        _get_semantic_worker_log_path,
        _read_last_semantic_worker_error,
        _release_semantic_worker_lock,
        _spawn_detached_semantic_worker,
        _try_acquire_semantic_worker_lock,
        get_semantic_index_status,
        resolve_semantic_model_dir,
        sync_spec_embeddings,
    )
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "worker_log_repo"
    init_repository(repo, title="Worker Log Repo")
    eidos_dir = repo / "eidos"
    db_path = eidos_dir / ".cache" / "index.db"

    # Provision fake invalid model artifacts so the real detached child process fails at runtime
    model_dir = resolve_semantic_model_dir(eidos_dir)
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "onnx" / "model_quantized.onnx").write_bytes(b"not-a-valid-onnx-file")
    (model_dir / "onnx" / "model_quantized.onnx_data").write_bytes(b"fake-weights")
    (model_dir / "tokenizer.json").write_text("{not-valid-json", encoding="utf-8")

    idx = ArchitecturalIndex(db_path=db_path, repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()

        # Unset PYTEST_CURRENT_TEST so _spawn_detached_semantic_worker spawns a real child Python process;
        # capture the real Popen handle so we can wait deterministically for child exit before mutating log_path.
        import subprocess as _real_sub

        orig_popen = _real_sub.Popen
        spawned_procs = []

        def _capture_popen(*args, **kwargs):
            proc = orig_popen(*args, **kwargs)
            spawned_procs.append(proc)
            return proc

        monkeypatch.setattr(_real_sub, "Popen", _capture_popen)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        _spawn_detached_semantic_worker(conn, eidos_dir, db_path, _preflight_checked=True, _skip_staleness_check=True)
        monkeypatch.setattr(_real_sub, "Popen", orig_popen)

        assert len(spawned_procs) == 1
        rc = spawned_procs[0].wait(timeout=15)
        assert rc != 0

        log_path = _get_semantic_worker_log_path(eidos_dir)
        lock_path = eidos_dir / ".cache" / "semantic_sync.lock"
        captured_err = _read_last_semantic_worker_error(eidos_dir)

        assert log_path.is_file()
        assert captured_err is not None and len(captured_err) > 0

        # Also exercise _run_detached_semantic_worker(..., _exit_on_error=True) in-process to verify
        # stderr is flushed before lock release and SystemExit(1) is raised deterministically.
        from eidos.core.index.semantic import _run_detached_semantic_worker

        with open(log_path, "w", encoding="utf-8") as direct_err, monkeypatch.context() as mp:
            mp.setattr(sys, "stderr", direct_err)
            with pytest.raises(SystemExit) as sys_exit:
                _run_detached_semantic_worker(db_path, eidos_dir, lock_path, None, _exit_on_error=True)
            assert sys_exit.value.code == 1
        assert _read_last_semantic_worker_error(eidos_dir) is not None

        # While a worker lock is actively held, last_sync_error is suppressed to avoid false alarms
        lock_fd = _try_acquire_semantic_worker_lock(lock_path)
        assert lock_fd is not None
        try:
            assert _read_last_semantic_worker_error(eidos_dir, sync_in_progress=True) is None
        finally:
            _release_semantic_worker_lock(lock_fd, lock_path)

        # Include Rich-bracket characters in log to verify Rich markup escaping across status and doctor
        log_path.write_text(
            "Traceback (most recent call last):\nOSError: [Errno 13] Permission denied\n", encoding="utf-8"
        )

        st = get_semantic_index_status(conn, eidos_dir)
        assert st["last_sync_error"] == "OSError: [Errno 13] Permission denied"
        assert st["last_sync_error_log"] == str(log_path)

        runner = CliRunner()
        res_status_json = runner.invoke(app, ["index", "status", "-p", str(eidos_dir), "--json"])
        assert res_status_json.exit_code == 0, res_status_json.output
        payload_status = json.loads(res_status_json.output)
        assert payload_status["semantic"]["last_sync_error"] == "OSError: [Errno 13] Permission denied"

        res_status_rich = runner.invoke(app, ["index", "status", "-p", str(eidos_dir)])
        assert res_status_rich.exit_code == 0, res_status_rich.output
        assert "Semantic Sync Error:" in res_status_rich.output
        assert "[Errno 13] Permission denied" in res_status_rich.output
        assert "semantic_sync.log" in res_status_rich.output

        res_sem_rich = runner.invoke(app, ["index", "semantic", "status", "-p", str(eidos_dir)])
        assert res_sem_rich.exit_code == 0, res_sem_rich.output
        assert "Last Sync Error:" in res_sem_rich.output
        assert "[Errno 13] Permission denied" in res_sem_rich.output

        res_doc_json = runner.invoke(app, ["doctor", "-p", str(repo), "--json"])
        payload_doc = json.loads(res_doc_json.output)
        assert payload_doc["checks"]["semantic_index"]["status"] == "worker_error"
        assert payload_doc["checks"]["semantic_index"]["last_sync_error"] == "OSError: [Errno 13] Permission denied"

        res_doc_rich = runner.invoke(app, ["doctor", "-p", str(repo)])
        assert "Semantic Index" in res_doc_rich.output
        assert "[Errno 13] Permission denied" in res_doc_rich.output

        # A subsequent successful sync clears semantic_sync.log and resets last_sync_error to None
        import struct

        def _fake_encode(texts: list[str]) -> list[bytes]:
            return [struct.pack("<4f", 1.0, 0.0, 0.0, 0.0) for _ in texts]

        sync_spec_embeddings(conn, eidos_dir, force=True, encode_fn=_fake_encode)
        assert not log_path.exists()
        assert get_semantic_index_status(conn, eidos_dir)["last_sync_error"] is None

        # Edge cases: empty log, whitespace-only log, >240-char truncation, truncate_stderr=True, and Popen OSError capture
        from eidos.cli.doctor_commands import _check_semantic_index
        from eidos.core.index.semantic import _clear_semantic_worker_log

        log_path.write_text("", encoding="utf-8")
        assert _read_last_semantic_worker_error(eidos_dir) is None
        log_path.write_text("   \n\t\n", encoding="utf-8")
        assert _read_last_semantic_worker_error(eidos_dir) is None
        log_path.write_text("E" * 300 + "\n", encoding="utf-8")
        trunc_err = _read_last_semantic_worker_error(eidos_dir)
        assert trunc_err is not None and len(trunc_err) == 240 and trunc_err.endswith("...")
        _clear_semantic_worker_log(eidos_dir, truncate_stderr=True)
        assert not log_path.exists()

        # Popen failure records spawn error in semantic_sync.log and releases lock
        import subprocess as _sub

        def _raise_popen(*args, **kwargs):
            raise OSError("spawn blocked")

        monkeypatch.setattr(_sub, "Popen", _raise_popen)
        _spawn_detached_semantic_worker(conn, eidos_dir, db_path, _preflight_checked=True, _skip_staleness_check=True)
        assert "spawn blocked" in (_read_last_semantic_worker_error(eidos_dir) or "")
        _clear_semantic_worker_log(eidos_dir, truncate_stderr=False)

        # Verify doctor _check_semantic_index covers unavailable and every semantic state cleanly
        assert _check_semantic_index(None, repo)["status"] == "unavailable"
        for state_name in (
            "ready",
            "syncing",
            "stale",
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
                    "last_sync_error": None,
                    "last_sync_error_log": None,
                },
                repo,
            )
            assert chk["status"] == state_name and chk["ok"] is True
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

    def _boom(self, force: bool = False):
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


def test_real_onnx_runtime_end_to_end_sync_query_and_detached_worker(tmp_path: Path, monkeypatch) -> None:
    """Exercise real onnxruntime + tokenizers + numpy end-to-end (pruning, sync, cosine search, and real detached worker)."""
    np = pytest.importorskip("numpy")
    pytest.importorskip("onnxruntime")
    tokenizers = pytest.importorskip("tokenizers")

    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace

    from eidos.core.index.semantic import (
        _SESSION_CACHE,
        _get_semantic_worker_log_path,
        _spawn_detached_semantic_worker,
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
        assert st["last_sync_error"] is None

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

        # 3. Real unmocked detached child subprocess re-embeds a modified spec and clears semantic_sync.log
        cap_oauth.write_text(
            cap_oauth.read_text(encoding="utf-8") + "\noauth token jwt refreshed\n",
            encoding="utf-8",
        )
        idx.sync(force=True)
        assert get_semantic_index_status(conn, eidos_dir)["stale_or_missing_entities"] == 1

        log_path = _get_semantic_worker_log_path(eidos_dir)
        log_path.write_text("stale prior error\n", encoding="utf-8")

        import subprocess as _real_sub

        orig_popen = _real_sub.Popen
        spawned_procs = []

        def _capture_popen(*args, **kwargs):
            proc = orig_popen(*args, **kwargs)
            spawned_procs.append(proc)
            return proc

        monkeypatch.setattr(_real_sub, "Popen", _capture_popen)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        _spawn_detached_semantic_worker(conn, eidos_dir, db_path, _preflight_checked=True, _skip_staleness_check=True)
        monkeypatch.setattr(_real_sub, "Popen", orig_popen)

        assert len(spawned_procs) == 1
        assert spawned_procs[0].wait(timeout=20) == 0

        final_st = get_semantic_index_status(conn, eidos_dir)
        assert final_st["state"] == "ready", final_st
        assert final_st["stale_or_missing_entities"] == 0
        assert final_st["last_sync_error"] is None
        # On POSIX the worker unlinks semantic_sync.log; on Windows a uv venv trampoline launcher
        # may still hold fd 2 open while the child runs, leaving a cleanly truncated 0-byte file.
        assert (not log_path.exists()) or log_path.stat().st_size == 0
    finally:
        _SESSION_CACHE.pop(cache_key, None)
        idx.close()


def test_pid_alive_and_lockfile_pid_helpers(tmp_path: Path) -> None:
    """Verify _is_pid_alive and _is_lockfile_pid_alive across all Python versions without optional ONNX deps."""
    from eidos.core.index.semantic import (
        _is_lockfile_pid_alive,
        _is_pid_alive,
        _is_semantic_sync_locked_by_other,
    )

    assert _is_pid_alive(0) is False
    assert _is_pid_alive(-42) is False
    assert _is_pid_alive(os.getpid()) is True
    assert _is_pid_alive(999_999_999) is False

    eidos_dir = tmp_path / "eidos"
    cache_dir = eidos_dir / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    probe_lock = cache_dir / "semantic_sync.lock"

    probe_lock.write_text("0\n", encoding="utf-8")
    assert _is_lockfile_pid_alive(probe_lock) is False
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    probe_lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
    assert _is_lockfile_pid_alive(probe_lock) is False
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    probe_lock.write_text("999999999\n", encoding="utf-8")
    assert _is_lockfile_pid_alive(probe_lock) is False
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    probe_lock.write_text("not-a-pid\n", encoding="utf-8")
    assert _is_lockfile_pid_alive(probe_lock) is False
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    probe_lock.unlink(missing_ok=True)
    assert _is_lockfile_pid_alive(probe_lock) is False


def test_stale_recycled_pid_in_unlocked_semantic_lock_does_not_report_syncing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unlocked semantic_sync.lock containing a stale recycled live PID must not stick status at SYNCING."""
    import sqlite3
    import struct
    import time

    import eidos.core.index.semantic as sem_mod
    import eidos.core.index.semantic.sync as sem_sync
    from eidos.core.index.graph.storage import ensure_cache_schema
    from eidos.core.index.semantic import (
        _is_semantic_sync_locked_by_other,
        _release_semantic_worker_lock,
        _semantic_sync_lock,
        _try_acquire_semantic_worker_lock,
        get_semantic_index_status,
        resolve_semantic_model_dir,
    )

    eidos_dir = tmp_path / "eidos"
    cache_dir = eidos_dir / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cache_dir / "semantic_sync.lock"
    log_path = cache_dir / "semantic_sync.log"

    # 1. Simulate a crashed/OOM-killed worker whose PID was later recycled by an unrelated live process (os.getppid())
    other_live_pid = os.getppid()
    assert other_live_pid > 0 and other_live_pid != os.getpid()
    lock_path.write_text(f"{other_live_pid}\n", encoding="utf-8")
    log_path.write_text("RuntimeError: worker killed\n", encoding="utf-8")
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    # End-to-end get_semantic_index_status must report incomplete (NOT syncing) and surface last_sync_error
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
        # Insert 12 specs, embed only 1 -> incomplete (>10 missing) with stale lockfile PID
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
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '0');")
        conn.commit()

        st = get_semantic_index_status(conn, eidos_dir)
        assert st["sync_in_progress"] is False
        assert st["state"] == "incomplete", st
        assert st["last_sync_error"] == "RuntimeError: worker killed"
    finally:
        conn.close()

    # 2. Active OS lock held by _try_acquire_semantic_worker_lock or _semantic_sync_lock MUST still report True
    held_fd = _try_acquire_semantic_worker_lock(lock_path)
    assert held_fd is not None
    try:
        assert _is_semantic_sync_locked_by_other(eidos_dir) is True
    finally:
        _release_semantic_worker_lock(held_fd, lock_path)
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    with _semantic_sync_lock(eidos_dir):
        assert _is_semantic_sync_locked_by_other(eidos_dir) is True
    assert _is_semantic_sync_locked_by_other(eidos_dir) is False

    # 3. Windows startup handoff marker helper: bounded grace window and rejects bare stale post-crash PIDs
    now = time.time()
    lock_path.write_text(f"handoff {other_live_pid} {now:.3f}\n", encoding="utf-8")
    assert sem_sync._is_windows_handoff_active(lock_path, now=now + 1.0) is True
    assert sem_sync._is_windows_handoff_active(lock_path, now=now + 120.0) is False
    assert sem_sync._is_windows_handoff_active(lock_path, now=now - 120.0) is False

    lock_path.write_text(f"{other_live_pid}\n", encoding="utf-8")
    assert sem_sync._is_windows_handoff_active(lock_path, now=now) is False

    lock_path.write_text(f"handoff {os.getpid()} {now:.3f}\n", encoding="utf-8")
    assert sem_sync._is_windows_handoff_active(lock_path, now=now) is False

    lock_path.write_text(f"handoff 999999999 {now:.3f}\n", encoding="utf-8")
    assert sem_sync._is_windows_handoff_active(lock_path, now=now) is False

    lock_path.write_text("handoff bad_pid bad_ts\n", encoding="utf-8")
    assert sem_sync._is_windows_handoff_active(lock_path, now=now) is False

    lock_path.write_text(f"handoff {other_live_pid} nan\n", encoding="utf-8")
    assert sem_sync._is_windows_handoff_active(lock_path, now=now) is False

    lock_path.write_text(f"handoff {other_live_pid} inf\n", encoding="utf-8")
    assert sem_sync._is_windows_handoff_active(lock_path, now=now) is False

    lock_path.unlink(missing_ok=True)
    assert sem_sync._is_windows_handoff_active(lock_path, now=now) is False

    # 4. POSIX detached worker clears FD_CLOEXEC / inheritable flag on inherited lock_fd and handles OSError probes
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

        db_path = cache_dir / "index.db"
        sqlite3.connect(str(db_path)).close()
        inheritable_fd = _try_acquire_semantic_worker_lock(lock_path)
        assert inheritable_fd is not None
        os.set_inheritable(inheritable_fd, True)
        seen_inheritable: list[bool] = []

        def _check_sync(*_args: object, **_kwargs: object) -> dict[str, object]:
            seen_inheritable.append(os.get_inheritable(inheritable_fd))
            return {}

        sem_sync._run_detached_semantic_worker(
            db_path, eidos_dir, lock_path, lock_fd=inheritable_fd, _sync_fn=_check_sync
        )
        assert seen_inheritable == [False]
        assert _is_semantic_sync_locked_by_other(eidos_dir) is False
