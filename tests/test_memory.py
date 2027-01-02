"""Tests for CMP-MEMORY-ENGINE and CMP-CLI-MEMORY-COMMANDS (INV-MEMORY-LIFECYCLE-AND-SANITIZER, INV-MEMORY-CLI-AND-SKILL-PARITY)."""

from __future__ import annotations

import subprocess
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.semantic import pack_embedding_f32
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory import (
    add_memory,
    archive_memory,
    audit_memories,
    detect_memory_overlaps,
    find_memory_by_id_or_path,
    generate_memory_id,
    infer_memory_entities_for_paths,
    list_memories,
    promote_memory,
    resolve_promotion_target,
    sanitize_memory_markdown_body,
    search_memories,
    show_memory,
    update_memory,
    verify_memory,
)
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import SpecValidator
from tests._helpers import commit_all, init_git_repo, run_git


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return run_git(cwd, *args, check=False)


def _setup_memory_repo(tmp_path: Path, name: str = "mem_cli_repo") -> tuple[Path, Path, str]:
    repo = tmp_path / name
    init_git_repo(repo)

    init_repository(repo, title="Team Memory Test Repo")
    eidos_dir = repo / "eidos"
    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "policies").mkdir(parents=True, exist_ok=True)

    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\n---\n# Core Domain\n",
        encoding="utf-8",
    )
    (eidos_dir / "policies" / "pol-zero-ai.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-CORE-ZERO-AI\n"
        'title: "Zero Remote AI API Dependency"\n'
        "status: active\n"
        "category: governance\n"
        "severity: blocking\n"
        "invariants:\n"
        "  - id: INV-FIXTURE-ZERO-AI\n"  # eidos:fixture
        '    rule: "Never invoke remote OpenAI Anthropic or Gemini LLM APIs from deterministic offline CLI commands."\n'
        "---\n# Zero Remote AI Policy\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "cnt-core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Container\n"
        "status: active\n"
        "domain: DOM-CORE\n"
        "container_type: library\n"
        "runtime: Python 3.12\n"
        "source_path: src/core\n"
        "decisions:\n"
        "  - id: DEC-CORE-SQLITE-REAL\n"
        '    title: "Use Real SQLite DBs In Tests"\n'
        '    decision: "Always construct real temporary SQLite databases via tmp_path in storage tests."\n'
        '    rationale: "Mocked cursors hide FTS5 trigger regressions."\n'
        "---\n# Core Container\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-db.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE-DB\n"
        "title: CoreStorage\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core/db.py\n"
        "---\n# CoreStorage\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities" / "cap-core.md").write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-CORE-001\n"
        "title: Core Storage Reliability\n"
        "domain: DOM-CORE\n"
        "status: active\n"
        "technical:\n"
        "  containers: [CNT-CORE]\n"
        "  components: [CMP-CORE-DB]\n"
        "  invariants:\n"
        "    - id: INV-FIXTURE-DB-WAL\n"  # eidos:fixture
        '      rule: "SQLite storage tests must use real tmp_path WAL databases rather than mocked cursors."\n'
        "---\n# Core Storage Reliability\n",
        encoding="utf-8",
    )
    (repo / "src" / "core").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "core" / "db.py").write_text("def open_db():\n    return True\n", encoding="utf-8")

    head_sha = commit_all(repo, "initial")
    return repo, eidos_dir, head_sha


