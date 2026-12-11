"""Portal safe_fs static build symlink refusal and frontend Mermaid highlight fuzz verification."""

from __future__ import annotations

import gzip
import os
from pathlib import Path

import pytest

from eidos.portal.builder import build_static_portal

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_MERMAID_FUZZ_TEST = (
    REPO_ROOT / "src" / "eidos" / "portal" / "frontend" / "tests" / "property-mermaid-highlight.test.ts"
)
PORTAL_BUNDLE_GZ = REPO_ROOT / "assets" / "portal" / "bundle.html.gz"
MAX_BUNDLE_UNCOMPRESSED_BYTES = 5 * 1024 * 1024


def _write_minimal_portal_specs(eidos_dir: Path) -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-PORTAL-SAFE\n"
        "title: Portal Safe System\n"
        "status: active\n"
        "archetypes:\n"
        "  - web_app\n"
        "---\n"
        "= System: Portal Safe\n\n"
        "Minimal system specification.\n",
        encoding="utf-8",
    )


def test_inv_portal_safe_build_and_mermaid_fuzz(tmp_path: Path) -> None:
    """INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ: Portal builder refuses symlinks via safe_fs and frontend fast-check Mermaid fuzz suite keeps bundle <= 5 MiB."""
    # 1. Verify frontend dev-only fast-check property fuzz test exists and covers required exports.
    assert FRONTEND_MERMAID_FUZZ_TEST.is_file(), f"Missing frontend property fuzz test: {FRONTEND_MERMAID_FUZZ_TEST}"
    fuzz_src = FRONTEND_MERMAID_FUZZ_TEST.read_text(encoding="utf-8")
    for token in ("fast-check", "parseMermaidEdges", "matchSvgEdgeEndpoints", "buildHighlightOptions"):
        assert token in fuzz_src, f"Missing '{token}' in {FRONTEND_MERMAID_FUZZ_TEST.name}"

    # 2. Verify air-gapped portal bundle stays <= 5 MiB uncompressed.
    assert PORTAL_BUNDLE_GZ.is_file(), f"Missing compiled portal bundle: {PORTAL_BUNDLE_GZ}"
    raw_bundle_bytes = gzip.decompress(PORTAL_BUNDLE_GZ.read_bytes())
    assert len(raw_bundle_bytes) <= MAX_BUNDLE_UNCOMPRESSED_BYTES, (
        f"Portal bundle exceeded 5 MiB cap: {len(raw_bundle_bytes)} bytes"
    )

    # 3. Positive controls: both chunked and --single-file static builds succeed cleanly via safe_fs.
    repo = tmp_path / "portal_repo"
    eidos_dir = repo / "eidos"
    _write_minimal_portal_specs(eidos_dir)

    chunked_out = build_static_portal(eidos_dir, tmp_path / "site_chunked", single_file=False)
    assert (chunked_out / "index.html").is_file()
    assert (chunked_out / "data.json").is_file()
    assert (chunked_out / "favicon.svg").is_file()
    assert (chunked_out / "assets").is_dir()
    assert (chunked_out / "specs").is_dir()

    single_out = build_static_portal(eidos_dir, tmp_path / "site_single", single_file=True)
    assert (single_out / "index.html").is_file()
    assert (single_out / "data.json").is_file()
    assert (single_out / "favicon.svg").is_file()

    # 4. Symlink refusal across output_dir, assets/, specs/, index.html, data.json, and favicon.svg
    #    for both chunked (single_file=False) and standalone (single_file=True) builds.
    if os.name != "nt":
        outside_dir = tmp_path / "outside_dir"
        outside_dir.mkdir()
        outside_sentinel = outside_dir / "sentinel.txt"
        outside_sentinel.write_text("UNTOUCHED", encoding="utf-8")

        # 4a. Symlinked output_dir itself (chunked + single-file)
        sym_out = tmp_path / "sym_out"
        sym_out.symlink_to(outside_dir)
        for sf in (False, True):
            with pytest.raises(ValueError, match=r"symlink|symbolic link"):
                build_static_portal(eidos_dir, sym_out, single_file=sf)

        # 4b. Symlinked assets/ and specs/ directories (chunked build)
        for sub_name in ("assets", "specs"):
            out_sub = tmp_path / f"out_sym_{sub_name}"
            out_sub.mkdir()
            (out_sub / sub_name).symlink_to(outside_dir)
            with pytest.raises(ValueError, match=r"symlink|symbolic link"):
                build_static_portal(eidos_dir, out_sub, single_file=False)

        # 4c. Symlinked index.html, data.json, favicon.svg (chunked + single-file)
        for fname in ("index.html", "data.json", "favicon.svg"):
            for sf in (False, True):
                out_f = tmp_path / f"out_sym_{fname.replace('.', '_')}_{int(sf)}"
                out_f.mkdir()
                (out_f / fname).symlink_to(outside_sentinel)
                with pytest.raises(ValueError, match=r"symlink|symbolic link"):
                    build_static_portal(eidos_dir, out_f, single_file=sf)

        # Confirm zero external mutations
        assert outside_sentinel.read_text(encoding="utf-8") == "UNTOUCHED"
        assert sorted(p.name for p in outside_dir.iterdir()) == ["sentinel.txt"]
