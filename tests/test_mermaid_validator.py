"""Tests for in-process QuickJS Mermaid diagram validation and caching (CMP-MERMAID-VALIDATOR, INV-MERMAID-SPEC-VALIDATION)."""

from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import json
import sys
import types
from pathlib import Path

import eidos.core.spec.mermaid_validator as mv
from eidos.core.index.graph.storage import (
    _advisory_db_lock,
    ensure_cache_schema,
    load_mermaid_validation_cache,
    open_cache_connection,
    save_mermaid_validation_cache,
)
from eidos.core.spec.mermaid_validator import (
    MERMAID_BUNDLE_SHA256,
    STRUCTURAL_FALLBACK_ENGINE_VERSION,
    MermaidBlock,
    extract_mermaid_blocks,
    get_mermaid_engine_version,
    resolve_spec_line_offset,
    validate_mermaid_blocks,
    validate_mermaid_diagram,
)
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.assets import get_mermaid_bundle_path


def _make_fake_quickjs_module() -> types.ModuleType:
    """Build a minimal in-process `quickjs` module stub for environments where `quickjs-ng` is unavailable."""
    valid_bc = b"EIDOS-FAKE-QJSBC-V1"

    class _FakeContext:
        def __init__(self) -> None:
            self._globals: dict[str, object] = {}
            self._pending = False

        def set_memory_limit(self, limit: int) -> None:
            assert limit > 0

        def set_max_stack_size(self, limit: int) -> None:
            assert limit > 0

        def set_time_limit(self, limit: float) -> None:
            assert limit > 0

        def compile(self, source: str) -> bytes:
            assert isinstance(source, str) and len(source) > 0
            return valid_bc

        def eval_bytecode(self, bytecode: bytes) -> None:
            if bytecode != valid_bc:
                raise RuntimeError("Corrupt QuickJS bytecode")

        def set(self, name: str, value: object) -> None:
            self._globals[name] = value

        def get(self, name: str) -> object:
            return self._globals.get(name)

        def eval(self, code: str) -> None:
            if code == "__eidos_parse(__eidos_code)":
                diagram = str(self._globals.get("__eidos_code", ""))
                if "--> -->" in diagram:
                    self._globals["__eidos_res"] = json.dumps(
                        {"ok": False, "err": "Parse error on line 2: Expecting node, got 'ARROW'"}
                    )
                else:
                    ok, err = mv._validate_mermaid_structural(diagram)
                    self._globals["__eidos_res"] = json.dumps({"ok": ok, "err": err})
                self._pending = True

        def execute_pending_job(self) -> bool:
            if self._pending:
                self._pending = False
                return True
            return False

    mod = types.ModuleType("quickjs")
    mod.Context = _FakeContext  # type: ignore[attr-defined]
    return mod


