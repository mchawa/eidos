"""Tests for deterministic Git-history retrieval evaluation harness (`CMP-RETRIEVAL-EVAL-HARNESS`)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.eval_harness import (
    evaluate_retrieval_from_git_history,
    normalize_eval_query,
)
from eidos.core.index.graph.graph_index import get_architectural_index

runner = CliRunner()


def _git(cwd: Path, *args: str) -> None:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "eval-test@example.com")
    _git(root, "config", "user.name", "Eval Tester")


def _commit_file(root: Path, rel_path: str, content: str, message: str) -> None:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(root, "add", rel_path)
    _git(root, "commit", "-m", message)


def _create_eval_repo(root: Path, *, subproject: str | None = None) -> tuple[Path, Path]:
    """Create a minimal Eidos-governed Git repo (optionally nested as a monorepo sub-project)."""
    _init_git_repo(root)
    proj_root = (root / subproject) if subproject else root
    eidos_dir = proj_root / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "explorations").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "memory").mkdir(parents=True, exist_ok=True)

    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-BILLING\ntitle: Billing System\nstatus: active\n---\n= Billing\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "api.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-API\ntitle: Billing API Container\nstatus: active\n"
        "container_type: web_app\nruntime: Python 3.12\nsource_path: src\n---\n= API\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "auth.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-AUTH-SIGNER\ntitle: Webhook HMAC Signature Verifier\n"
        "container: CNT-API\nstatus: active\nsource_path: src/auth.py\n---\n"
        "= Auth Signer\n\nValidates webhook HMAC SHA256 signatures and replay timestamps.\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "ledger.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-LEDGER\ntitle: Ledger Store\n"
        "container: CNT-API\nstatus: active\nsource_path: src/ledger.py\n---\n"
        "= Ledger\n\nAppends immutable invoice rows.\n",
        encoding="utf-8",
    )
    # SpecDelta, Team Memory, and Exploration whose titles mimic commit subjects—must be excluded from search scoring
    (eidos_dir / "deltas" / "dlt-2026-001-webhook.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001-WEBHOOK\n"
        "title: Add webhook HMAC signature replay timestamp check\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Verify webhook HMAC signatures.\n"
        "mutations:\n  - operation: modify\n    target: CMP-AUTH-SIGNER\n---\n= Delta\n",
        encoding="utf-8",
    )
    (eidos_dir / "memory" / "mem-webhook-hmac-1234.adoc").write_text(
        "---\ntype: agent/memory\nid: MEM-WEBHOOK-HMAC-1234\n"
        "title: Harden webhook HMAC signature replay timestamp validation\n"
        "category: feedback\nstatus: active\n"
        "summary: Always reject expired webhook HMAC signature timestamps.\n"
        "verified_at: '2026-12-05'\n---\n= Memory\n",
        encoding="utf-8",
    )
    (eidos_dir / "explorations" / "exp-2026-001-webhook.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-001-WEBHOOK\n"
        "title: Harden webhook HMAC signature replay timestamp validation\n"
        "status: adopted\n---\n= Exploration\n",
        encoding="utf-8",
    )
    (proj_root / "src").mkdir(parents=True, exist_ok=True)
    (proj_root / "src" / "auth.py").write_text(
        "def verify_hmac_signature(payload: bytes) -> bool:\n    return True\n", encoding="utf-8"
    )
    (proj_root / "src" / "ledger.py").write_text(
        "def append_invoice(amount: int) -> int:\n    return amount\n", encoding="utf-8"
    )
    (proj_root / "tests").mkdir(parents=True, exist_ok=True)
    (proj_root / "tests" / "test_auth.py").write_text("def test_auth():\n    assert True\n", encoding="utf-8")

    _git(root, "add", ".")
    _git(root, "commit", "-m", "chore: bootstrap billing repository skeleton")

    prefix = f"{subproject}/" if subproject else ""
    # 1. Strong match for CMP-AUTH-SIGNER
    _commit_file(
        root,
        f"{prefix}src/auth.py",
        "def verify_hmac_signature(payload: bytes) -> bool:\n    return bool(payload)\n",
        "feat(auth): harden webhook HMAC signature replay timestamp validation",
    )
    # 2. Second strong match for CMP-AUTH-SIGNER
    _commit_file(
        root,
        f"{prefix}src/auth.py",
        "def verify_hmac_signature(payload: bytes, ts: int = 0) -> bool:\n    return ts >= 0\n",
        "fix(auth): reject expired webhook HMAC signature timestamp",
    )
    # 3. Deliberate blind-spot commits for CMP-LEDGER (uses vocabulary absent from ledger.adoc)
    _commit_file(
        root,
        f"{prefix}src/ledger.py",
        "def append_invoice(amount: int) -> int:\n    return amount + 1\n",
        "fix(settlement): reconcile nocturnal clearinghouse disbursement batch",
    )
    _commit_file(
        root,
        f"{prefix}src/ledger.py",
        "def append_invoice(amount: int) -> int:\n    return amount + 2\n",
        "feat(settlement): handle clearinghouse disbursement retry jitter",
    )
    # 4. Test-only commit -> skipped as no_owned_code
    _commit_file(
        root,
        f"{prefix}tests/test_auth.py",
        "def test_auth():\n    assert 1 == 1\n",
        "test(auth): expand unit coverage for webhook signature replay checks",
    )
    # 5. Trivial commit subject -> skipped as trivial_subject
    _commit_file(
        root,
        f"{prefix}src/auth.py",
        "def verify_hmac_signature(payload: bytes, ts: int = 0) -> bool:\n    return ts >= 0 and bool(payload)\n",
        "wip fix",
    )
    # 6. Bulk commit (> max_files_per_commit=3 in test) -> skipped as bulk_commit
    for idx_i in range(4):
        p = proj_root / "src" / f"bulk_{idx_i}.py"
        p.write_text(f"X = {idx_i}\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "refactor(bulk): touch four temporary files across module")

    return proj_root, eidos_dir


def test_normalize_eval_query_preserves_scope_tokens() -> None:
    assert normalize_eval_query("feat(index,cli): add eval harness") == "index cli add eval harness"
    assert normalize_eval_query("fix!: preserve empty scope") == "preserve empty scope"
    assert normalize_eval_query("plain commit message") == "plain commit message"
    assert normalize_eval_query("   ") == ""


def test_git_replay_retrieval_eval_metrics_blind_spots_and_fallbacks(tmp_path: Path) -> None:
    """Verify INV-INDEX-GIT-REPLAY-EVAL: read-only replay, Recall@K/MRR/Hit@Budget, monorepo prefix, blind spots, and fallbacks."""
    # 1. Non-Git workspace fallback
    non_git = tmp_path / "non_git"
    (non_git / "eidos").mkdir(parents=True)
    (non_git / "eidos" / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-NONGIT\ntitle: NonGit\nstatus: active\n---\n= NonGit\n",
        encoding="utf-8",
    )
    ng_idx = get_architectural_index(repo_root=non_git, eidos_dir=non_git / "eidos")
    ng_report = ng_idx.evaluate_retrieval(window_commits=20, use_semantic=False)
    assert ng_report["status"] == "not_git_repo"
    assert ng_report["commits_evaluated"] == 0

    # 2. Unborn Git repo (0 commits) & shallow/young history fallback (< 5 commits)
    shallow = tmp_path / "shallow"
    shallow.mkdir()
    _init_git_repo(shallow)
    (shallow / "eidos").mkdir()
    (shallow / "eidos" / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-SHALLOW\ntitle: Shallow\nstatus: active\n---\n= Shallow\n",
        encoding="utf-8",
    )
    sh_idx = get_architectural_index(repo_root=shallow, eidos_dir=shallow / "eidos")
    unborn_report = sh_idx.evaluate_retrieval(window_commits=20, use_semantic=False)
    assert unborn_report["status"] == "insufficient_history"
    assert unborn_report["commits_scanned"] == 0
    assert unborn_report["mode"] == "lexical"

    _git(shallow, "add", ".")
    _git(shallow, "commit", "-m", "chore: initial shallow commit")
    sh_report = sh_idx.evaluate_retrieval(window_commits=20, use_semantic=False)
    assert sh_report["status"] == "insufficient_history"
    assert sh_report["commits_scanned"] == 1

    # 3. Monorepo nested sub-project full evaluation + real WAL-safe read-only DB check
    mono_root = tmp_path / "monorepo"
    mono_root.mkdir()
    proj_root, eidos_dir = _create_eval_repo(mono_root, subproject="packages/billing")
    idx = get_architectural_index(repo_root=proj_root, eidos_dir=eidos_dir)
    idx.sync(force=True)

    # Keep a single probe connection open ACROSS replay so PRAGMA data_version actually detects WAL writes
    db_path = Path(idx.db_path)
    wal_path = Path(f"{db_path}-wal")
    probe_conn = sqlite3.connect(str(db_path))
    before_dv = probe_conn.execute("PRAGMA data_version;").fetchone()[0]
    before_wal = (wal_path.stat().st_size, wal_path.stat().st_mtime_ns) if wal_path.exists() else None
    before_status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=mono_root, capture_output=True, text=True, check=True
    ).stdout

    try:
        report = evaluate_retrieval_from_git_history(
            idx,
            window_commits=50,
            max_files_per_commit=3,
            top_k=5,
            tier="guardrails",
            use_semantic=False,
            compare_semantic=True,
        )
        data = report.to_dict()
        after_dv = probe_conn.execute("PRAGMA data_version;").fetchone()[0]
    finally:
        probe_conn.close()

    after_wal = (wal_path.stat().st_size, wal_path.stat().st_mtime_ns) if wal_path.exists() else None
    after_status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=mono_root, capture_output=True, text=True, check=True
    ).stdout
    assert after_dv == before_dv
    assert after_wal == before_wal
    assert after_status == before_status

    assert data["status"] == "ok"
    assert data["mode"] == "lexical"
    assert data["commits_evaluated"] == 4
    assert data["commits_skipped_by_reason"].get("bulk_commit", 0) >= 1
    assert data["commits_skipped_by_reason"].get("trivial_subject", 0) >= 1
    assert data["commits_skipped_by_reason"].get("no_owned_code", 0) >= 1
    # Exact MRR == 0.5 proves DLT-*, MEM-*, and EXP-* did not demote CMP-AUTH-SIGNER from rank 1
    assert data["search_mrr"] == 0.5
    assert data["search_recall_at_k"] == 0.5
    assert data["context_hit_rate"] == 0.5
    # File recall must NOT be inflated above 0.5 by parent CNT-API directory source_path
    assert data["context_file_recall"] == 0.5
    assert data["semantic_comparison"]["status"] == "semantic_unavailable"

    # Blind-spot component must rank CMP-LEDGER (missed both settlement commits)
    blind_ids = [bs["component_id"] for bs in data["blind_spot_components"]]
    assert "CMP-LEDGER" in blind_ids
    ledger_bs = next(bs for bs in data["blind_spot_components"] if bs["component_id"] == "CMP-LEDGER")
    assert ledger_bs["commits"] == 2
    assert ledger_bs["misses"] == 2
    assert ledger_bs["context_recall"] == 0.0
    assert len(ledger_bs["sample_missed_subjects"]) == 2

    # 4. Synthetic --compare-semantic single-pass query_embedding verification (pure stdlib bytes, no numpy needed!)
    conn = idx._get_connection()
    import struct

    def _pack(vals: list[float]) -> bytes:
        return struct.pack(f"<{len(vals)}f", *vals)

    fts_rows = conn.execute("SELECT entity_id FROM specs_fts;").fetchall()
    for row in fts_rows:
        eid = str(row["entity_id"])
        vec = [0.0, 1.0, 0.0, 0.0] if eid == "CMP-LEDGER" else [1.0, 0.0, 0.0, 0.0]
        conn.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) "
            "VALUES (?, ?, ?, ?);",
            (eid, f"sha-{eid}", "test-model", _pack(vec)),
        )
    conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_sync_complete', '1');")
    conn.commit()

    encode_calls: list[str] = []

    def _fake_encode(query_text: str) -> bytes:
        encode_calls.append(query_text)
        if "clearinghouse" in query_text.lower() or "disbursement" in query_text.lower():
            return _pack([0.0, 1.0, 0.0, 0.0])
        return _pack([1.0, 0.0, 0.0, 0.0])

    cmp_data = idx.evaluate_retrieval(
        window_commits=50,
        max_files_per_commit=3,
        top_k=5,
        tier="guardrails",
        compare_semantic=True,
        sync=False,
        encode_fn=_fake_encode,
    )
    assert cmp_data["status"] == "ok"
    assert cmp_data["mode"] == "hybrid_rrf"
    assert cmp_data["semantic_comparison"]["status"] == "ok"
    assert cmp_data["semantic_comparison"]["delta"]["context_component_recall"] >= 0.0
    # Single-pass guarantee: each unique commit query encoded strictly once (4 calls, never 3x = 12)
    assert len(encode_calls) == 4


def test_index_eval_cli_json_rich_and_invalid_tier(tmp_path: Path) -> None:
    """Verify `eidos index eval` CLI in JSON, Rich, skipped, and invalid-tier modes."""
    repo_root = tmp_path / "cli_repo"
    repo_root.mkdir()
    _proj_root, eidos_dir = _create_eval_repo(repo_root)

    res_json = runner.invoke(
        app,
        ["index", "eval", "--commits", "50", "--max-files", "3", "--no-semantic", "--path", str(eidos_dir), "--json"],
    )
    assert res_json.exit_code == 0, res_json.output
    payload = json.loads(res_json.output)
    assert payload["status"] == "ok"
    assert payload["commits_evaluated"] == 4

    res_rich = runner.invoke(
        app,
        ["index", "eval", "--commits", "50", "--max-files", "3", "--compare-semantic", "--path", str(eidos_dir)],
    )
    assert res_rich.exit_code == 0, res_rich.output
    assert "Retrieval Evaluation" in res_rich.output
    assert "CMP-LEDGER" in res_rich.output

    res_bad = runner.invoke(
        app,
        ["index", "eval", "--tier", "invalid_tier", "--path", str(eidos_dir), "--json"],
    )
    assert res_bad.exit_code == 1
    assert "Invalid --tier" in res_bad.output

    res_bad_rich = runner.invoke(
        app,
        ["index", "eval", "--tier", "invalid_tier", "--path", str(eidos_dir)],
    )
    assert res_bad_rich.exit_code == 1
    assert "Invalid --tier" in res_bad_rich.output


def test_eval_harness_edge_cases_and_rich_semantic_comparison(tmp_path: Path, monkeypatch) -> None:
    """Cover CAP/INV/CTR hit mapping, CNT fallback, no_evaluative_commits, git_error, and Rich comparison rendering."""
    # 1. Repo with CAP/INV/CTR + container-only file + no_evaluative_commits
    repo = tmp_path / "edge_repo"
    repo.mkdir()
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "architecture" / "contracts").mkdir(parents=True)
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-EDGE\ntitle: Edge\nstatus: active\n---\n= Edge\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "domain.adoc").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\n---\n= Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "svc.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-SVC\ntitle: Edge Service\nstatus: active\n"
        "container_type: web_app\nruntime: Python 3.12\ndomain: DOM-CORE\nsource_path: src\n"
        "contracts:\n  provides:\n    - CTR-SVC-API\n---\n= Svc\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "contracts" / "svc.adoc").write_text(
        "---\ntype: tech/contract\nid: CTR-SVC-API\ntitle: Svc API\nstatus: active\n"
        "version: '1.0.0'\nprotocol: other\ncustom_protocol: custom\ncontainer: CNT-SVC\n---\n= API\n",
        encoding="utf-8",
    )
    inv_token = "INV" + "-EDGE-ONE"
    (eidos_dir / "domains" / "core" / "capabilities" / "cap.adoc").write_text(
        "---\ntype: product/capability\nid: CAP-EDGE\ntitle: Edge Capability\ndomain: DOM-CORE\n"
        "status: active\nversion: '1.0.0'\ntechnical:\n  containers:\n    - CNT-SVC\n"
        f"  invariants:\n    - id: {inv_token}\n      rule: Edge rule\n      test_binding: TBD\n---\n= Cap\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "only_cnt.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / "README.md").write_text("# Edge\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")

    # 5 docs-only commits -> reaches >=5 history floor but yields no_evaluative_commits
    for i in range(5):
        _commit_file(repo, "README.md", f"# Edge {i}\n", f"docs: update readme note number {i} details")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    # Also exercise default conn=None path of build_tiered_context_slice
    ctx = idx.get_tiered_context_slice(task="Edge Service", use_semantic=False)
    assert any(c["id"] == "CNT-SVC" for c in ctx.components)

    no_eval = idx.evaluate_retrieval(window_commits=20, use_semantic=False)
    assert no_eval["status"] == "no_evaluative_commits"

    # Skipped status Rich rendering
    res_skip = runner.invoke(app, ["index", "eval", "--no-semantic", "--path", str(eidos_dir)])
    assert res_skip.exit_code == 0
    assert "Retrieval eval skipped" in res_skip.output

    # Add a container-only source commit to exercise CNT fallback + CAP/CTR/DOM edge mapping
    _commit_file(
        repo,
        "src/only_cnt.py",
        "def run():\n    return 2\n",
        "feat(svc): update Edge Service API capability contract logic",
    )
    cnt_eval = idx.evaluate_retrieval(window_commits=20, use_semantic=False)
    assert cnt_eval["status"] == "ok"
    assert cnt_eval["commits_evaluated"] == 1

    # Rich comparison table rendering when semantic_comparison status == "ok"
    fake_result = {
        "status": "ok",
        "window_commits": 20,
        "max_files_per_commit": 15,
        "top_k": 5,
        "tier": "guardrails",
        "mode": "hybrid_rrf",
        "commits_scanned": 6,
        "commits_evaluated": 1,
        "commits_skipped_by_reason": {},
        "search_recall_at_k": 1.0,
        "search_mrr": 1.0,
        "context_hit_rate": 1.0,
        "context_component_recall": 1.0,
        "context_file_recall": 1.0,
        "mean_context_tokens": 120.0,
        "blind_spot_components": [],
        "semantic_comparison": {
            "status": "ok",
            "lexical": {
                "search_recall_at_k": 0.5,
                "search_mrr": 0.5,
                "context_hit_rate": 0.5,
                "context_component_recall": 0.5,
            },
            "hybrid_rrf": {
                "search_recall_at_k": 1.0,
                "search_mrr": 1.0,
                "context_hit_rate": 1.0,
                "context_component_recall": 1.0,
            },
            "delta": {
                "search_recall_at_k": 0.5,
                "search_mrr": 0.5,
                "context_hit_rate": 0.5,
                "context_component_recall": 0.5,
            },
        },
        "duration_ms": 12.3,
        "note": "Test note.",
    }
    monkeypatch.setattr(idx, "evaluate_retrieval", lambda **kwargs: fake_result)
    res_cmp = runner.invoke(app, ["index", "eval", "--compare-semantic", "--path", str(eidos_dir)])
    assert res_cmp.exit_code == 0
    assert "Lexical BM25 vs. Hybrid RRF Comparison" in res_cmp.output