def test_memory_lifecycle_sanitizer_overlap_and_promotion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-MEMORY-LIFECYCLE-AND-SANITIZER: collision-resistant IDs, zero-warning AsciiDoc sanitizer, calibrated BM25 & pre-computed Harrier overlap detection, freshness verification, archiving, and standalone/embedded promotion."""
    # 1. Collision-resistant ID generation: word-boundary trimming, empty fallback, on-disk re-roll
    mid_long, fn_long = generate_memory_id(
        "Never mock SQLite database cursors in integration tests for FTS5 indexing engines"
    )
    assert mid_long.startswith("MEM-")
    assert fn_long.startswith("mem-") and fn_long.endswith(".md")
    assert len(fn_long.removeprefix("mem-").removesuffix(".md")) <= 36 + 5
    mid_empty, _ = generate_memory_id("!!!   ---")
    assert mid_empty.startswith("MEM-NOTE-")

    # 2. Strict Eidos Markdown body sanitizer on adversarial agent inputs
    raw_adv = (
        "## Do Not Mock SQLite\r\n"
        "#### Skipped Level 4\r\n"
        "Before\r\n---\r\nAfter\r\n"
        "Raw <script>alert(1)</script> tag\r\n"
        "Items:\r\n"
        "- Top item\r\n"
        "\t\t- Deep jump clamped\r\n"
        "```python\r\n"
        "def test_ok(tmp_path):\r\n"
        "    assert True\r\n"
        "```\r\n"
        "Unclosed:\r\n"
        "```\r\n"
        "plain block\r\n"
    )
    san = sanitize_memory_markdown_body(raw_adv)
    assert "**Do Not Mock SQLite**" in san
    assert "**Skipped Level 4**" in san
    assert "\n---\n" in san
    assert r"\<script>alert(1)\</script>" in san
    assert "- Top item" in san
    assert "  - Deep jump clamped" in san
    assert "```python\ndef test_ok(tmp_path):" in san
    assert "```text\nplain block\n```" in san
    assert san.count("```") == 4  # closed both fenced blocks cleanly
    assert "##" not in san and "====" not in san

    # Markdown fenced code block is preserved intact
    native_md = sanitize_memory_markdown_body("```bash\nuv run pytest\n```\n")
    assert "```bash\nuv run pytest\n```" in native_md
    assert "'''" not in native_md

    # 3. Hermetic repository lifecycle
    repo, eidos_dir, head_sha = _setup_memory_repo(tmp_path)
    today = date(2026, 11, 25)

    # Reject invalid inputs cleanly
    with pytest.raises(ValueError, match="title"):
        add_memory(eidos_dir, title="   ", category="feedback", summary="s", use_semantic=False)
    with pytest.raises(ValueError, match="client-native memory"):
        add_memory(eidos_dir, title="Prefer concise replies", category="user", summary="s", use_semantic=False)
    with pytest.raises(ValueError, match="Invalid category"):
        add_memory(eidos_dir, title="Bad cat", category="bogus", summary="s", use_semantic=False)
    with pytest.raises(ValueError, match="summary cannot be empty"):
        add_memory(eidos_dir, title="No sum", category="feedback", summary="   ", use_semantic=False)
    with pytest.raises(ValueError, match="exceeds 220"):
        add_memory(eidos_dir, title="Long sum", category="feedback", summary="x" * 221, use_semantic=False)
    with pytest.raises(ValueError, match="Invalid initial status"):
        add_memory(eidos_dir, title="Bad st", category="feedback", summary="ok", status="archived", use_semantic=False)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        add_memory(
            eidos_dir, title="Bad exp", category="project", summary="ok", expires_at="11/25/2026", use_semantic=False
        )
    with pytest.raises(ValueError, match="cannot be empty"):
        find_memory_by_id_or_path(eidos_dir, "   ")
    with pytest.raises(ValueError, match="not found"):
        find_memory_by_id_or_path(eidos_dir, "MEM-DOES-NOT-EXIST-0000")
    assert detect_memory_overlaps(eidos_dir, "", "", use_semantic=False) == {
        "duplicate_memories": [],
        "spec_overlaps": [],
    }
    assert search_memories(eidos_dir, "   ", use_semantic=False) == []
    assert list_memories(eidos_dir) == []

    # Add first active anchored memory
    res1 = add_memory(
        eidos_dir,
        title="Use real SQLite WAL tmp_path in storage tests",
        category="feedback",
        summary="Always use real temporary SQLite tmp_path DBs; mocked cursors hide FTS5 trigger bugs.",
        guidance="## Testing Rule\n- Pass tmp_path to ArchitecturalIndex\n```python\ndb = tmp_path / 'index.db'\n```",
        why="Mocked cursors previously masked an FTS5 delete-trigger bug.",
        entities=["CMP-CORE-DB"],
        paths=["src/core/db.py"],
        expires_at="2027-01-15",
        use_semantic=False,
        today=today,
    )
    mem1_id = res1["id"]
    mem1_path = Path(res1["path"])
    assert mem1_path.is_file()
    assert res1["verified_commit"] == head_sha
    assert res1["verified_at"] == today.isoformat()
    assert SpecValidator().validate_document(parse_spec_file(mem1_path)) == []

    # Verify duplicate BM25 detection when adding a closely paraphrased second memory
    res_dup = add_memory(
        eidos_dir,
        title="Avoid mocking SQLite cursors in storage tests",
        category="feedback",
        summary="Always use real temporary SQLite tmp_path DBs instead of mocking cursors so FTS5 triggers run.",
        entities=["CMP-CORE-DB"],
        paths=["src/core/db.py"],
        use_semantic=False,
        today=today,
    )
    assert any(d["id"] == mem1_id and d["method"] == "bm25" for d in res_dup["warnings"]["duplicate_memories"])

    # Verify BM25 spec overlap detection against POL-CORE-ZERO-AI / synthetic fixture invariant
    ov_spec = detect_memory_overlaps(
        eidos_dir,
        "Never call remote OpenAI Anthropic Gemini LLM APIs",
        "Deterministic offline CLI commands must never invoke remote OpenAI Anthropic or Gemini LLM APIs.",
        use_semantic=False,
    )
    inv_zero_ai = "INV-FIXTURE-ZERO-AI"  # eidos:fixture
    assert any(o["id"] in ("POL-CORE-ZERO-AI", inv_zero_ai) for o in ov_spec["spec_overlaps"])

    # Verify pre-computed semantic BLOB overlap path (both detect_memory_overlaps and audit_memories)
    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    conn = idx._get_connection()
    unit_a = np.zeros(8, dtype=np.float32)
    unit_a[0] = 1.0
    unit_b = np.zeros(8, dtype=np.float32)
    unit_b[1] = 1.0
    blob_a = pack_embedding_f32(unit_a)
    blob_b = pack_embedding_f32(unit_b)
    from eidos.core.index.semantic import HARRIER_MODEL_ID

    for row in conn.execute(
        "SELECT id, type, embed_sha256 FROM entities WHERE id IN (SELECT entity_id FROM specs_fts);"
    ).fetchall():
        blob = blob_a if row["id"] in (mem1_id, res_dup["id"], "POL-CORE-ZERO-AI") else blob_b
        conn.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            (row["id"], row["embed_sha256"] or "sha", HARRIER_MODEL_ID, blob),
        )
    conn.commit()

    class _FakeEngine:
        def encode_texts(self, texts: list[str], *, is_query: bool = False) -> list[bytes]:
            return [blob_a for _ in texts]

    import eidos.core.index.semantic as sem_mod

    monkeypatch.setattr(sem_mod, "get_semantic_engine", lambda _eidos_dir: _FakeEngine())
    sem_ov = detect_memory_overlaps(eidos_dir, "Query", "Same vector", exclude_id=res_dup["id"], use_semantic=True)
    assert any(d["id"] == mem1_id and d["method"] == "semantic" for d in sem_ov["duplicate_memories"])
    assert any(o["id"] == "POL-CORE-ZERO-AI" and o["method"] == "semantic" for o in sem_ov["spec_overlaps"])

    sem_audit = audit_memories(eidos_dir, check_overlaps=True, use_semantic=True, today=today)
    assert any(p["method"] == "semantic" for p in sem_audit["duplicate_pairs"])
    assert any(o["spec_id"] == "POL-CORE-ZERO-AI" and o["method"] == "semantic" for o in sem_audit["spec_overlaps"])

    # Verify list_memories filters, search_memories, show_memory, and ambiguous prefix rejection
    assert len(list_memories(eidos_dir, category="feedback", status="active", entity="CMP-CORE-DB")) == 2
    assert list_memories(eidos_dir, category="reference") == []
    with pytest.raises(ValueError, match="Invalid category filter"):
        list_memories(eidos_dir, category="bad")
    with pytest.raises(ValueError, match="Invalid status filter"):
        list_memories(eidos_dir, status="bad")
    with pytest.raises(ValueError, match="Ambiguous"):
        find_memory_by_id_or_path(eidos_dir, "MEM-")

    hits = search_memories(eidos_dir, "SQLite FTS5 trigger", use_semantic=False, today=today)
    assert any(h["id"] == mem1_id and h["freshness"] == "fresh" for h in hits)

    detail = show_memory(eidos_dir, mem1_id, today=today)
    assert detail["id"] == mem1_id
    assert "Testing Rule" in detail["guidance"]
    assert "FTS5 delete-trigger" in detail["why"]
    assert detail["freshness"] == "fresh"

    # Reject non-memory spec file passed to show/verify/archive/promote
    dom_path = eidos_dir / "domains" / "core" / "domain.md"
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        show_memory(eidos_dir, str(dom_path))

    # Verify re-stamping + clear_expires
    ver_res = verify_memory(eidos_dir, mem1_id, clear_expires=True, today=today + timedelta(days=2))
    assert ver_res["verified_at"] == (today + timedelta(days=2)).isoformat()
    assert ver_res["expires_at"] is None
    assert ver_res["freshness"] == "fresh"

    # Add stale (deleted path) + expired memories for audit coverage
    res_stale = add_memory(
        eidos_dir,
        title="Legacy helper cleanup",
        category="project",
        summary="Legacy cleanup note pointing at removed file.",
        paths=["src/core/removed.py"],
        use_semantic=False,
        today=today,
    )
    res_exp = add_memory(
        eidos_dir,
        title="Release freeze window",
        category="project",
        summary="Hold non-bugfix merges until release tag.",
        expires_at=(today - timedelta(days=1)).isoformat(),
        use_semantic=False,
        today=today,
    )

    # BM25 audit sees stale, expired, and duplicate pairs
    bm25_audit = audit_memories(eidos_dir, check_overlaps=True, use_semantic=False, today=today)
    assert bm25_audit["stale"] == 1
    assert bm25_audit["expired"] == 1
    assert bm25_audit["stale_memories"][0]["id"] == res_stale["id"]
    assert bm25_audit["expired_memories"][0]["id"] == res_exp["id"]
    assert len(bm25_audit["duplicate_pairs"]) >= 1

    # Archive duplicate memory with reason
    arch_res = archive_memory(eidos_dir, res_dup["id"], reason="Superseded by " + mem1_id)
    assert arch_res["status"] == "archived"
    assert "/memory/archive/" in f"/{arch_res['relative_path']}"
    assert Path(arch_res["path"]).is_file()
    assert not Path(res_dup["path"]).exists()
    assert "## Archive Note" in Path(arch_res["path"]).read_text(encoding="utf-8")

    # Promotion target resolution: standalone POL-*, child INV-*, embedded DEC-*, and negative checks
    assert resolve_promotion_target(eidos_dir, "POL-CORE-ZERO-AI", kind="policy")["kind"] == "product/policy"
    inv_db_wal = "INV-FIXTURE-DB-WAL"  # eidos:fixture
    assert resolve_promotion_target(eidos_dir, inv_db_wal, kind="invariant")["kind"] == "invariant"
    dec_res = resolve_promotion_target(eidos_dir, "DEC-CORE-SQLITE-REAL", kind="decision")
    assert dec_res["kind"] == "decision" and dec_res["owner_id"] == "CNT-CORE"

    with pytest.raises(ValueError, match="cannot be empty"):
        resolve_promotion_target(eidos_dir, "   ")
    with pytest.raises(ValueError, match="Invalid promotion kind"):
        resolve_promotion_target(eidos_dir, "DEC-CORE-SQLITE-REAL", kind="bogus")
    with pytest.raises(ValueError, match="expects a 'DEC-\\*'"):
        resolve_promotion_target(eidos_dir, "POL-CORE-ZERO-AI", kind="decision")
    with pytest.raises(ValueError, match="does not exist"):
        resolve_promotion_target(eidos_dir, "DEC-NONEXISTENT-999", kind="decision")

    # Promote with archive=True (moves to archive/) and archive=False (stays in memory/)
    prom_arch = promote_memory(eidos_dir, mem1_id, to_kind="decision", spec_id="DEC-CORE-SQLITE-REAL", archive=True)
    assert prom_arch["status"] == "promoted"
    assert prom_arch["promoted_to"] == "DEC-CORE-SQLITE-REAL"
    assert "/memory/archive/" in f"/{prom_arch['relative_path']}"
    assert SpecValidator().validate_document(parse_spec_file(Path(prom_arch["path"]))) == []

    prom_keep = promote_memory(
        eidos_dir,
        res_exp["id"],
        to_kind="policy",
        spec_id="POL-CORE-ZERO-AI",
        archive=False,
    )
    assert prom_keep["status"] == "promoted"
    assert "/memory/archive/" not in f"/{prom_keep['relative_path']}"

    # On-disk collision re-roll check (using existing memory dir)
    _, fn_unique = generate_memory_id("Use real SQLite WAL tmp_path in storage tests", eidos_dir)
    assert fn_unique != mem1_path.name

    # 4. DLT-2026-182: optional summary auto-derivation, deterministic path-to-entity auto-anchoring, and update_memory
    (repo / "src" / "core" / "other.py").write_text("def helper():\n    return 2\n", encoding="utf-8")
    assert infer_memory_entities_for_paths(eidos_dir, []) == []
    assert infer_memory_entities_for_paths(eidos_dir, ["/abs/outside.py", "../escape.py"]) == []
    # Exact component file resolves to CMP-CORE-DB (more specific than parent CNT-CORE)
    assert infer_memory_entities_for_paths(eidos_dir, ["src/core/db.py"]) == ["CMP-CORE-DB"]
    # Container-only file without a CMP-* falls back to CNT-CORE
    assert infer_memory_entities_for_paths(eidos_dir, ["src/core/other.py"]) == ["CNT-CORE"]
    # Glob and planned-glob fallback resolution
    assert set(infer_memory_entities_for_paths(eidos_dir, ["src/core/*.py"])) == {"CMP-CORE-DB", "CNT-CORE"}
    assert infer_memory_entities_for_paths(eidos_dir, ["src/core/future_dir/*.py"]) == ["CNT-CORE"]

    # Optional summary auto-derived from first guidance sentence (skipping fences & stripping bullet/heading markers)
    long_guidance_sentence = "Always pass --no-semantic in local unit tests so CPU ONNX inference never stalls " + (
        "during CI verification " * 12
    )
    res_auto = add_memory(
        eidos_dir,
        title="Skip ONNX semantic sync in unit tests",
        category="feedback",
        summary=None,
        guidance=f"```bash\nuv run pytest\n```\n- {long_guidance_sentence}. Second sentence ignored.",
        paths=["src/core/db.py"],
        auto_entities=True,
        use_semantic=False,
        today=today,
    )
    assert len(res_auto["summary"]) <= 220 and res_auto["summary"].endswith("...")
    assert res_auto["summary"].startswith("Always pass --no-semantic")
    assert res_auto["inferred_entities"] == ["CMP-CORE-DB"]
    assert res_auto["targets"]["entities"] == ["CMP-CORE-DB"]

    # Auto-summary falls back to title when guidance is empty or code-block-only; auto_entities=False skips inference
    from eidos.core.lifecycle.memory import _derive_memory_summary, _extract_raw_memory_sections

    assert _derive_memory_summary("T", "```bash\necho hi\n```\n\n## Heading summary") == "Heading summary"
    assert _derive_memory_summary("T", "---\n## Markdown Heading") == "Markdown Heading"
    assert _derive_memory_summary("T", "1. Ordered step one.") == "Ordered step one."
    assert _derive_memory_summary("T", "2. Second ordered step.") == "Second ordered step."
    assert _derive_memory_summary("T", "1) Paren ordered step; 2) Next step.") == "Paren ordered step; 2) Next step."
    assert _derive_memory_summary("T", "Pass flags (e.g. --no-cov) to pytest for fast runs. Second.") == (
        "Pass flags (e.g. --no-cov) to pytest for fast runs."
    )
    assert _derive_memory_summary("T", "Use pnpm vs. npm in frontend. Second.") == "Use pnpm vs. npm in frontend."
    assert _derive_memory_summary("T", "> [!IMPORTANT]\n<!-- internal comment -->\n---\n- Always run pnpm build.") == (
        "Always run pnpm build."
    )
    assert _extract_raw_memory_sections("Plain body with no h2") == ("Plain body with no h2", "", "", "Why", [])
    assert _extract_raw_memory_sections(
        "# Memory: Demo\n\nPreamble line.\n\n## Guidance\n```markdown\n## Public Surface\n* foo()\n```\n\n## Rationale\nKeep why heading.\n\n## Extra Notes\nKeep Y\n"
    ) == (
        "Preamble line.",
        "```markdown\n## Public Surface\n* foo()\n```",
        "Keep why heading.",
        "Rationale",
        [("Extra Notes", "Keep Y")],
    )

    # Path normalization deduplicates './src/core/db.py' and 'src/core/db.py'
    res_norm = add_memory(
        eidos_dir,
        title="Normalized path dedup test",
        summary="Dedup leading dot-slash paths.",
        paths=["./src/core/db.py", "src/core/db.py"],
        use_semantic=False,
        today=today,
    )
    assert res_norm["targets"]["paths"] == ["src/core/db.py"]

    # update_memory preserves preamble, AsciiDoc listing block containing '== Public Surface', and '== Rationale' heading
    code_mem_path = eidos_dir / "memory" / "mem-code-block-preserve-7c1d.md"
    code_mem_path.write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-CODE-BLOCK-PRESERVE-7C1D\n"
        'title: "Preserve code block headings"\n'
        "category: feedback\n"
        "status: active\n"
        'summary: "Do not split H2 inside listing blocks."\n'
        'verified_at: "2026-11-25"\n'
        "---\n"
        "# Memory: Preserve code block headings\n\n"
        "Important preamble note.\n\n"
        "## Guidance\n\n"
        "```markdown\n"
        "## Public Surface\n"
        "* `run()`\n"
        "```\n\n"
        "## Rationale\n\n"
        "Original rationale.\n",
        encoding="utf-8",
    )
    update_memory(eidos_dir, "MEM-CODE-BLOCK-PRESERVE-7C1D", summary="Updated summary only.", use_semantic=False)
    updated_code_text = code_mem_path.read_text(encoding="utf-8")
    assert "Important preamble note." in updated_code_text
    assert "```markdown\n## Public Surface\n* `run()`\n```" in updated_code_text
    assert "## Rationale\n\nOriginal rationale." in updated_code_text
    code_mem_path.unlink()
    Path(res_norm["path"]).unlink()

    res_title_sum = add_memory(
        eidos_dir,
        title="Pin Python 3.12 in local virtualenv",
        category="feedback",
        summary=None,
        guidance="```bash\nuv venv\n```",
        paths=["src/core/db.py"],
        auto_entities=False,
        use_semantic=False,
        today=today,
    )
    assert res_title_sum["summary"] == "Pin Python 3.12 in local virtualenv"
    assert res_title_sum["inferred_entities"] == []
    assert "entities" not in res_title_sum["targets"]

    # update_memory preserves untouched multiline code blocks losslessly, merges/replaces targets, re-stamps verification
    upd_preserve = update_memory(
        eidos_dir,
        res_auto["id"],
        why="CPU ONNX loading adds 30s per worker.",
        use_semantic=False,
        today=today + timedelta(days=1),
    )
    assert upd_preserve["verified_at"] == (today + timedelta(days=1)).isoformat()
    assert upd_preserve["freshness"] == "fresh"
    preserved_text = Path(upd_preserve["path"]).read_text(encoding="utf-8")
    assert "```bash\nuv run pytest\n```" in preserved_text
    assert "## Why\n\nCPU ONNX loading adds 30s per worker." in preserved_text

    # Merge new path + auto-infer CNT-CORE alongside existing CMP-CORE-DB
    upd_merge = update_memory(
        eidos_dir,
        res_auto["id"],
        title="Skip ONNX semantic sync in fast unit tests",
        summary="Always pass --no-semantic in unit tests to avoid CPU ONNX stalls.",
        guidance="Run `eidos index sync --no-semantic` in tests.",
        paths=["src/core/other.py"],
        expires_at="2027-06-01",
        status="draft",
        use_semantic=False,
        today=today + timedelta(days=2),
    )
    assert upd_merge["status"] == "draft"
    assert upd_merge["freshness"] == "draft"
    assert upd_merge["expires_at"] == "2027-06-01"
    assert set(upd_merge["targets"]["entities"]) == {"CMP-CORE-DB", "CNT-CORE"}
    assert set(upd_merge["targets"]["paths"]) == {"src/core/db.py", "src/core/other.py"}

    # Replace targets cleanly + clear_expires + reactivate
    upd_replace = update_memory(
        eidos_dir,
        res_auto["id"],
        category="project",
        paths=["src/core/other.py"],
        replace_targets=True,
        auto_entities=True,
        clear_expires=True,
        status="active",
        use_semantic=False,
        today=today + timedelta(days=3),
    )
    assert upd_replace["category"] == "project"
    assert upd_replace["expires_at"] is None
    assert upd_replace["targets"] == {"entities": ["CNT-CORE"], "paths": ["src/core/other.py"]}

    # Replace targets with empty clears targets completely (turns into global note)
    upd_global = update_memory(
        eidos_dir,
        res_auto["id"],
        replace_targets=True,
        use_semantic=False,
        today=today + timedelta(days=3),
    )
    assert upd_global["targets"] == {}
    assert "targets" not in parse_spec_file(Path(upd_global["path"])).frontmatter

    # update_memory negative guards
    with pytest.raises(ValueError, match="Cannot combine"):
        update_memory(eidos_dir, res_auto["id"], expires_at="2027-01-01", clear_expires=True, use_semantic=False)
    with pytest.raises(ValueError, match="archived or promoted"):
        update_memory(eidos_dir, prom_arch["id"], summary="Nope", use_semantic=False)
    with pytest.raises(ValueError, match="archived or promoted"):
        update_memory(eidos_dir, arch_res["id"], summary="Nope", use_semantic=False)
    with pytest.raises(ValueError, match="client-native memory"):
        update_memory(eidos_dir, res_auto["id"], category="user", use_semantic=False)
    with pytest.raises(ValueError, match="Invalid category"):
        update_memory(eidos_dir, res_auto["id"], category="bogus", use_semantic=False)
    with pytest.raises(ValueError, match="Invalid status"):
        update_memory(eidos_dir, res_auto["id"], status="archived", use_semantic=False)
    with pytest.raises(ValueError, match="title cannot be empty"):
        update_memory(eidos_dir, res_auto["id"], title="   ", use_semantic=False)
    with pytest.raises(ValueError, match="summary cannot be empty"):
        update_memory(eidos_dir, res_auto["id"], summary="   ", use_semantic=False)
    with pytest.raises(ValueError, match="exceeds 220"):
        update_memory(eidos_dir, res_auto["id"], summary="x" * 221, use_semantic=False)
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        update_memory(eidos_dir, str(dom_path), summary="Nope", use_semantic=False)


def test_memory_cli_subcommands_and_nonblocking_audit(tmp_path: Path) -> None:
    """Verify INV-MEMORY-CLI-AND-SKILL-PARITY: all 8 'eidos memory' CLI subcommands (Rich & --json), strictly non-blocking audit exit code 0, error handling, and root help/info parity."""
    _repo, eidos_dir, _head = _setup_memory_repo(tmp_path, name="cli_mem_repo")
    cli = CliRunner()

    # Root CLI mounts 'memory' under Knowledge Graph & AI Context and 'info' reports 17 schemas
    help_res = cli.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    assert "memory" in help_res.stdout
    info_res = cli.invoke(app, ["info"])
    assert info_res.exit_code == 0
    assert "17 loaded" in info_res.stdout

    # Empty list & search
    assert cli.invoke(app, ["memory", "list", "--path", str(eidos_dir)]).exit_code == 0
    assert cli.invoke(app, ["memory", "search", "nothing", "--no-semantic", "--path", str(eidos_dir)]).exit_code == 0

    # 1. add (JSON + Rich + error on category user)
    bad_user = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Personal tone",
            "--category",
            "user",
            "--summary",
            "Be brief",
            "--no-semantic",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert bad_user.exit_code == 1
    assert "error" in orjson.loads(bad_user.stdout)

    bad_user_rich = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Personal tone",
            "--category",
            "user",
            "--summary",
            "Be brief",
            "--no-semantic",
            "--path",
            str(eidos_dir),
        ],
    )
    assert bad_user_rich.exit_code == 1
    assert "Error:" in bad_user_rich.stdout

    add_json = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Use real SQLite WAL tmp_path in storage tests",
            "--category",
            "feedback",
            "--summary",
            "Always use real temporary SQLite tmp_path DBs; mocked cursors hide FTS5 trigger bugs.",
            "--guidance",
            "Pass tmp_path to ArchitecturalIndex.",
            "--why",
            "Mocked cursors hid an FTS5 bug.",
            "--entity",
            "CMP-CORE-DB",
            "--file",
            "src/core/db.py",
            "--expires",
            "2027-01-01",
            "--no-semantic",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert add_json.exit_code == 0, add_json.stdout
    m1 = orjson.loads(add_json.stdout)
    m1_id = m1["id"]

    # Second add in Rich mode triggers duplicate & spec overlap warnings cleanly (still exit 0)
    add_rich = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Never call remote OpenAI Anthropic Gemini LLM APIs or mock SQLite tmp_path DBs",
            "--category",
            "project",
            "--summary",
            "Always use real temporary SQLite tmp_path DBs and never invoke remote OpenAI Anthropic or Gemini LLM APIs.",
            "--file",
            "src/core/deleted_target.py",
            "--expires",
            "2020-01-01",
            "--no-semantic",
            "--path",
            str(eidos_dir),
        ],
    )
    assert add_rich.exit_code == 0, add_rich.stdout
    assert "Saved team memory" in add_rich.stdout

    # 2. list (Rich + JSON + invalid filter exit 1)
    assert cli.invoke(app, ["memory", "list", "--path", str(eidos_dir)]).exit_code == 0
    lst_json = cli.invoke(app, ["memory", "list", "--path", str(eidos_dir), "--json"])
    assert lst_json.exit_code == 0
    assert orjson.loads(lst_json.stdout)["count"] == 2
    assert cli.invoke(app, ["memory", "list", "--category", "invalid", "--path", str(eidos_dir)]).exit_code == 1

    # 3. search (Rich + JSON)
    srch_rich = cli.invoke(app, ["memory", "search", "SQLite FTS5", "--no-semantic", "--path", str(eidos_dir)])
    assert srch_rich.exit_code == 0
    srch_json = cli.invoke(
        app, ["memory", "search", "SQLite FTS5", "--no-semantic", "--path", str(eidos_dir), "--json"]
    )
    assert srch_json.exit_code == 0
    assert orjson.loads(srch_json.stdout)["count"] >= 1

    # 4. show (Rich + JSON + missing ID exit 1)
    show_rich = cli.invoke(app, ["memory", "show", m1_id, "--path", str(eidos_dir)])
    assert show_rich.exit_code == 0
    assert "Guidance" in show_rich.stdout and "Why" in show_rich.stdout
    show_json = cli.invoke(app, ["memory", "show", m1_id, "--path", str(eidos_dir), "--json"])
    assert show_json.exit_code == 0
    assert orjson.loads(show_json.stdout)["id"] == m1_id
    assert cli.invoke(app, ["memory", "show", "MEM-MISSING", "--path", str(eidos_dir)]).exit_code == 1

    # 5. verify (Rich + JSON + invalid ID exit 1)
    ver_rich = cli.invoke(app, ["memory", "verify", m1_id, "--clear-expires", "--path", str(eidos_dir)])
    assert ver_rich.exit_code == 0
    ver_json = cli.invoke(app, ["memory", "verify", m1_id, "--path", str(eidos_dir), "--json"])
    assert ver_json.exit_code == 0
    assert orjson.loads(ver_json.stdout)["freshness"] == "fresh"
    assert cli.invoke(app, ["memory", "verify", "MEM-MISSING", "--path", str(eidos_dir)]).exit_code == 1

    # 6. audit (Rich + JSON: ALWAYS exit code 0 even with expired/duplicate/overlap findings!)
    aud_rich = cli.invoke(app, ["memory", "audit", "--no-semantic", "--path", str(eidos_dir)])
    assert aud_rich.exit_code == 0
    assert "Team Memory Audit" in aud_rich.stdout
    aud_json = cli.invoke(app, ["memory", "audit", "--no-semantic", "--path", str(eidos_dir), "--json"])
    assert aud_json.exit_code == 0
    aud_data = orjson.loads(aud_json.stdout)
    assert aud_data["total"] == 2
    assert aud_data["expired"] >= 1

    # 7. promote (Rich + JSON + error on nonexistent spec-id)
    bad_prom = cli.invoke(
        app,
        [
            "memory",
            "promote",
            m1_id,
            "--to",
            "decision",
            "--spec-id",
            "DEC-MISSING-999",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert bad_prom.exit_code == 1

    prom_rich = cli.invoke(
        app,
        [
            "memory",
            "promote",
            m1_id,
            "--to",
            "decision",
            "--spec-id",
            "DEC-CORE-SQLITE-REAL",
            "--no-archive",
            "--path",
            str(eidos_dir),
        ],
    )
    assert prom_rich.exit_code == 0, prom_rich.stdout
    assert "Promoted memory" in prom_rich.stdout

    # Show promoted memory in Rich mode covers Promoted To line
    show_prom = cli.invoke(app, ["memory", "show", m1_id, "--path", str(eidos_dir)])
    assert show_prom.exit_code == 0 and "DEC-CORE-SQLITE-REAL" in show_prom.stdout

    prom_json = cli.invoke(
        app,
        [
            "memory",
            "promote",
            m1_id,
            "--to",
            "decision",
            "--spec-id",
            "DEC-CORE-SQLITE-REAL",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert prom_json.exit_code == 0
    assert orjson.loads(prom_json.stdout)["promoted_to"] == "DEC-CORE-SQLITE-REAL"

    # 8. archive (Rich + JSON + missing ID exit 1)
    other_id = next(m["id"] for m in orjson.loads(lst_json.stdout)["memories"] if m["id"] != m1_id)
    arch_rich = cli.invoke(
        app,
        ["memory", "archive", other_id, "--reason", "Expired window", "--path", str(eidos_dir)],
    )
    assert arch_rich.exit_code == 0
    arch_json = cli.invoke(app, ["memory", "archive", other_id, "--path", str(eidos_dir), "--json"])
    assert arch_json.exit_code == 0
    assert orjson.loads(arch_json.stdout)["status"] == "archived"
    assert cli.invoke(app, ["memory", "archive", "MEM-MISSING", "--path", str(eidos_dir)]).exit_code == 1

    # 9. DLT-2026-182: optional --summary, --from-diff, --auto-entities/--no-auto-entities, and 9th subcommand 'update'
    mem_help = cli.invoke(app, ["memory", "--help"])
    assert mem_help.exit_code == 0
    for sub in ("add", "update", "list", "search", "show", "verify", "archive", "audit", "promote"):
        assert sub in mem_help.stdout

    # Modify a tracked file, create an untracked file + doc file, and add non-spec files under eidos/memory/ (all excluded from --from-diff)
    (_repo / "src" / "core" / "db.py").write_text("def open_db():\n    return 2\n", encoding="utf-8")
    (_repo / "src" / "core" / "new_untracked.py").write_text("VALUE = 1\n", encoding="utf-8")
    (_repo / "docs").mkdir(parents=True, exist_ok=True)
    (_repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (eidos_dir / "memory" / "notes.txt").write_text("scratch\n", encoding="utf-8")
    (eidos_dir / "memory" / "README.md").write_text("# Memory readme\n", encoding="utf-8")
    add_diff_json = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Reset SQLite connection pool in storage tests",
            "--guidance",
            "Always close ArchitecturalIndex instances after mutating src/core/db.py.",
            "--from-diff",
            "--no-semantic",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert add_diff_json.exit_code == 0, add_diff_json.stdout
    diff_mem = orjson.loads(add_diff_json.stdout)
    assert diff_mem["summary"].startswith("Always close ArchitecturalIndex")
    assert "src/core/db.py" in diff_mem["targets"]["paths"]
    assert "src/core/new_untracked.py" in diff_mem["targets"]["paths"]
    assert "docs/guide.md" in diff_mem["targets"]["paths"]
    assert all(not p.startswith("eidos/memory/") for p in diff_mem["targets"]["paths"])
    assert "CMP-CORE-DB" in diff_mem["targets"]["entities"]
    assert "CMP-CORE-DB" in diff_mem["inferred_entities"]
    (eidos_dir / "memory" / "notes.txt").unlink()
    (eidos_dir / "memory" / "README.md").unlink()

    # --from-diff outside a Git repository fails closed with exit code 1
    nongit_dir = tmp_path / "nongit_ws"
    init_repository(nongit_dir, title="NonGit WS")
    nongit_res = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "No git",
            "--from-diff",
            "--no-semantic",
            "--path",
            str(nongit_dir / "eidos"),
            "--json",
        ],
    )
    assert nongit_res.exit_code == 1
    assert "Git repository" in orjson.loads(nongit_res.stdout)["error"]

    # Rich add with auto-entities displays inferred entities
    add_auto_rich = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Check db module locking",
            "--file",
            "src/core/db.py",
            "--no-semantic",
            "--path",
            str(eidos_dir),
        ],
    )
    assert add_auto_rich.exit_code == 0, add_auto_rich.stdout
    assert "Auto-anchored entities:" in add_auto_rich.stdout and "CMP-CORE-DB" in add_auto_rich.stdout

    # 9th subcommand: update (Rich + JSON + error on archived/user/missing)
    upd_rich = cli.invoke(
        app,
        [
            "memory",
            "update",
            diff_mem["id"],
            "--guidance",
            "Call idx.close() in a finally block after syncing.",
            "--why",
            "Open WAL handles prevent temp cleanup on Windows.",
            "--file",
            "src/core/db.py",
            "--no-semantic",
            "--path",
            str(eidos_dir),
        ],
    )
    assert upd_rich.exit_code == 0, upd_rich.stdout
    assert "Updated team memory" in upd_rich.stdout
    assert "Auto-anchored entities:" in upd_rich.stdout

    upd_json = cli.invoke(
        app,
        [
            "memory",
            "update",
            diff_mem["id"],
            "--replace-targets",
            "--file",
            "src/core/db.py",
            "--no-auto-entities",
            "--no-semantic",
            "--path",
            str(eidos_dir),
            "--json",
        ],
    )
    assert upd_json.exit_code == 0, upd_json.stdout
    upd_payload = orjson.loads(upd_json.stdout)
    assert upd_payload["targets"] == {"paths": ["src/core/db.py"]}
    assert upd_payload["inferred_entities"] == []

    # Update rejects archived/promoted, category user, and missing ID with exit code 1
    assert (
        cli.invoke(app, ["memory", "update", other_id, "--summary", "No", "--path", str(eidos_dir), "--json"]).exit_code
        == 1
    )
    assert (
        cli.invoke(app, ["memory", "update", diff_mem["id"], "--category", "user", "--path", str(eidos_dir)]).exit_code
        == 1
    )
    assert (
        cli.invoke(app, ["memory", "update", "MEM-MISSING", "--summary", "No", "--path", str(eidos_dir)]).exit_code == 1
    )

    # Skill & AGENTS.md trigger parity checks
    repo_root = Path(__file__).parent.parent
    block_text = (repo_root / "assets/onboarding/agents-md.md").read_text(encoding="utf-8")
    eidos_skill_text = (repo_root / "skills/eidos/SKILL.md").read_text(encoding="utf-8")
    mem_skill_text = (repo_root / "skills/eidos-memory/SKILL.md").read_text(encoding="utf-8")
    assert "--from-diff" in block_text and "gotcha" in block_text
    assert "affected_memories" in eidos_skill_text and "eidos memory update" in eidos_skill_text
    assert "eidos memory search" in eidos_skill_text and "Suggested Memory" in eidos_skill_text
    assert "`Memory:`" in eidos_skill_text
    assert "eidos memory update" in mem_skill_text and "--from-diff" in mem_skill_text
    assert "eidos memory search" in mem_skill_text and "Suggested Memory" in mem_skill_text
    assert "`Memory:`" in mem_skill_text and "squash-merges" in mem_skill_text


def test_doctor_team_memories_advisory_nonblocking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-DOCTOR-TEAM-MEMORY-ADVISORY: eidos doctor surfaces strictly non-blocking checks.team_memories in Rich and --json outputs without failing healthy or exit code 0."""
    import eidos.cli.doctor_commands as doc_cmd_mod

    monkeypatch.setattr(
        doc_cmd_mod,
        "check_cli_update_status",
        lambda **_kw: {
            "status": "up_to_date",
            "installed_version": "0.29.2",
            "latest_version": "0.29.2",
            "update_available": False,
            "upgrade_command": None,
            "status_text": "Installed: v0.29.2 (up to date)",
        },
    )

    repo = tmp_path / "doc_mem_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@eidos.dev")
    _git(repo, "config", "user.name", "Test")
    init_repository(repo, title="Doctor Memory Repo")
    eidos_dir = repo / "eidos"
    (repo / "src" / "core").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "core" / "db.py").write_text("def open_db():\n    return True\n", encoding="utf-8")
    (eidos_dir / "architecture" / "containers" / "cnt-core.md").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src/core\n---\n# Core\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    cli = CliRunner()

    # 1. Empty memory directory -> status=empty, ok=True, healthy=True, exit 0
    res_empty_json = cli.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_empty_json.exit_code == 0, res_empty_json.stdout
    d_empty = orjson.loads(res_empty_json.stdout)
    assert d_empty["healthy"] is True
    tm_empty = d_empty["checks"]["team_memories"]
    assert tm_empty["ok"] is True
    assert tm_empty["status"] == "empty"
    assert tm_empty["total_active"] == 0

    res_empty_rich = cli.invoke(app, ["doctor", "--path", str(eidos_dir)])
    assert res_empty_rich.exit_code == 0, res_empty_rich.stdout
    assert "Team Memories" in res_empty_rich.stdout and "EMPTY" in res_empty_rich.stdout

    # 2. One fresh active memory -> status=clean, total_active=1, fresh=1, healthy=True, exit 0
    add_memory(
        eidos_dir,
        title="Use WAL tmp_path in tests",
        guidance="Pass tmp_path to SQLite index tests.",
        paths=["src/core/db.py"],
        use_semantic=False,
    )
    res_clean_json = cli.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_clean_json.exit_code == 0, res_clean_json.stdout
    d_clean = orjson.loads(res_clean_json.stdout)
    assert d_clean["healthy"] is True
    tm_clean = d_clean["checks"]["team_memories"]
    assert tm_clean["ok"] is True
    assert tm_clean["status"] == "clean"
    assert tm_clean["total_active"] == 1 and tm_clean["fresh"] == 1
    assert tm_clean["stale"] == 0 and tm_clean["expired"] == 0 and tm_clean["unverifiable"] == 0

    res_clean_rich = cli.invoke(app, ["doctor", "--path", str(eidos_dir)])
    assert res_clean_rich.exit_code == 0, res_clean_rich.stdout
    assert "Team Memories" in res_clean_rich.stdout and "1 active (1 fresh)" in res_clean_rich.stdout

    # 3. Stale, expired, and unverifiable memories -> status=needs_review, STILL ok=True, healthy=True, exit 0!
    add_memory(
        eidos_dir,
        title="Stale deleted target note",
        summary="Points to a missing file.",
        paths=["src/core/does_not_exist.py"],
        use_semantic=False,
    )
    add_memory(
        eidos_dir,
        title="Expired freeze window",
        category="project",
        summary="Hold releases until window ends.",
        expires_at="2020-01-01",
        use_semantic=False,
    )
    unver_file = eidos_dir / "memory" / "mem-unverifiable-sha-9a1b.md"
    unver_file.write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-UNVERIFIABLE-SHA-9A1B\n"
        'title: "Unreachable commit note"\n'
        "category: feedback\n"
        "status: active\n"
        'summary: "Stamped with unreachable commit SHA."\n'
        "targets:\n"
        "  paths: [src/core/db.py]\n"
        'verified_at: "2026-11-25"\n'
        'verified_commit: "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"\n'
        "---\n# Memory: Unreachable commit note\n",
        encoding="utf-8",
    )

    res_rev_json = cli.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_rev_json.exit_code == 0, res_rev_json.stdout
    d_rev = orjson.loads(res_rev_json.stdout)
    assert d_rev["healthy"] is True
    tm_rev = d_rev["checks"]["team_memories"]
    assert tm_rev["ok"] is True
    assert tm_rev["status"] == "needs_review"
    assert tm_rev["total_active"] == 4
    assert tm_rev["fresh"] == 1
    assert tm_rev["stale"] == 1
    assert tm_rev["expired"] == 1
    assert tm_rev["unverifiable"] == 1
    assert "eidos memory audit" in tm_rev["detail"]

    res_rev_rich = cli.invoke(app, ["doctor", "--path", str(eidos_dir)])
    assert res_rev_rich.exit_code == 0, res_rev_rich.stdout
    assert "Team Memories" in res_rev_rich.stdout and "WARN" in res_rev_rich.stdout

    # 4. Read-only / PermissionError during team memory inspection degrades gracefully without crashing doctor
    monkeypatch.setattr(doc_cmd_mod, "list_memories", lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("ro")))
    res_ro_json = cli.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_ro_json.exit_code == 0, res_ro_json.stdout
    d_ro = orjson.loads(res_ro_json.stdout)
    assert d_ro["healthy"] is True
    assert d_ro["checks"]["team_memories"]["ok"] is True
    assert d_ro["checks"]["team_memories"]["status"] == "unavailable"
    res_ro_rich = cli.invoke(app, ["doctor", "--path", str(eidos_dir)])
    assert res_ro_rich.exit_code == 0 and "UNAVAILABLE" in res_ro_rich.stdout