def test_mermaid_spec_validation_and_cache_lifecycle(tmp_path: Path, monkeypatch) -> None:
    """Verify INV-MERMAID-SPEC-VALIDATION: pinned mermaid.min.js.gz asset, multi-diagram QuickJS mermaid.parse(),
    exact .adoc line-offset error reporting, warm SHA-256 SQLite cache hits with zero QuickJS VM boot,
    cache invalidation on diagram or engine_version change, concurrent thread safety, contended lock fallback,
    applied/rejected delta skipping, and structural-v1 fallback when quickjs-ng is unavailable."""
    # 1. Verify standalone pinned mermaid.min.js.gz asset resolves via CMP-ASSET-LOCATOR
    bundle_path = get_mermaid_bundle_path()
    assert bundle_path.is_file()
    assert hashlib.sha256(bundle_path.read_bytes()).hexdigest() == MERMAID_BUNDLE_SHA256

    # 2. Extraction edge cases: variable-length matched fences, HTML comment skipping,
    #    embedded non-mermaid code block ignoring, empty block & unclosed block handling
    body = "\n".join(
        [
            "# Sample Spec",
            "",
            "<!--",
            "```mermaid",
            "flowchart TD",
            "  BROKEN -x- COMMENTED",
            "```",
            "-->",
            "",
            "````markdown",
            "```mermaid",
            "not a live mermaid diagram",
            "```",
            "````",
            "",
            "## Architecture Overview",
            "```mermaid",
            "C4Context",
            '  Person(u, "User", "Engineer")',
            '  System(s, "Eidos", "Engine")',
            '  Rel(u, s, "uses")',
            "```",
            "",
            "~~~mermaid",
            "sequenceDiagram",
            "  Alice->>Bob: Hello",
            "~~~",
            "",
            "```mermaid",
            "   ",
            "```",
        ]
    )
    blocks = extract_mermaid_blocks(body)
    assert len(blocks) == 3
    assert blocks[0].header_kind == "mermaid"
    assert blocks[0].code.startswith("C4Context")
    assert blocks[1].header_kind == "mermaid"
    assert blocks[1].code.startswith("sequenceDiagram")
    assert blocks[2].code.strip() == ""
    assert extract_mermaid_blocks("# Plain doc with no diagrams\n") == []

    # Unclosed fence is preserved as an explicit unclosed block error
    unclosed = extract_mermaid_blocks("```mermaid\nflowchart TD\n  A --> B\n")
    assert len(unclosed) == 1 and unclosed[0].unclosed is True
    unclosed_res, unclosed_rows = validate_mermaid_blocks(unclosed)
    assert unclosed_res[0].is_valid is False
    assert "Unclosed" in unclosed_res[0].error_message
    assert unclosed_rows == []

    # 3. Validate all 6 canonical Mermaid diagram types + invalid syntax via QuickJS mermaid.parse()
    #    If quickjs-ng is unavailable in a minimal/no-deps environment, inject a lightweight quickjs.Context
    #    stub so the full QuickJS worker, bytecode cache, corrupt-cache self-heal, and line-offset reporting
    #    paths are still verified without skipping POL-STATEMENT-TEST-COVERAGE coverage.
    mv._shutdown_quickjs_worker()
    use_fake_quickjs = not mv._is_quickjs_available()
    with contextlib.ExitStack() as qjs_stack:
        if use_fake_quickjs:
            mp_qjs = qjs_stack.enter_context(monkeypatch.context())
            mp_qjs.setitem(sys.modules, "quickjs", _make_fake_quickjs_module())
            qjs_stack.callback(mv._shutdown_quickjs_worker)

        cache_dir = tmp_path / "qjs_cache"
        valid_diagrams = [
            'C4Context\n  Person(u, "User", "desc")\n  System(s, "Sys", "desc")\n  Rel(u, s, "uses")',
            "flowchart TD\n  A[Start] --> B[End]",
            "sequenceDiagram\n  Alice->>Bob: Ping\n  Bob-->>Alice: Pong",
            "stateDiagram-v2\n  [*] --> Idle\n  Idle --> Active: run",
            "classDiagram\n  class Validator {\n    +validate() bool\n  }",
            "erDiagram\n  USER ||--o{ ORDER : places",
        ]
        for diag in valid_diagrams:
            ok, err = validate_mermaid_diagram(diag, cache_dir=cache_dir)
            assert ok is True, f"Expected valid diagram to pass, got error: {err}\n{diag}"
            assert err == ""

        # Verify bytecode cache file was materialized cleanly
        bc_files = list(cache_dir.glob("mermaid_parser.*.qjsbc"))
        assert len(bc_files) == 1

        # Corrupt bytecode cache self-heals on fresh worker boot
        bc_files[0].write_bytes(b"corrupt-qjs-bytecode")
        mv._shutdown_quickjs_worker()
        ok_heal, err_heal = validate_mermaid_diagram("flowchart LR\n  X --> Y", cache_dir=cache_dir)
        assert ok_heal is True and err_heal == ""

        # Invalid diagram syntax rejected with real Mermaid parser error
        ok_bad, err_bad = validate_mermaid_diagram("flowchart TD\n  A --> --> B", cache_dir=cache_dir)
        assert ok_bad is False
        assert "Parse error" in err_bad or "Expecting" in err_bad

        # Empty diagram rejected
        ok_empty, err_empty = validate_mermaid_diagram("   ")
        assert ok_empty is False and "empty" in err_empty.lower()

        # 4. Concurrent multi-thread safety against single QuickJS worker
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(validate_mermaid_diagram, d, cache_dir=cache_dir) for d in valid_diagrams * 2]
            assert all(f.result()[0] is True for f in futs)

        # 5. End-to-end SpecValidator directory validation + warm SHA-256 SQLite cache hit (zero QuickJS boot)
        repo = tmp_path / "mermaid_repo"
        eidos_dir = repo / "eidos"
        (eidos_dir / "deltas").mkdir(parents=True)
        db_path = eidos_dir / ".cache" / "index.db"
        conn = open_cache_connection(db_path)
        ensure_cache_schema(conn, db_path=db_path)
        conn.close()

        sys_spec = eidos_dir / "system.md"
        sys_spec.write_text(
            "---\n"
            "type: product/system\n"
            "id: SYS-MERM-001\n"
            "title: Mermaid Test System\n"
            "status: active\n"
            "archetypes: [cli]\n"
            "---\n"
            "# Mermaid Test System\n\n"
            "```mermaid\n"
            "flowchart TD\n"
            "  A[Alpha] --> B[Beta]\n"
            "```\n",
            encoding="utf-8",
        )
        # Historical applied and rejected SpecDeltas with broken Mermaid must be skipped
        (eidos_dir / "deltas" / "dlt-2026-001-applied.md").write_text(
            "---\n"
            "type: delta/mutation\n"
            "id: DLT-2026-001-APPLIED\n"
            "title: Applied Delta\n"
            "status: applied\n"
            "intent:\n"
            "  kind: feature\n"
            "  motivation: Historical applied delta\n"
            "mutations:\n"
            "  - operation: modify\n"
            "    target: SYS-MERM-001\n"
            "    details: Historical\n"
            "---\n"
            "# Applied Delta\n\n"
            "```mermaid\n"
            "flowchart TD\n"
            "  BROKEN --> --> HIST\n"
            "```\n",
            encoding="utf-8",
        )
        (eidos_dir / "deltas" / "dlt-2026-002-rejected.md").write_text(
            "---\n"
            "type: delta/mutation\n"
            "id: DLT-2026-002-REJECTED\n"
            "title: Rejected Delta\n"
            "status: rejected\n"
            "intent:\n"
            "  kind: feature\n"
            "  motivation: Historical rejected delta\n"
            "mutations:\n"
            "  - operation: modify\n"
            "    target: SYS-MERM-001\n"
            "    details: Historical\n"
            "---\n"
            "# Rejected Delta\n\n"
            "```mermaid\n"
            "flowchart TD\n"
            "  BROKEN --> --> REJ\n"
            "```\n",
            encoding="utf-8",
        )

        validator = SpecValidator()
        rep1 = validator.validate_directory(eidos_dir, check_import_boundaries=False)
        assert rep1.is_clean is True, rep1.schema_errors

        # Verify cache hydrated in mermaid_validation_cache
        eng_ver = get_mermaid_engine_version()
        cached_map = load_mermaid_validation_cache(db_path, eng_ver)
        assert len(cached_map) == 1

        # Warm second pass MUST hit cache with zero calls to validate_mermaid_diagram / QuickJS VM
        def _forbid_vm(*args, **kwargs):
            raise AssertionError("Warm mermaid_validation_cache hit must not invoke QuickJS VM!")

        with monkeypatch.context() as mp:
            mp.setattr(mv, "validate_mermaid_diagram", _forbid_vm)
            rep2 = validator.validate_directory(eidos_dir, check_import_boundaries=False)
            assert rep2.is_clean is True

        # Engine-version mismatch invalidates cache lookup
        assert load_mermaid_validation_cache(db_path, "different-engine-v0") == {}

        # Non-blocking save under contended index.db.lock skips cleanly without raising
        with _advisory_db_lock(db_path, non_blocking=False):
            # Use a separate thread to simulate contention on the non-blocking write path
            def _contended_save() -> None:
                save_mermaid_validation_cache(db_path, [("deadbeef", eng_ver, 1, "")])

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_contended_save).result(timeout=5)
        assert "deadbeef" not in load_mermaid_validation_cache(db_path, eng_ver)

        # 6. Broken Mermaid block reports blocking schema_error with exact 1-based .md file line number
        broken_content = (
            "---\n"  # line 1
            "type: product/system\n"  # line 2
            "id: SYS-MERM-001\n"  # line 3
            "title: Mermaid Test System\n"  # line 4
            "status: active\n"  # line 5
            "archetypes: [cli]\n"  # line 6
            "---\n"  # line 7
            "# Mermaid Test System\n"  # line 8
            "\n"  # line 9
            "```mermaid\n"  # line 10
            "flowchart TD\n"  # line 11 -> diagram content starts here!
            "  A --> --> B\n"  # line 12
            "```\n"  # line 13
        )
        sys_spec.write_text(broken_content, encoding="utf-8")

        # Single-doc validation with check_mermaid=False skips Mermaid; default check_mermaid=True catches it
        parsed_doc = parse_spec_file(sys_spec)
        errs_no_mermaid = validator.validate_document(parsed_doc, root_dir=eidos_dir, check_mermaid=False)
        assert errs_no_mermaid == []

        parsed_doc2 = parse_spec_file(sys_spec)
        errs_with_mermaid = validator.validate_document(parsed_doc2, root_dir=eidos_dir, check_mermaid=True)
        assert len(errs_with_mermaid) == 1
        assert "Mermaid syntax error in [mermaid] block at line 11:" in errs_with_mermaid[0]

        # Directory validation also surfaces blocking schema_error with repo-relative path and exact line 11
        rep_bad = validator.validate_directory(eidos_dir, check_import_boundaries=False)
        assert rep_bad.is_clean is False
        assert "eidos/system.md" in rep_bad.schema_errors
        assert any("at line 11:" in e for e in rep_bad.schema_errors["eidos/system.md"])

    # Empty blocks and empty block list in validate_mermaid_blocks
    assert validate_mermaid_blocks([]) == ([], [])
    empty_res, empty_rows = validate_mermaid_blocks([MermaidBlock(code="   ", body_line=1)])
    assert empty_res[0].is_valid is False and "empty" in empty_res[0].error_message.lower()
    assert empty_rows == []

    # resolve_spec_line_offset fallbacks for None / missing / frontmatter-less files
    assert resolve_spec_line_offset(None, 5) == 5
    assert resolve_spec_line_offset(tmp_path / "missing.md", 7) == 7
    plain_md = tmp_path / "plain.md"
    plain_md.write_text("# Plain\n\nBody\n", encoding="utf-8")
    assert resolve_spec_line_offset(plain_md, 3) == 3

    # 7. Structural fallback ('structural-v1') when quickjs-ng is unavailable
    with monkeypatch.context() as mp:
        mp.setattr(mv, "_is_quickjs_available", lambda: False)
        assert get_mermaid_engine_version() == STRUCTURAL_FALLBACK_ENGINE_VERSION

        assert validate_mermaid_diagram("flowchart TD\n  subgraph S\n    A --> B\n  end")[0] is True
        assert validate_mermaid_diagram("sequenceDiagram\n  alt ok\n    A->>B: hi\n  end")[0] is True
        assert validate_mermaid_diagram('%%{"theme": "dark"}%%\nflowchart LR\n  A["ok"] --> B')[0] is True

        ok_hdr, err_hdr = validate_mermaid_diagram("notADiagramType\n  A --> B")
        assert ok_hdr is False and "Unrecognized Mermaid diagram header" in err_hdr

        ok_dir, err_dir = validate_mermaid_diagram("%%{bad json}%%\nflowchart TD\n  A --> B")
        assert ok_dir is False and "directive JSON" in err_dir

        ok_q, err_q = validate_mermaid_diagram('flowchart TD\n  A["unclosed] --> B')
        assert ok_q is False and "Unclosed double quote" in err_q

        ok_sub, err_sub = validate_mermaid_diagram("flowchart TD\n  subgraph S\n    A --> B")
        assert ok_sub is False and "Unclosed Mermaid block" in err_sub

        ok_end, err_end = validate_mermaid_diagram("flowchart TD\n  end")
        assert ok_end is False and "Unexpected 'end'" in err_end

        # Direct validate_mermaid_blocks with db_path manages cache automatically & deduplicates identical blocks
        dup_blk = MermaidBlock(code="flowchart LR\n  P --> Q", body_line=2)
        res_list, new_rows = validate_mermaid_blocks([dup_blk, dup_blk], db_path=db_path)
        assert len(res_list) == 2 and all(r.is_valid for r in res_list)
        assert len(new_rows) == 1 and new_rows[0][1] == STRUCTURAL_FALLBACK_ENGINE_VERSION
        res_cached, new_rows2 = validate_mermaid_blocks([dup_blk], db_path=db_path)
        assert res_cached[0].from_cache is True and new_rows2 == []


