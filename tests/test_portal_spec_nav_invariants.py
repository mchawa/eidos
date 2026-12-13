"""Portal canonical spec-path resolution and air-gapped bundle invariant tests (INV-PORTAL-CANONICAL-SPEC-PATH-RESOLUTION)."""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

from eidos.portal.assets import get_portal_html_template

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = REPO_ROOT / "src" / "eidos" / "portal" / "frontend"
SIZE_BUDGET_BYTES = 5 * 1024 * 1024


def test_inv_portal_canonical_spec_path_resolution() -> None:
    """Verify INV-PORTAL-CANONICAL-SPEC-PATH-RESOLUTION: single-source specNav.ts resolution, CatalogView dedup, fast-check devOnly, and <=5 MiB bundle."""
    spec_nav = (FRONTEND_DIR / "src" / "lib" / "specNav.ts").read_text(encoding="utf-8")
    views_dir = FRONTEND_DIR / "src" / "components" / "views"
    catalog_view = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [views_dir / "CatalogView.tsx", *sorted((views_dir / "catalog").glob("*.ts*"))]
    )
    pkg_json = json.loads((FRONTEND_DIR / "package.json").read_text(encoding="utf-8"))
    prop_test = FRONTEND_DIR / "tests" / "property-spec-nav.test.ts"

    # 1. specNav.ts is the single canonical source of resolveRelativeSpecPath and specPathSegmentsMatchResolved
    assert "export function resolveRelativeSpecPath(" in spec_nav
    assert "export function specPathSegmentsMatchResolved(" in spec_nav

    # 2. CatalogView.tsx (and views/catalog/*) delegates to specNav.ts and defines zero duplicate private path resolvers
    assert "resolveRelativeSpecPath" in catalog_view
    assert "specPathSegmentsMatchResolved" in catalog_view
    assert re.search(r"\bfunction\s+resolveRelativeSpecPath\b", catalog_view) is None
    assert re.search(r"\bfunction\s+matchesResolvedSpecPath\b", catalog_view) is None

    # 3. fast-check is strictly devDependencies-only and property-spec-nav.test.ts exists
    assert "fast-check" in pkg_json.get("devDependencies", {})
    assert "fast-check" not in pkg_json.get("dependencies", {})
    assert prop_test.is_file()
    prop_src = prop_test.read_text(encoding="utf-8")
    assert "fast-check" in prop_src
    assert "resolveRelativeSpecPath" in prop_src
    assert "specPathSegmentsMatchResolved" in prop_src

    # 4. Packaged air-gapped portal bundle stays <= 5 MiB uncompressed and matches gzip asset
    bundle_gz = REPO_ROOT / "assets" / "portal" / "bundle.html.gz"
    assert bundle_gz.is_file()
    raw_html = gzip.decompress(bundle_gz.read_bytes()).decode("utf-8")
    assert len(raw_html.encode("utf-8")) <= SIZE_BUDGET_BYTES
    assert raw_html == get_portal_html_template()
