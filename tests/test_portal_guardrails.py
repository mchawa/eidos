"""Guardrail tests for INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY (DLT-2026-229)."""

from __future__ import annotations

import gzip
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "src" / "eidos" / "portal" / "frontend" / "src"
BUNDLE_GZ = REPO_ROOT / "assets" / "portal" / "bundle.html.gz"


def test_inv_portal_live_selection_and_mermaid_click_parity() -> None:
    """INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY: verifies Mermaid strict/secure/dompurifyConfig, useSelectedEntity adoption, and air-gapped bundle bounds."""
    # 1. Frontend mermaid.ts enforces native Mermaid strict securityLevel, secure keys, and hardened dompurifyConfig
    mermaid_ts = (FRONTEND_SRC / "lib" / "mermaid.ts").read_text(encoding="utf-8")
    for token in (
        'securityLevel: "strict"',
        "secure: [",
        "dompurifyConfig: {",
        "ALLOW_DATA_ATTR: false",
        "SANITIZE_DOM: true",
    ):
        assert token in mermaid_ts, f"Missing proportional Mermaid security guardrail token: {token}"

    # 2. Shared ID-only useSelectedEntity hook exists and is adopted by DesignView.tsx and BusinessView.tsx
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

    # 3. Air-gapped compiled portal bundle stays strictly <= 5 MiB uncompressed and <= 2 MiB gzipped
    assert BUNDLE_GZ.is_file()
    gz_bytes = BUNDLE_GZ.read_bytes()
    assert len(gz_bytes) <= 2 * 1024 * 1024, f"bundle.html.gz exceeds 2 MiB ({len(gz_bytes)} bytes)"
    raw_bytes = gzip.decompress(gz_bytes)
    assert len(raw_bytes) <= 5 * 1024 * 1024, f"bundle.html exceeds 5 MiB ({len(raw_bytes)} bytes)"