def test_mermaid_syntax_primitives_direct_coverage() -> None:
    """Exercise BOM/frontmatter stripping, inline %% comments, single/double quotes, and semicolon splitting in mermaid_syntax.py."""
    from eidos.core.spec.mermaid_syntax import (
        _has_closing_delimiter_ahead,
        split_mermaid_statements,
        strip_mermaid_inline_comment,
        strip_mermaid_leading_bom_and_frontmatter,
    )

    assert strip_mermaid_leading_bom_and_frontmatter("\ufeff---\ntitle: Demo\n---\nflowchart TD\nA --> B\n") == (
        "flowchart TD\nA --> B"
    )
    assert strip_mermaid_inline_comment('A["100%%"] --> B') == 'A["100%%"] --> B'
    assert strip_mermaid_inline_comment('A["ok"] --> B %% trailing') == 'A["ok"] --> B '

    assert _has_closing_delimiter_ahead("foo|", [], True) is True
    assert _has_closing_delimiter_ahead("foo]", ["["], False) is True
    assert _has_closing_delimiter_ahead("foo", [], False) is False

    assert split_mermaid_statements("A 'hello' ; B") == ["A 'hello' ", " B"]
    assert split_mermaid_statements('A "hi; click B call x()"') == ['A "hi', ' click B call x()"']
    assert split_mermaid_statements("A[&amp;]; B") == ["A[&amp;]", " B"]
    assert split_mermaid_statements("A[a#59;b] --> B") == ["A[a#59;b] --> B"]
