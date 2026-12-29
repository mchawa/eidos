"""Phase 3.2 Portal Lockdown tests: #148 backend coercion fixes, shared C4 slug fixture, and Option A allowlist checks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from eidos.core.index.graph import graph_index as _graph_index_mod
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.spec.parser import safe_load_yaml
from eidos.portal.builder import (
    _build_chunked_bootstrap_payload,
    _normalize_chunk_frontmatter,
    build_static_portal,
)
from eidos.portal.generator import (
    _coerce_mutation_entries,
    _coerce_optional_portal_str,
    get_portal_data,
)
from eidos.portal.mermaid import _generate_c4_containers_mermaid
from eidos.portal.mermaid_sanitize import (
    _FLOWCHART_MERMAID_RESERVED_IDS,
    _sanitize_mermaid_node_id,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PORTAL_SCHEMA_PATH = REPO_ROOT / "assets" / "schemas" / "portal" / "portal-data.v1.schema.yaml"
SLUG_VECTORS_PATH = REPO_ROOT / "tests" / "fixtures" / "mermaid_node_slug_vectors.json"
MERMAID_TS_PATH = REPO_ROOT / "src" / "eidos" / "portal" / "frontend" / "src" / "lib" / "mermaid.ts"


def _close_cached_index(eidos_dir: Path) -> None:
    key = eidos_dir.resolve()
    with _graph_index_mod._INDEX_LOCK:
        inst = _graph_index_mod._INDEX_INSTANCES.pop(key, None)
        if _graph_index_mod._INDEX_INSTANCE is inst:
            _graph_index_mod._INDEX_INSTANCE = None
    if inst is not None:
        inst.close()


def _load_validators() -> tuple[jsonschema.Draft202012Validator, jsonschema.Draft202012Validator]:
    schema = safe_load_yaml(PORTAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert isinstance(schema, dict)
    root_validator = jsonschema.Draft202012Validator(schema)
    chunk_validator = jsonschema.Draft202012Validator(
        {
            "$schema": schema["$schema"],
            "$defs": schema["$defs"],
            "$ref": "#/$defs/SpecChunk",
        }
    )
    return root_validator, chunk_validator


def _assert_valid(validator: jsonschema.Draft202012Validator, instance: dict[str, Any], label: str) -> None:
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.absolute_path))
    if errors:
        msg = "\n".join(f"  - {'.'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors[:8])
        pytest.fail(f"{label} failed portal-data.v1.schema.yaml validation:\n{msg}")


def test_p3_coercion_helpers_handle_numeric_shas_dates_bools_and_malformed_containers() -> None:
    """Direct unit checks for _coerce_optional_portal_str, _coerce_mutation_entries, and _normalize_chunk_frontmatter."""
    assert _coerce_optional_portal_str(None) is None
    assert _coerce_optional_portal_str("   ") is None
    assert _coerce_optional_portal_str({"nested": 1}) is None
    assert _coerce_optional_portal_str([1, 2]) is None
    assert _coerce_optional_portal_str(1234567) == "1234567"
    assert _coerce_optional_portal_str(True) == "true"
    assert _coerce_optional_portal_str(False) == "false"
    assert _coerce_optional_portal_str("abcdef1") == "abcdef1"

    assert _coerce_mutation_entries("not-a-list") == []
    coerced_muts = _coerce_mutation_entries(
        [
            "not-a-dict",
            42,
            {
                "operation": False,
                "target": 404,
                "title": 101,
                "details": 3.14,
                "entity_type": True,
                "expect": "not-an-object",
            },
            {
                "operation": "MODIFY",
                "target": "CNT-CORE",
                "details": True,
                "expect": {"status": "active"},
            },
        ]
    )
    assert len(coerced_muts) == 2
    assert coerced_muts[0] == {
        "operation": "false",
        "target": "404",
        "title": "101",
        "details": "3.14",
        "entity_type": "true",
    }
    assert coerced_muts[1]["operation"] == "modify"
    assert coerced_muts[1]["target"] == "CNT-CORE"
    assert coerced_muts[1]["details"] == "true"
    assert coerced_muts[1]["expect"] == {"status": "active"}

    normalized_fm = _normalize_chunk_frontmatter(
        {
            "type": "delta/mutation",
            "status": True,
            "vcs": {"branch": 2026, "base_commit": 1234567},
            "mutations": [
                {
                    "operation": "modify",
                    "target": 9001,
                    "title": False,
                    "details": 2.71,
                    "entity_type": 7,
                    "expect": None,
                }
            ],
            "decisions": [
                {
                    "id": 101,
                    "title": True,
                    "decision": 42,
                    "rationale": 3.14,
                    "rejected_alternatives": [{"option": 1, "reason_rejected": False}],
                }
            ],
            "invariants": [
                {
                    "id": "INV-DEMO-CHUNK",  # eidos:fixture
                    "rule": 555,
                    "test_binding": False,
                }
            ],
            "technical": {
                "invariants": [
                    {
                        "id": "INV-DEMO-TECH",  # eidos:fixture
                        "rule": True,
                        "test_binding": 999,
                    }
                ]
            },
        }
    )
    assert normalized_fm["status"] == "true"
    assert normalized_fm["vcs"] == {"branch": "2026", "base_commit": "1234567"}
    assert normalized_fm["mutations"] == [
        {
            "operation": "modify",
            "target": "9001",
            "title": "false",
            "details": "2.71",
            "entity_type": "7",
        }
    ]
    assert normalized_fm["decisions"][0]["id"] == "101"
    assert normalized_fm["decisions"][0]["title"] == "true"
    assert normalized_fm["decisions"][0]["decision"] == "42"
    assert normalized_fm["decisions"][0]["rationale"] == "3.14"
    assert normalized_fm["invariants"][0]["rule"] == "555"
    assert normalized_fm["invariants"][0]["test_binding"] == "false"
    assert normalized_fm["technical"]["invariants"][0]["rule"] == "true"
    assert normalized_fm["technical"]["invariants"][0]["test_binding"] == "999"


def test_p3_fixes_all_four_148_backend_coercion_gaps_end_to_end(tmp_path: Path) -> None:
    """Verify all 4 #148 gaps pass portal-data.v1.schema.yaml strictly in get_portal_data and specs/<id>.json chunks."""
    root_validator, chunk_validator = _load_validators()
    repo = tmp_path / "demo_148"
    init_repository(repo, title="Demo Coercion Check", force=True)
    eidos_dir = repo / "eidos"

    try:
        # Gap 1: personas[].status as unquoted bool & int
        (eidos_dir / "personas" / "per-bool.md").write_text(
            "---\n"
            "type: product/persona\n"
            "id: PER-BOOL\n"
            "title: Bool Status Operator\n"
            "status: true\n"
            "role_type: human_operator\n"
            "goals:\n"
            "  - 100\n"
            "---\n"
            "# Persona: Bool Status Operator\n",
            encoding="utf-8",
        )
        (eidos_dir / "personas" / "per-int.md").write_text(
            "---\n"
            "type: product/persona\n"
            "id: PER-INT\n"
            "title: Int Status Operator\n"
            "status: 2026\n"
            "role_type: automated_agent\n"
            "---\n"
            "# Persona: Int Status Operator\n",
            encoding="utf-8",
        )

        # Gap 2 + Gap 4: delta with all-numeric 7+ digit vcs.base_commit AND unquoted draft scalars in mutations[]
        (eidos_dir / "deltas" / "dlt-2026-148.md").write_text(
            "---\n"
            "type: delta/mutation\n"
            "id: DLT-2026-148\n"
            "title: Numeric SHA & Draft Chunk Scalars\n"
            "status: applied\n"
            "intent:\n"
            "  kind: bug\n"
            "  motivation: Coerce numeric git SHAs and draft mutation scalars.\n"
            "vcs:\n"
            "  branch: 2026\n"
            "  base_commit: 1234567\n"
            "mutations:\n"
            "  - operation: modify\n"
            "    target: 404\n"
            "    title: 101\n"
            "    details: 3.14\n"
            "    entity_type: false\n"
            "    expect: null\n"
            "  - operation: create\n"
            "    target: CNT-CORE\n"
            "    title: true\n"
            "    details: true\n"
            "decisions:\n"
            "  - id: DEC-DEMO-148\n"
            "    title: 8080\n"
            "    decision: true\n"
            "    rationale: 1.5\n"
            "---\n"
            "# SpecDelta: Numeric SHA & Draft Chunk Scalars\n\nBody text.\n",
            encoding="utf-8",
        )

        # Gap 3: memories[].verified_commit (all-numeric SHA), expires_at (YAML date), promoted_to (int/bool)
        (eidos_dir / "memory").mkdir(parents=True, exist_ok=True)
        (eidos_dir / "memory" / "mem-148-a.md").write_text(
            "---\n"
            "type: agent/memory\n"
            "id: MEM-DEMO-148A\n"
            "title: Numeric Commit Memory\n"
            "category: project\n"
            "status: active\n"
            "summary: Verify numeric SHA and YAML date coercion.\n"
            "verified_at: 2026-01-15\n"
            "verified_commit: 1234567\n"
            "expires_at: 2027-06-30\n"
            "promoted_to: 42\n"
            "targets:\n"
            "  entities: [PER-BOOL]\n"
            "---\n"
            "# Memory: Numeric Commit\n",
            encoding="utf-8",
        )
        (eidos_dir / "memory" / "mem-148-b.md").write_text(
            "---\n"
            "type: agent/memory\n"
            "id: MEM-DEMO-148B\n"
            "title: Null Optional Memory\n"
            "category: feedback\n"
            "status: active\n"
            "summary: Verify None stays None while bool promoted_to coerces.\n"
            "verified_at: '2026-01-15'\n"
            "verified_commit: null\n"
            "expires_at: null\n"
            "promoted_to: true\n"
            "targets:\n"
            "  entities: [PER-INT]\n"
            "---\n"
            "# Memory: Null Optional\n",
            encoding="utf-8",
        )

        # 1. Validate raw get_portal_data()
        payload = get_portal_data(eidos_dir)
        _assert_valid(root_validator, payload, "get_portal_data() #148")

        per_by_id = {p["id"]: p for p in payload["personas"]}
        assert per_by_id["PER-BOOL"]["status"] == "true"
        assert per_by_id["PER-INT"]["status"] == "2026"

        dlt_148 = next(d for d in payload["deltas"]["applied"] if d["id"] == "DLT-2026-148")
        assert dlt_148["vcs"]["branch"] == "2026"
        assert dlt_148["vcs"]["base_commit"] == "1234567"
        assert dlt_148["mutations"][0]["target"] == "404"
        assert dlt_148["mutations"][0]["title"] == "101"
        assert dlt_148["mutations"][0]["details"] == "3.14"
        assert dlt_148["mutations"][0]["entity_type"] == "false"
        assert "expect" not in dlt_148["mutations"][0]

        mem_by_id = {m["id"]: m for m in payload["memories"]}
        assert mem_by_id["MEM-DEMO-148A"]["verified_commit"] == "1234567"
        assert mem_by_id["MEM-DEMO-148A"]["expires_at"] == "2027-06-30"
        assert mem_by_id["MEM-DEMO-148A"]["promoted_to"] == "42"
        assert mem_by_id["MEM-DEMO-148B"]["verified_commit"] is None
        assert mem_by_id["MEM-DEMO-148B"]["expires_at"] is None
        assert mem_by_id["MEM-DEMO-148B"]["promoted_to"] == "true"

        # 2. Build chunked static site and strictly validate data.json, portal-data-*.js, and specs/DLT-2026-148.json
        site_dir = build_static_portal(eidos_dir, tmp_path / "site_chunked", single_file=False)
        data_json = json.loads((site_dir / "data.json").read_text(encoding="utf-8"))
        _assert_valid(root_validator, data_json, "chunked data.json #148")

        chunk_by_id: dict[str, dict[str, Any]] = {}
        for chunk_path in sorted((site_dir / "specs").glob("*.json")):
            chunk_obj = json.loads(chunk_path.read_text(encoding="utf-8"))
            _assert_valid(chunk_validator, chunk_obj, f"specs/{chunk_path.name}")
            chunk_by_id[chunk_obj["id"]] = chunk_obj

        dlt_chunk = chunk_by_id["DLT-2026-148"]
        assert dlt_chunk["frontmatter"]["vcs"]["base_commit"] == "1234567"
        assert dlt_chunk["frontmatter"]["mutations"][0]["target"] == "404"
        assert dlt_chunk["frontmatter"]["mutations"][0]["title"] == "101"
        assert dlt_chunk["frontmatter"]["mutations"][0]["details"] == "3.14"
        assert dlt_chunk["frontmatter"]["mutations"][0]["entity_type"] == "false"
        assert "expect" not in dlt_chunk["frontmatter"]["mutations"][0]
        assert dlt_chunk["frontmatter"]["mutations"][1]["title"] == "true"
        assert dlt_chunk["frontmatter"]["mutations"][1]["details"] == "true"
        assert dlt_chunk["frontmatter"]["decisions"][0]["title"] == "8080"
        assert dlt_chunk["frontmatter"]["decisions"][0]["decision"] == "true"
        assert dlt_chunk["frontmatter"]["decisions"][0]["rationale"] == "1.5"

        # 3. Direct builder historical compaction coerces unquoted mutation scalars too
        compacted = _build_chunked_bootstrap_payload(
            {
                "specs": [],
                "deltas": {
                    "applied": [
                        {
                            "id": "DLT-DEMO-COMPACT",
                            "is_archived": True,
                            "mutations": [{"operation": True, "target": 404, "title": 101, "details": 3.14}],
                        }
                    ]
                },
            },
            tmp_path / "direct_specs",
        )
        assert compacted["deltas"]["applied"][0]["mutations"] == [
            {"operation": "true", "target": "404", "title": "101"}
        ]
    finally:
        _close_cached_index(eidos_dir)


