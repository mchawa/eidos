"""Guardrail tests for INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY (DLT-2026-229)."""

from __future__ import annotations

import gzip
from pathlib import Path

from eidos.portal.mermaid import _is_unsafe_mermaid_click_statement, _sanitize_mermaid_block

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "src" / "eidos" / "portal" / "frontend" / "src"
BUNDLE_GZ = REPO_ROOT / "assets" / "portal" / "bundle.html.gz"


def test_inv_portal_live_selection_and_mermaid_click_parity() -> None:
    """INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY: verifies backend Mermaid click parity, useSelectedEntity adoption, and air-gapped bundle bounds."""
    # 1. Shared Python/TS Mermaid click sanitizer test-vector corpus (safe & unsafe)
    import json

    vectors_path = REPO_ROOT / "tests" / "fixtures" / "mermaid_click_vectors.json"
    assert vectors_path.is_file(), f"Missing shared Mermaid click vector fixture: {vectors_path}"
    vectors = json.loads(vectors_path.read_text(encoding="utf-8"))
    for stmt in vectors["safe"]:
        assert _is_unsafe_mermaid_click_statement(stmt) is False, f"Falsely flagged safe vector: {stmt}"
    for stmt in vectors["unsafe"]:
        assert _is_unsafe_mermaid_click_statement(stmt) is True, f"Failed to strip unsafe vector: {stmt}"

    safe_statements = [
        "click --> submitted",
        "click-handler --> api",
        "click->>api: POST /submit",
        "click A -- triggers --> B",
        "click A --> B",
        'click A href "https://example.com/docs" "Open Docs" _blank',
        'click B "https://example.com/callback?call=1" "View call logs"',
    ]
    for stmt in safe_statements:
        assert _is_unsafe_mermaid_click_statement(stmt) is False, f"Falsely flagged safe statement: {stmt}"

    # 2. Backend Mermaid click sanitizer strips unsafe callbacks, call directives, and XSS URI schemes
    unsafe_statements = [
        "click A call evilCallback()",
        'click A href "https://example.com" call evilFn()',
        'click A "javascript:alert(1)"',
        'click A "j&#x61;vascript:alert(1)"',
        'click A "data:text/html,<svg onload=alert(1)>"',
        'click A "vbscript:msgbox(1)"',
        "click A callbackFn",
    ]
    for stmt in unsafe_statements:
        assert _is_unsafe_mermaid_click_statement(stmt) is True, f"Failed to strip unsafe statement: {stmt}"

    # Full block round-trip preserves valid click nodes/edges while stripping unsafe directives
    sample_diagram = (
        "flowchart TD\n"
        "  click --> submitted\n"
        "  click-handler --> api\n"
        "  click A call evilCallback()\n"
        '  click B "javascript:alert(1)"\n'
        '  click C href "https://example.com/safe"\n'
    )
    sanitized = _sanitize_mermaid_block(sample_diagram)
    assert "click --> submitted" in sanitized
    assert "click-handler --> api" in sanitized
    assert 'click C href "https://example.com/safe"' in sanitized
    assert "evilCallback" not in sanitized
    assert "javascript:" not in sanitized

    seq_diagram = "sequenceDiagram\n  click->>api: POST /submit\n  click A call boom()\n"
    sanitized_seq = _sanitize_mermaid_block(seq_diagram)
    assert "click->>api: POST /submit" in sanitized_seq
    assert "boom()" not in sanitized_seq

    # 3. Shared ID-only useSelectedEntity hook exists and is adopted by DesignView.tsx and BusinessView.tsx
    hook_path = FRONTEND_SRC / "lib" / "useSelectedEntity.ts"
    assert hook_path.is_file(), "Missing src/eidos/portal/frontend/src/lib/useSelectedEntity.ts"
    hook_src = hook_path.read_text(encoding="utf-8")
    assert "export function findEntityById" in hook_src
    assert "export function useSelectedEntity" in hook_src

    design_src = (FRONTEND_SRC / "components" / "views" / "DesignView.tsx").read_text(encoding="utf-8")
    assert "@/lib/useSelectedEntity" in design_src
    assert "useSelectedEntity<" in design_src
    assert "findEntityById(" in design_src
    assert "useState<SpecFlow | null>" not in design_src

    business_src = (FRONTEND_SRC / "components" / "views" / "BusinessView.tsx").read_text(encoding="utf-8")
    assert "@/lib/useSelectedEntity" in business_src
    assert "useSelectedEntity<" in business_src
    assert "findEntityById(" in business_src
    assert "useState<SelectedBusinessEntity | null>" not in business_src

    # 4. Air-gapped compiled portal bundle stays strictly <= 5 MiB uncompressed and <= 2 MiB gzipped
    assert BUNDLE_GZ.is_file()
    gz_bytes = BUNDLE_GZ.read_bytes()
    assert len(gz_bytes) <= 2 * 1024 * 1024, f"bundle.html.gz exceeds 2 MiB ({len(gz_bytes)} bytes)"
    raw_bytes = gzip.decompress(gz_bytes)
    assert len(raw_bytes) <= 5 * 1024 * 1024, f"bundle.html exceeds 5 MiB ({len(raw_bytes)} bytes)"