def test_memory_deep_review_hardening_regressions(tmp_path: Path) -> None:
    """Comprehensive regression suite covering deep-review security, graph, freshness, sanitizer, CLI, and portal fixes."""
    import os
    from datetime import date

    import pytest
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.core.index.context.memories import (
        _check_target_paths,
        attach_context_memories,
        resolve_memory_freshness_batch,
    )
    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.core.index.graph.storage import load_memory_freshness_cache, save_memory_freshness_cache
    from eidos.core.lifecycle.audit import AuditEngine
    from eidos.core.lifecycle.delta_verifier import detect_delta_conflicts
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.memory import (
        add_memory,
        archive_memory,
        audit_memories,
        find_memory_by_id_or_path,
        list_memories,
        promote_memory,
        sanitize_memory_markdown_body,
        search_memories,
        show_memory,
        verify_memory,
    )
    from eidos.core.lifecycle.scaffolder import create_spec, delete_spec, list_specs
    from eidos.core.spec.models import infer_entity_type_from_path
    from eidos.core.spec.parser import parse_spec_file
    from eidos.core.spec.validator import SpecValidator
    from eidos.portal.generator import get_portal_data
    from eidos.vcs.diff import classify_changed_files

    repo = tmp_path / "hardening-repo"
    init_repository(repo, title="Hardening Repo")
    eidos_dir = repo / "eidos"

    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "core.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "scripts").mkdir(parents=True, exist_ok=True)
    (repo / "scripts" / "deploy_a.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "test_core.py").write_text("def test_run() -> None:\n    assert True\n", encoding="utf-8")

    (eidos_dir / "architecture" / "containers" / "cnt-core.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-CORE\n"
        "title: Core Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python 3.12\n"
        "source_path: src\n"
        "---\n"
        "# Core Service\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "cmp-core.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-CORE\n"
        "title: Core Runner\n"
        "container: CNT-CORE\n"
        "status: active\n"
        "source_path: src/core.py\n"
        "---\n"
        "# Core Runner\n\n## Public Surface\n* `run()`\n",
        encoding="utf-8",
    )
    inv_pfx = "INV"
    (eidos_dir / "policies" / "pol-base.md").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-BASE\n"
        "title: Base Policy\n"
        "category: governance\n"
        "severity: blocking\n"
        "status: active\n"
        "invariants:\n"
        f"  - id: {inv_pfx}-BASE-RULE\n"
        "    rule: Keep runtime deterministic.\n"
        "    test_binding: tests/test_core.py::test_run\n"
        "---\n"
        "# Base Policy\n",
        encoding="utf-8",
    )

    init_git_repo(repo, commit_msg="init")

    # 1. Path traversal & symlink escape blocked BEFORE reading/mutating external files
    external_mem = tmp_path / "external-secret-mem.md"
    external_mem.write_text(
        "---\ntype: agent/memory\nid: MEM-EXT-1111\ntitle: External\ncategory: feedback\n"
        "status: active\nsummary: External file.\nverified_at: '2026-11-24'\n---\n# External\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="not 'agent/memory'"):
        find_memory_by_id_or_path(eidos_dir, str(external_mem))
    (eidos_dir / "memory").mkdir(parents=True, exist_ok=True)
    sym_mem = eidos_dir / "memory" / "mem-sym-1111.md"
    os.symlink(external_mem, sym_mem)
    with pytest.raises(ValueError, match="symlink"):
        find_memory_by_id_or_path(eidos_dir, str(sym_mem))
    assert list_memories(eidos_dir) == []
    sym_mem.unlink()

    # 2. Phase 1 fixes: Windows backslash diff, eidos/memory/deltas/ isolation, infer_entity_type_from_path,
    #    calendar date validation, placement validation, list_specs/delete_spec guards
    win_cls = classify_changed_files(
        [r"eidos\memory\mem-win.md", "eidos/memory/deltas/mem-nested.md"],
        repo_root=repo,
        eidos_dir=eidos_dir,
        package_paths=[],
    )
    assert len(win_cls.memory_files) == 2
    assert win_cls.delta_files == []
    assert win_cls.other_files == []

    assert infer_entity_type_from_path("eidos/memory/deltas/mem-x.md")[0] == "MEM-"  # type: ignore[index]
    assert infer_entity_type_from_path("eidos/memory") is None
    assert infer_entity_type_from_path("eidos/domains/eidos/memory/domain.md")[0] == "DOM-"  # type: ignore[index]

    bad_date_file = eidos_dir / "memory" / "mem-baddate.md"
    bad_date_file.write_text(
        "---\ntype: agent/memory\nid: MEM-BADDATE-1111\ntitle: Bad date\ncategory: project\n"
        "status: active\nsummary: Invalid date.\nverified_at: '2026-02-31'\npromoted_to: DEC-FOO\n---\n# Bad\n",
        encoding="utf-8",
    )
    bad_errs = SpecValidator().validate_document(parse_spec_file(bad_date_file), root_dir=eidos_dir)
    assert any("2026-02-31" in e or "date" in e for e in bad_errs)
    assert any("promoted_to" in e for e in bad_errs)
    bad_date_file.unlink()

    stray_mem = eidos_dir / "architecture" / "mem-stray.md"
    stray_mem.write_text(
        "---\ntype: agent/memory\nid: MEM-STRAY-1111\ntitle: Stray\ncategory: feedback\n"
        "status: active\nsummary: Misplaced.\nverified_at: '2026-11-24'\n---\n# Stray\n",
        encoding="utf-8",
    )
    stray_errs = SpecValidator().validate_document(parse_spec_file(stray_mem), root_dir=eidos_dir)
    assert any("eidos/memory/" in e for e in stray_errs)
    stray_mem.unlink()

    with pytest.raises(ValueError, match="eidos memory add"):
        create_spec(eidos_dir, "agent-memory", "MEM-NO", "No")
    with pytest.raises(ValueError, match="eidos memory list"):
        list_specs(eidos_dir, type_filter="memory")

    # 3. Sanitizer hardening (info strings, ---- inside fences, standalone dividers, ordered lists, raw HTML, c#/f# langs)
    sanitized = sanitize_memory_markdown_body(
        '```python title="demo.py"\n----\nprint(1)\n```\n\n'
        "```c#\nvar x = 1;\n```\n\n```f#\nlet y = 2\n```\n\n"
        "----\necho hi\n----\n\n"
        "-----\n\n"
        "1. first\n3) third\n\n<1> callout item\n\nHeading\n=======\n"
    )
    assert "```python\n----\nprint(1)\n```" in sanitized
    assert "```csharp\nvar x = 1;\n```" in sanitized
    assert "```fsharp\nlet y = 2\n```" in sanitized
    assert "echo hi" in sanitized
    assert "1. first" in sanitized and "1. third" in sanitized
    assert "\\<1> callout item" in sanitized
    assert "=======" not in sanitized

    # 4. Pure raw-BM25 overlap (no -1000/-50 false positives when referencing same entity ID)
    m1 = add_memory(
        eidos_dir,
        title="Always run pnpm build before tagging",
        category="feedback",
        summary="Build frontend assets via pnpm before release tagging.",
        guidance="Use [source,bash] and never touch [/tmp] directly.",
        entities=["CMP-CORE"],
        paths=["scripts/deploy_*.sh"],
    )
    m2 = add_memory(
        eidos_dir,
        title="Configure debug logging for CMP-CORE\nwith newline",
        category="feedback",
        summary="Enable structured JSON logging on staging.",
        entities=["CMP-CORE"],
    )
    assert "\n" not in m2["title"]
    assert m2["warnings"]["duplicate_memories"] == []
    assert m2["warnings"]["spec_overlaps"] == []

    # 5. CLI Rich MarkupError safety on [/tmp] and [source,bash] + non-existent search path
    cli = CliRunner()
    res_show = cli.invoke(app, ["memory", "show", m1["id"], "--path", str(eidos_dir)])
    assert res_show.exit_code == 0
    assert "[/tmp]" in res_show.stdout
    nonexist = tmp_path / "does-not-exist-eidos"
    assert search_memories(nonexist, "anything") == []
    assert not nonexist.exists()

    # 6. Lifecycle edge cases: draft freshness, list --status archived/promoted, archive collision, verify archived blocked
    m_draft = add_memory(
        eidos_dir,
        title="Draft note",
        category="project",
        summary="Still validating this rollout window.",
        status="draft",
    )
    assert show_memory(eidos_dir, m_draft["id"])["freshness"] == "draft"
    assert not any(sp["id"] == m_draft["id"] for sp in list_specs(eidos_dir))
    ok_del, msg_del, _ = delete_spec(eidos_dir, m_draft["id"])
    assert ok_del is False and "eidos memory archive" in msg_del

    m_prom = add_memory(
        eidos_dir,
        title="Deterministic policy reminder",
        category="feedback",
        summary="Matches base policy.",
    )
    prom_res = promote_memory(eidos_dir, m_prom["id"], to_kind="policy", spec_id="POL-BASE", archive=True)
    assert len(list_memories(eidos_dir, status="promoted")) == 1
    with pytest.raises(ValueError, match="already promoted"):
        archive_memory(eidos_dir, m_prom["id"])
    with pytest.raises(ValueError, match="archived or promoted"):
        verify_memory(eidos_dir, m_prom["id"])
    with pytest.raises(ValueError, match="Cannot combine"):
        verify_memory(eidos_dir, m1["id"], expires_at="2027-01-01", clear_expires=True)
    with pytest.raises(ValueError, match="Invalid --expires"):
        verify_memory(eidos_dir, m1["id"], expires_at="   ")
    assert verify_memory(eidos_dir, m_draft["id"])["freshness"] == "draft"
    with pytest.raises(ValueError, match="archived"):
        find_memory_by_id_or_path(eidos_dir, prom_res["path"], include_archived=False)

    # Archive collision creates unique filename instead of overwriting existing archive file
    arch_dir = eidos_dir / "memory" / "archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    m2_path = Path(m2["path"])
    collision_file = arch_dir / m2_path.name
    collision_content = (
        "---\ntype: agent/memory\nid: MEM-OLD-ARCHIVED-0001\ntitle: Old Archived\ncategory: feedback\n"
        "status: archived\nsummary: Existing archived file.\nverified_at: '2026-01-01'\n---\n# Old\n"
    )
    collision_file.write_text(collision_content, encoding="utf-8")
    arch_res = archive_memory(eidos_dir, m2["id"], reason="Retired note")
    assert Path(arch_res["path"]) != collision_file
    assert collision_file.read_text(encoding="utf-8") == collision_content
    collision_file.unlink()

    # 7. Graph isolation: DeletionAuditor, blast-radius Hop-2/archived, delta_verifier, index health memory_audit
    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    conn = idx._get_connection()
    incoming = idx.get_incoming_references("CMP-CORE")
    assert not any(str(r.get("source_id", "")).startswith("MEM-") for r in incoming)
    auditor = AuditEngine(repo_root=repo, eidos_dir=eidos_dir)
    assert auditor._check_graph_integrity({"CNT-CORE", "CMP-CORE"}, "DLT-DEL-TEST", index=idx) == []

    walk = {n["id"]: n for n in idx.get_k_hop_neighborhood("CNT-CORE", max_depth=2)}
    assert m1["id"] not in walk  # m1 anchored to CMP-CORE (Hop 2 from CNT-CORE) must not leak
    assert m2["id"] not in walk  # archived m2 must not leak

    # Two deltas touching CMP-CORE & CNT-CORE don't false-conflict on shared memory anchor
    (eidos_dir / "deltas" / "dlt-a.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-991\ntitle: A\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: A\nmutations:\n  - operation: modify\n    target: CMP-CORE\n---\n# A\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-b.md").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-992\ntitle: B\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: B\nmutations:\n  - operation: modify\n    target: POL-BASE\n---\n# B\n",
        encoding="utf-8",
    )
    conflicts = detect_delta_conflicts(eidos_dir)
    assert not any(
        any(str(eid).startswith("MEM-") for eid in ov.get("shared_neighbors", []))
        for ov in conflicts.get("blast_radius_overlaps", [])
    )

    health = idx.get_governance_health()
    assert "memory_audit" in health
    assert health["memory_audit"]["total"] >= 4
    assert health["memory_audit"]["promoted"] == 1
    assert health["memory_audit"]["archived"] == 1

    # 8. Freshness cache: glob deletion invalidation, commit_drift_threshold digest, '**' pathspec, :memory: no-file
    m1_fm = parse_spec_file(Path(m1["path"])).frontmatter
    conn = idx._get_connection()
    cat_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
    r_before = resolve_memory_freshness_batch(
        repo, [(m1["id"], m1_fm)], cat_ids, conn=conn, db_path=idx.db_path, today=date(2026, 11, 25)
    )
    assert r_before[m1["id"]][0] == "fresh"
    (repo / "scripts" / "deploy_a.sh").unlink()
    r_after = resolve_memory_freshness_batch(
        repo, [(m1["id"], m1_fm)], cat_ids, conn=conn, db_path=idx.db_path, today=date(2026, 11, 25)
    )
    assert r_after[m1["id"]][0] == "stale"

    missing_star, specs_star = _check_target_paths(repo, ["**"])
    assert missing_star == [] and "" not in specs_star

    orig_cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        save_memory_freshness_cache(Path(":memory:"), [("MEM-X", "abc", "def", "fresh", "ok", "2026-11-25")])
        assert load_memory_freshness_cache(Path(":memory:")) == {}
        assert not (tmp_path / ":memory:").exists()
    finally:
        os.chdir(orig_cwd)

    # Honest empty slices: unmatched glob requested_files does not trigger wildcard memory
    assert (
        attach_context_memories(
            conn,
            repo,
            clean_files=[],
            requested_files=["nonexistent/*.py", "/tmp/outside.py"],
            has_explicit_query=True,
            has_architectural_matches=False,
        )
        == []
    )

    # 9. Malformed targets frontmatter never crashes list_memories, audit_memories, or get_portal_data
    malformed = eidos_dir / "memory" / "mem-malformed-targets.md"
    malformed.write_text(
        "---\ntype: agent/memory\nid: MEM-MALFORMED-9999\ntitle: Malformed targets\ncategory: feedback\n"
        "status: active\nsummary: Non-list targets.\ntargets:\n  entities: 123\n  paths: true\n"
        "verified_at: '2026-11-24'\n---\n# Malformed\n",
        encoding="utf-8",
    )
    audit_res = audit_memories(eidos_dir, check_overlaps=True, use_semantic=False)
    assert audit_res["total"] >= 5
    pdata = get_portal_data(eidos_dir)
    assert any(m["id"] == "MEM-MALFORMED-9999" for m in pdata["memories"])
    assert pdata["validation"]["is_clean"] is False  # schema error reported cleanly without HTTP 500
    malformed.unlink()