def test_p3_shared_mermaid_node_slug_fixture_completeness_and_c4_parity() -> None:
    """Verify tests/fixtures/mermaid_node_slug_vectors.json covers all reserved keywords and matches Python sanitizer."""
    assert SLUG_VECTORS_PATH.is_file()
    fixture = json.loads(SLUG_VECTORS_PATH.read_text(encoding="utf-8"))
    vectors = fixture["vectors"]
    assert len(vectors) >= 25

    covered_reserved = {entry["raw_id"].lower() for entry in vectors}
    missing_reserved = _FLOWCHART_MERMAID_RESERVED_IDS - covered_reserved
    assert not missing_reserved, f"Shared slug fixture missing Mermaid reserved keywords: {sorted(missing_reserved)}"

    for entry in vectors:
        raw_id = entry["raw_id"]
        expected = entry["expected_slug"]
        assert _sanitize_mermaid_node_id(raw_id) == expected, f"Mismatch for {raw_id!r}"

    # Verify C4 Level 2 Mermaid emitter uses the exact fixture slugs for every vector
    sample = vectors[:10]
    comps = [
        {
            "id": entry["raw_id"],
            "title": f"Demo Service {i}",
            "container_type": "service",
            "runtime": "Python",
            "dependencies": {"internal_containers": [], "external_services": []},
            "contracts": {"provides": [], "consumes": []},
        }
        for i, entry in enumerate(sample)
    ]
    diagram = _generate_c4_containers_mermaid(comps, system_id="SYS-DEMO", system_title="Demo System")
    for entry in sample:
        assert f"      {entry['expected_slug']}[" in diagram


def test_p3_mermaid_ts_enforces_option_a_allowlist_without_css_blocklist() -> None:
    """Source-level guardrail confirming mermaid.ts replaced FORBIDDEN_CSS_PROPS with strict Option A allowlists."""
    source = MERMAID_TS_PATH.read_text(encoding="utf-8")
    assert "FORBIDDEN_CSS_PROPS" not in source, "Legacy CSS blocklist must be replaced by strict allowlist"
    assert "FOREIGN_OBJECT_FORBIDDEN_TAGS" not in source, "Legacy tag blocklist must be replaced by strict allowlist"
    assert "FOREIGN_OBJECT_ALLOWED_TAGS" in source
    assert "FOREIGN_OBJECT_ALLOWED_CLASSES" in source
    assert "FOREIGN_OBJECT_CSS_VALIDATORS" in source
    assert "SVG_ALLOWED_CSS_PROPS" in source
    assert re.search(r"\bhtmlLabels\s*:\s*true\b", source) is not None
    # Verify required tiny HTML tag allowlist members are explicitly present
    for required_tag in (
        "div",
        "span",
        "p",
        "br",
        "b",
        "strong",
        "i",
        "em",
        "code",
        "small",
        "sub",
        "sup",
        "ul",
        "ol",
        "li",
    ):
        assert f'"{required_tag}"' in source
    # Verify A11 Mermaid 12.4.1 sentinel decoding remains intact
    assert r"\uFB02\u00B0\u00B0" in source
    assert r"\u00B6\u00DF" in source