def test_untargeted_memory_advisory_in_audit_doctor_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Active untargeted memories emit non-blocking advisories in memory add/audit/doctor/portal without failing validate."""
    import eidos.cli.doctor_commands as doc_cmd_mod
    from eidos.portal.generator import get_portal_data

    monkeypatch.setattr(
        doc_cmd_mod,
        "check_cli_update_status",
        lambda **_kw: {
            "status": "up_to_date",
            "installed_version": "0.48.0",
            "latest_version": "0.48.0",
            "update_available": False,
            "upgrade_command": None,
            "status_text": "Installed: v0.48.0 (up to date)",
        },
    )

    repo = tmp_path / "untargeted_mem_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@eidos.dev")
    _git(repo, "config", "user.name", "Test")
    init_repository(repo, title="Untargeted Memory Repo")
    eidos_dir = repo / "eidos"
    (repo / "src" / "harbor").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "harbor" / "registry.py").write_text("REGISTRY = 'harbor'\n", encoding="utf-8")
    (eidos_dir / "architecture" / "containers" / "cnt-harbor.md").write_text(
        "---\ntype: tech/container\nid: CNT-HARBOR\ntitle: Harbor\nstatus: active\n"
        "container_type: service\nruntime: Python 3.12\nsource_path: src/harbor\n---\n# Harbor\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")

    cli = CliRunner()

    # 0. Empty memories: doctor and portal fallback both report untargeted == 0
    res_doc_empty = cli.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_doc_empty.exit_code == 0, res_doc_empty.stdout
    assert orjson.loads(res_doc_empty.stdout)["checks"]["team_memories"]["untargeted"] == 0
    pdata_empty = get_portal_data(eidos_dir)
    assert pdata_empty["memory_audit"]["untargeted"] == 0
    assert pdata_empty["memory_audit"]["untargeted_memories"] == []

    # 1. `eidos memory add` without targets prints non-blocking Rich advisory hint (with --from-diff)
    res_add = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--path",
            str(eidos_dir),
            "--title",
            "Harbor robot cannot create project robot",
            "--guidance",
            "Use system admin credentials instead of project robot accounts.",
            "--no-semantic",
        ],
    )
    assert res_add.exit_code == 0, res_add.stdout
    assert "No targets anchored" in res_add.stdout
    assert "--from-diff" in res_add.stdout

    # Anchored `eidos memory add` omits the untargeted hint; entity-only memory also counts as targeted
    res_add_anchored = cli.invoke(
        app,
        [
            "memory",
            "add",
            "--path",
            str(eidos_dir),
            "--title",
            "Anchored Harbor note",
            "--guidance",
            "Keep registry.py TLS enabled.",
            "--file",
            "src/harbor/registry.py",
            "--no-semantic",
        ],
    )
    assert res_add_anchored.exit_code == 0, res_add_anchored.stdout
    assert "No targets anchored" not in res_add_anchored.stdout

    add_memory(
        eidos_dir,
        title="Entity-only Harbor note",
        guidance="Applies to CNT-HARBOR.",
        entities=["CNT-HARBOR"],
        use_semantic=False,
    )
    # Untargeted draft and archived memories must not be flagged as active untargeted
    add_memory(
        eidos_dir,
        title="Draft untargeted note",
        guidance="Work in progress note.",
        status="draft",
        use_semantic=False,
    )
    archived_mem = add_memory(
        eidos_dir,
        title="Archived untargeted note",
        guidance="Retired note.",
        use_semantic=False,
    )
    archive_memory(eidos_dir, archived_mem["id"], reason="Superseded")

    # 2. `eidos memory audit` JSON and Rich report the 1 untargeted active memory
    res_audit_json = cli.invoke(app, ["memory", "audit", "--path", str(eidos_dir), "--no-semantic", "--json"])
    assert res_audit_json.exit_code == 0, res_audit_json.stdout
    audit_payload = orjson.loads(res_audit_json.stdout)
    assert audit_payload["active"] == 3
    assert audit_payload["fresh"] == 3
    assert audit_payload["untargeted"] == 1
    assert len(audit_payload["untargeted_memories"]) == 1
    untargeted_id = audit_payload["untargeted_memories"][0]["id"]
    assert "HARBOR-ROBOT" in untargeted_id
    assert "targets.entities" in audit_payload["untargeted_memories"][0]["reason"]

    res_audit_rich = cli.invoke(app, ["memory", "audit", "--path", str(eidos_dir), "--no-semantic"])
    assert res_audit_rich.exit_code == 0, res_audit_rich.stdout
    assert "Untargeted (Global)" in res_audit_rich.stdout
    assert "UNTARGETED" in res_audit_rich.stdout and untargeted_id in res_audit_rich.stdout

    # `eidos memory update` on an untargeted memory prints --file or --entity (never nonexistent --from-diff)
    res_upd_untargeted = cli.invoke(
        app,
        [
            "memory",
            "update",
            untargeted_id,
            "--path",
            str(eidos_dir),
            "--guidance",
            "Use system admin credentials instead of project robot accounts (updated).",
            "--no-semantic",
        ],
    )
    assert res_upd_untargeted.exit_code == 0, res_upd_untargeted.stdout
    upd_out = " ".join(res_upd_untargeted.stdout.split())
    assert "No targets anchored" in upd_out
    assert "--file or --entity" in upd_out
    assert "--from-diff" not in upd_out

    # 3. `eidos doctor` surfaces untargeted count while staying clean & non-blocking
    res_doc = cli.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_doc.exit_code == 0, res_doc.stdout
    doc_payload = orjson.loads(res_doc.stdout)
    assert doc_payload["healthy"] is True
    tm = doc_payload["checks"]["team_memories"]
    assert tm["ok"] is True
    assert tm["status"] == "clean"
    assert tm["untargeted"] == 1
    assert "1 untargeted/global" in tm["detail"]

    res_doc_rich = cli.invoke(app, ["doctor", "--path", str(eidos_dir)])
    assert res_doc_rich.exit_code == 0, res_doc_rich.stdout
    doc_rich_flat = " ".join(res_doc_rich.stdout.replace("│", " ").split())
    assert "untargeted/global" in doc_rich_flat

    # 4. `eidos validate --fail-on-warnings` stays clean (INV-AGENT-MEMORY-SCHEMA-ISOLATION)
    res_val = cli.invoke(app, ["validate", str(eidos_dir), "--fail-on-warnings", "--json"])
    assert res_val.exit_code == 0, res_val.stdout

    # 5. Portal payload exposes normalized untargeted_memories
    pdata = get_portal_data(eidos_dir)
    assert pdata["memory_audit"]["untargeted"] == 1
    assert len(pdata["memory_audit"]["untargeted_memories"]) == 1
    assert pdata["memory_audit"]["untargeted_memories"][0]["id"] == untargeted_id

    # 6. `doctor` needs_review + untargeted uses semicolon separation so freshness counts stay disjoint
    stale_mem = add_memory(
        eidos_dir,
        title="Missing target file note",
        guidance="Stale path.",
        paths=["src/harbor/missing.py"],
        use_semantic=False,
    )
    res_doc_rev = cli.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_doc_rev.exit_code == 0, res_doc_rev.stdout
    tm_rev = orjson.loads(res_doc_rev.stdout)["checks"]["team_memories"]
    assert tm_rev["status"] == "needs_review"
    assert tm_rev["untargeted"] == 1
    assert "; 1 untargeted/global)" in tm_rev["detail"]
    archive_memory(eidos_dir, stale_mem["id"], reason="cleanup")

    # 7. Whitespace-only / malformed targets count as untargeted
    from eidos.core.lifecycle.memory import _has_memory_targets

    assert _has_memory_targets({"targets": {"entities": ["  "], "paths": [""]}}) is False
    assert _has_memory_targets({"targets": {"entities": 123, "paths": True}}) is False
    assert _has_memory_targets({"targets": {"entities": ["CNT-HARBOR"]}}) is True

    # 8. Once anchored via `eidos memory update`, untargeted drops to 0 and CLI omits hint
    res_upd_anchored = cli.invoke(
        app,
        [
            "memory",
            "update",
            untargeted_id,
            "--path",
            str(eidos_dir),
            "--file",
            "src/harbor/registry.py",
            "--no-semantic",
        ],
    )
    assert res_upd_anchored.exit_code == 0, res_upd_anchored.stdout
    assert "No targets anchored" not in res_upd_anchored.stdout
    audit_after = audit_memories(eidos_dir, check_overlaps=False, use_semantic=False)
    assert audit_after["untargeted"] == 0
    assert audit_after["untargeted_memories"] == []


def test_memory_freshness_resolves_squash_merge_and_guards_shallow_boundary(tmp_path: Path) -> None:
    """Verify INV-MEMORY-SQUASH-MERGE-FRESHNESS: unreachable verified_commit resolves to the earliest reachable commit introducing it under eidos/memory/ across squash-merges and rebases while keeping shallow boundaries, root commits, uncommitted files, and symlink escapes unverifiable."""
    from eidos.core.index.context.memories import (
        _read_shallow_roots,
        _resolve_squash_merge_baseline,
        evaluate_memory_freshness,
        resolve_memory_freshness_batch,
    )

    repo, eidos_dir, _c0 = _setup_memory_repo(tmp_path, "squash_mem_repo")
    db_py = repo / "src" / "core" / "db.py"
    catalog_ids = {"CNT-CORE", "CMP-CORE-DB"}

    # 1. Real Git squash-merge: branch commits code + memory (stamping branch SHA), then squash-merges onto main
    assert _git(repo, "checkout", "-b", "feat/pool-trap").returncode == 0
    db_py.write_text("# v2 pool fix\n", encoding="utf-8")
    assert _git(repo, "add", "src/core/db.py").returncode == 0
    assert _git(repo, "commit", "-qm", "feat: update pool").returncode == 0
    branch_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    squash_mem = add_memory(
        eidos_dir,
        title="Keep pool timeout bounded",
        category="feedback",
        guidance="Always pass bounded timeout to DB pool acquire.",
        paths=["src/core/db.py"],
        use_semantic=False,
    )
    assert squash_mem["verified_commit"] == branch_sha
    assert _git(repo, "add", "eidos/memory").returncode == 0
    assert _git(repo, "commit", "-qm", "docs: add pool memory").returncode == 0

    assert _git(repo, "checkout", "main").returncode == 0
    assert _git(repo, "merge", "--squash", "feat/pool-trap").returncode == 0
    assert _git(repo, "commit", "-qm", "feat: pool timeout (#10)").returncode == 0
    squash_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "branch", "-D", "feat/pool-trap").returncode == 0
    assert _git(repo, "merge-base", "--is-ancestor", branch_sha, "HEAD").returncode != 0

    squash_doc = parse_spec_file(Path(squash_mem["path"]))
    assert squash_doc.frontmatter is not None

    # Directly resolves squash-merge baseline -> fresh (0 commits since squash_sha), including relative eidos_dir & uppercase SHA
    st_fresh, reason_fresh = evaluate_memory_freshness(
        repo,
        squash_doc.frontmatter,
        catalog_ids,
        commit_drift_threshold=2,
        eidos_dir=Path("eidos"),
    )
    assert st_fresh == "fresh", reason_fresh
    assert squash_sha[:7] in reason_fresh and f"(resolved from {branch_sha[:7]})" in reason_fresh

    fm_upper = dict(squash_doc.frontmatter, verified_commit=branch_sha.upper())
    st_upper, _ = evaluate_memory_freshness(repo, fm_upper, catalog_ids, commit_drift_threshold=2, eidos_dir=eidos_dir)
    assert st_upper == "fresh"

    # Batch resolution + list_memories also report fresh (not unverifiable)
    batch_res = resolve_memory_freshness_batch(
        repo, [(squash_mem["id"], squash_doc.frontmatter)], catalog_ids, commit_drift_threshold=2, eidos_dir=eidos_dir
    )
    assert batch_res[squash_mem["id"]][0] == "fresh"
    listed = {m["id"]: m for m in list_memories(eidos_dir)}
    assert listed[squash_mem["id"]]["freshness"] == "fresh"

    # 2. Target path drift after squash-merge transitions cleanly from fresh -> stale
    for idx in range(2):
        db_py.write_text(f"# drift commit {idx}\n", encoding="utf-8")
        assert _git(repo, "add", "src/core/db.py").returncode == 0
        assert _git(repo, "commit", "-qm", f"chore: drift {idx}").returncode == 0

    st_stale, reason_stale = evaluate_memory_freshness(
        repo, squash_doc.frontmatter, catalog_ids, commit_drift_threshold=2, eidos_dir=eidos_dir
    )
    assert st_stale == "stale", reason_stale
    assert "2 commits modified" in reason_stale and f"(resolved from {branch_sha[:7]})" in reason_stale

    # 3. Real Git rebase: pre-rebase verified_commit resolves to the rebased commit introducing the memory
    assert _git(repo, "checkout", "-b", "feat/rebase-note").returncode == 0
    rb_pre_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "src" / "core" / "extra.py").write_text("# extra v1\n", encoding="utf-8")
    assert _git(repo, "add", "src/core/extra.py").returncode == 0
    assert _git(repo, "commit", "-qm", "feat: add extra").returncode == 0
    rb_branch_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert rb_branch_sha != rb_pre_sha
    rb_mem = add_memory(
        eidos_dir,
        title="Keep extra module lazy",
        category="feedback",
        guidance="Import extra lazily.",
        paths=["src/core/extra.py"],
        use_semantic=False,
    )
    assert _git(repo, "add", "eidos/memory").returncode == 0
    assert _git(repo, "commit", "-qm", "docs: add rebase memory").returncode == 0

    assert _git(repo, "checkout", "main").returncode == 0
    (repo / "README.md").write_text("# advance main\n", encoding="utf-8")
    assert _git(repo, "add", "README.md").returncode == 0
    assert _git(repo, "commit", "-qm", "docs: advance main").returncode == 0
    assert _git(repo, "checkout", "feat/rebase-note").returncode == 0
    assert _git(repo, "rebase", "main").returncode == 0
    rebased_mem_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "merge-base", "--is-ancestor", rb_branch_sha, "HEAD").returncode != 0

    rb_doc = parse_spec_file(Path(rb_mem["path"]))
    assert rb_doc.frontmatter is not None
    st_rb, reason_rb = evaluate_memory_freshness(
        repo, rb_doc.frontmatter, catalog_ids, commit_drift_threshold=2, eidos_dir=eidos_dir
    )
    assert st_rb == "fresh", reason_rb
    assert rebased_mem_sha[:7] in reason_rb and f"(resolved from {rb_branch_sha[:7]})" in reason_rb

    # Merge rebased branch back into main so main has both old (squash_sha) and new (rebased_mem_sha) memories
    assert _git(repo, "checkout", "main").returncode == 0
    assert _git(repo, "merge", "--ff-only", "feat/rebase-note").returncode == 0

    # 4. Shallow clone boundary guard:
    #    (a) --depth 1 puts HEAD in .git/shallow -> BOTH memories stay unverifiable
    shallow_d1 = tmp_path / "shallow_d1"
    assert _git(tmp_path, "clone", "--depth", "1", repo.as_uri(), str(shallow_d1)).returncode == 0
    assert _read_shallow_roots(shallow_d1)
    st_d1, _ = evaluate_memory_freshness(
        shallow_d1, rb_doc.frontmatter, catalog_ids, commit_drift_threshold=2, eidos_dir=shallow_d1 / "eidos"
    )
    assert st_d1 == "unverifiable"

    #    (b) --depth 2 includes rebased_mem_sha strictly after shallow root, while cutting off squash_sha ->
    #        rebased memory resolves cleanly (fresh), pre-shallow squash memory stays unverifiable!
    shallow_d2 = tmp_path / "shallow_d2"
    assert _git(tmp_path, "clone", "--depth", "2", repo.as_uri(), str(shallow_d2)).returncode == 0
    st_after_boundary, _ = evaluate_memory_freshness(
        shallow_d2, rb_doc.frontmatter, catalog_ids, commit_drift_threshold=2, eidos_dir=shallow_d2 / "eidos"
    )
    st_before_boundary, _ = evaluate_memory_freshness(
        shallow_d2, squash_doc.frontmatter, catalog_ids, commit_drift_threshold=2, eidos_dir=shallow_d2 / "eidos"
    )
    assert st_after_boundary == "fresh"
    assert st_before_boundary == "unverifiable"

    # 5. --no-show-signature guard: log.showSignature=true still resolves squash-merge baseline cleanly
    import eidos.core.index.context.memories as mem_ctx_mod

    assert _git(repo, "config", "log.showSignature", "true").returncode == 0
    seen_log_args: list[tuple[str, ...]] = []
    orig_run_git = mem_ctx_mod._run_git

    def _spy_run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if args and args[0] == "log":
            seen_log_args.append(args)
        return orig_run_git(cwd, *args)

    mem_ctx_mod._run_git = _spy_run_git
    try:
        resolved_sig = _resolve_squash_merge_baseline(repo, repo, eidos_dir, branch_sha, "HEAD")
    finally:
        mem_ctx_mod._run_git = orig_run_git
    assert resolved_sig == squash_sha
    assert seen_log_args and "--no-show-signature" in seen_log_args[0]

    # 6. Custom spec directory inferred from db_path when eidos_dir=None in resolve_memory_freshness_batch
    custom_repo = tmp_path / "custom_specs_repo"
    custom_repo.mkdir()
    assert _git(custom_repo, "init", "-b", "main").returncode == 0
    assert _git(custom_repo, "config", "user.email", "test@eidos.dev").returncode == 0
    assert _git(custom_repo, "config", "user.name", "Test").returncode == 0
    specs_dir = custom_repo / "specs"
    init_repository(specs_dir, title="Custom Specs Repo")
    (custom_repo / "src").mkdir()
    (custom_repo / "src" / "svc.py").write_text("x = 1\n", encoding="utf-8")
    assert _git(custom_repo, "add", ".").returncode == 0
    assert _git(custom_repo, "commit", "-qm", "init custom specs").returncode == 0

    assert _git(custom_repo, "checkout", "-b", "feat/custom").returncode == 0
    (custom_repo / "src" / "svc.py").write_text("x = 2\n", encoding="utf-8")
    assert _git(custom_repo, "add", "src/svc.py").returncode == 0
    assert _git(custom_repo, "commit", "-qm", "feat: svc").returncode == 0
    custom_branch_sha = _git(custom_repo, "rev-parse", "HEAD").stdout.strip()
    custom_mem = add_memory(
        specs_dir,
        title="Custom spec dir note",
        category="feedback",
        guidance="Keep svc pure.",
        paths=["src/svc.py"],
        auto_entities=False,
        use_semantic=False,
    )
    assert _git(custom_repo, "add", "specs/memory").returncode == 0
    assert _git(custom_repo, "commit", "-qm", "docs: add custom memory").returncode == 0
    assert _git(custom_repo, "checkout", "main").returncode == 0
    assert _git(custom_repo, "merge", "--squash", "feat/custom").returncode == 0
    assert _git(custom_repo, "commit", "-qm", "feat: custom squash").returncode == 0
    assert _git(custom_repo, "branch", "-D", "feat/custom").returncode == 0
    custom_doc = parse_spec_file(Path(custom_mem["path"]))
    assert custom_doc.frontmatter is not None
    custom_db = specs_dir / ".cache" / "index.db"
    custom_idx = get_architectural_index(custom_repo, specs_dir)
    try:
        custom_idx.sync(force=True)
    finally:
        custom_idx.close()
    custom_batch = resolve_memory_freshness_batch(
        custom_repo,
        [(custom_mem["id"], custom_doc.frontmatter)],
        set(),
        db_path=custom_db,
        eidos_dir=None,
    )
    assert custom_batch[custom_mem["id"]][0] == "fresh", custom_batch[custom_mem["id"]]
    assert f"(resolved from {custom_branch_sha[:7]})" in custom_batch[custom_mem["id"]][1]

    # 7. Safety guards: uncommitted orphan SHA, 0-parent root commit with fake SHA, non-hex SHA, and outside/symlink escape stay unverifiable
    uncommitted_fm = dict(squash_doc.frontmatter, verified_commit="1234567890abcdef1234567890abcdef12345678")
    assert evaluate_memory_freshness(repo, uncommitted_fm, catalog_ids, eidos_dir=eidos_dir)[0] == "unverifiable"
    assert _resolve_squash_merge_baseline(repo, repo, eidos_dir, "not-a-hex-sha", "HEAD") is None

    # 0-parent initial commit containing an unreachable SHA must NOT falsely resolve as a squash-merge
    root_only = tmp_path / "root_only_repo"
    root_only.mkdir()
    assert _git(root_only, "init", "-b", "main").returncode == 0
    assert _git(root_only, "config", "user.email", "test@eidos.dev").returncode == 0
    assert _git(root_only, "config", "user.name", "Test").returncode == 0
    (root_only / "src").mkdir()
    (root_only / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (root_only / "eidos" / "memory").mkdir(parents=True)
    fake_sha = "abcdef0123456789abcdef0123456789abcdef01"
    (root_only / "eidos" / "memory" / "mem-root-fake-1111.md").write_text(
        f"---\ntype: agent/memory\nid: MEM-ROOT-FAKE-1111\ntitle: Root\ncategory: feedback\nstatus: active\n"
        f"summary: Root\ntargets:\n  paths: [src/a.py]\nverified_at: '2026-12-25'\nverified_commit: {fake_sha}\n---\n# Root\n",
        encoding="utf-8",
    )
    assert _git(root_only, "add", ".").returncode == 0
    assert _git(root_only, "commit", "-qm", "initial root commit").returncode == 0
    assert (
        evaluate_memory_freshness(
            root_only,
            {"targets": {"paths": ["src/a.py"]}, "verified_at": "2026-12-25", "verified_commit": fake_sha},
            set(),
            eidos_dir=root_only / "eidos",
        )[0]
        == "unverifiable"
    )

    # Outside directory and symlinked eidos_dir pointing outside repo both fail closed (return None)
    outside = tmp_path / "outside_eidos"
    (outside / "memory").mkdir(parents=True)
    assert _resolve_squash_merge_baseline(repo, repo, outside, branch_sha, "HEAD") is None
    sym_eidos = repo / "eidos_sym"
    try:
        sym_eidos.symlink_to(outside, target_is_directory=True)
    except OSError:
        sym_eidos = None
    if sym_eidos is not None:
        assert _resolve_squash_merge_baseline(repo, repo, sym_eidos, branch_sha, "HEAD") is None


def test_memory_overlaps_remote_query_and_zero_numpy_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify detect_memory_overlaps and audit_memories work via remote query embedding and pure-Python fallback without numpy."""
    import importlib.util
    import struct
    import sys

    import eidos.core.index.semantic as sem_mod
    import eidos.core.index.semantic.remote as sem_remote_mod
    import eidos.core.lifecycle.memory.overlaps as ov_mod
    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.core.index.semantic import HARRIER_MODEL_ID

    repo, eidos_dir, _head = _setup_memory_repo(tmp_path, name="remote_overlap_repo")
    today = date(2026, 12, 26)

    res1 = add_memory(
        eidos_dir,
        title="SQLite WAL checkpoint discipline",
        category="feedback",
        summary="Always serialize schema updates under advisory lock.",
        guidance="Acquire index.db.lock before running DDL migrations.",
        why="Prevents SQLITE_BUSY under concurrent processes.",
        entities=["CMP-CORE-DB"],
        today=today,
        use_semantic=False,
    )
    res2 = add_memory(
        eidos_dir,
        title="Serialize SQLite schema migrations",
        category="feedback",
        summary="Hold index.db.lock during DDL transactions.",
        guidance="Wrap schema updates in advisory file lock and BEGIN IMMEDIATE.",
        why="Avoids lock contention.",
        entities=["CMP-CORE-DB"],
        today=today,
        use_semantic=False,
    )
    mem1_id = res1["id"]
    mem2_id = res2["id"]

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    conn = idx._get_connection()

    blob_a = struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)
    blob_b = struct.pack("<4f", 0.0, 1.0, 0.0, 0.0)
    for row in conn.execute(
        "SELECT id, type, embed_sha256 FROM entities WHERE id IN (SELECT entity_id FROM specs_fts);"
    ).fetchall():
        blob = blob_a if row["id"] in (mem1_id, mem2_id, "POL-CORE-ZERO-AI") else blob_b
        conn.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            (row["id"], row["embed_sha256"] or "sha", HARRIER_MODEL_ID, blob),
        )
    conn.commit()

    # 1. Local ONNX absent + remote query encoder active + numpy absent (sys.modules["numpy"] = None)
    remote_calls: list[str] = []
    monkeypatch.setattr(sem_mod, "get_semantic_engine", lambda _d: None)
    monkeypatch.setattr(
        sem_remote_mod,
        "encode_remote_query",
        lambda text, _ed, **_kw: (remote_calls.append(text), blob_a)[1],
    )
    monkeypatch.setitem(sys.modules, "numpy", None)
    assert ov_mod._try_import_numpy() is None

    sem_ov = detect_memory_overlaps(
        eidos_dir,
        "Unrelated lexical query",
        "Completely different wording",
        exclude_id=mem2_id,
        use_semantic=True,
    )
    assert remote_calls, (
        "Expected detect_memory_overlaps to route query through encode_semantic_query -> remote fallback"
    )
    assert any(
        d["id"] == mem1_id and d["method"] == "semantic" and d["score"] == 1.0 for d in sem_ov["duplicate_memories"]
    )
    assert any(
        o["id"] == "POL-CORE-ZERO-AI" and o["method"] == "semantic" and o["score"] == 1.0
        for o in sem_ov["spec_overlaps"]
    )

    # 2. audit_memories works semantically with zero numpy and zero ONNX/network calls
    sem_audit = audit_memories(eidos_dir, check_overlaps=True, use_semantic=True, today=today)
    assert any(
        p["method"] == "semantic" and {p["memory_a"], p["memory_b"]} == {mem1_id, mem2_id}
        for p in sem_audit["duplicate_pairs"]
    )
    assert any(o["spec_id"] == "POL-CORE-ZERO-AI" and o["method"] == "semantic" for o in sem_audit["spec_overlaps"])

    # 3. Also exercise find_spec("numpy") -> None/ValueError and malformed/NaN/Inf/zero/struct.error vector guards
    orig_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a, **k: None if name == "numpy" else orig_find_spec(name, *a, **k)
    )
    assert ov_mod._try_import_numpy() is None
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: (
            (_ for _ in ()).throw(ValueError("blocked")) if name == "numpy" else orig_find_spec(name, *a, **k)
        ),
    )
    assert ov_mod._try_import_numpy() is None
    assert ov_mod._normalize_vector_tuple(b"") is None
    assert ov_mod._normalize_vector_tuple(b"\x01\x02\x03") is None
    assert ov_mod._normalize_vector_tuple(struct.pack("<2f", 0.0, 0.0)) is None
    assert ov_mod._normalize_vector_tuple(struct.pack("<2f", float("nan"), 1.0)) is None
    assert ov_mod._normalize_vector_tuple(struct.pack("<2f", float("inf"), 1.0)) is None
    assert ov_mod._normalize_vector(struct.pack("<2f", 0.0, 0.0), None) is None
    with monkeypatch.context() as mp_err:
        mp_err.setattr(sem_mod, "unpack_embedding_f32", lambda _b: (_ for _ in ()).throw(struct.error("corrupt")))
        assert ov_mod._normalize_vector_tuple(blob_a) is None
        assert ov_mod._normalize_vector(blob_a, np) is None

    # 4. Fail-open to lexical/BM25 when remote query embedding returns None (offline) or malformed bytes
    monkeypatch.setattr(sem_remote_mod, "encode_remote_query", lambda *_a, **_kw: None)
    assert ov_mod._scan_precomputed_semantic_overlaps(conn, eidos_dir, "query") is None
    monkeypatch.setattr(sem_remote_mod, "encode_remote_query", lambda *_a, **_kw: b"\x00\x01")
    assert ov_mod._scan_precomputed_semantic_overlaps(conn, eidos_dir, "query") is None
    bm25_fallback = detect_memory_overlaps(
        eidos_dir,
        "Never call remote OpenAI Anthropic Gemini LLM APIs",
        "Deterministic offline CLI commands must never invoke remote OpenAI Anthropic or Gemini LLM APIs.",
        use_semantic=True,
    )
    assert any(
        o["id"] == "POL-CORE-ZERO-AI" and o["method"] in ("bm25", "lexical") for o in bm25_fallback["spec_overlaps"]
    )
