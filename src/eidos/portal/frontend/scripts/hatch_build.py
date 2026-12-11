"""Hatch custom build hook for Eidos Living Web Portal assets (DLT-2026-050).

Ensures ``assets/portal/bundle.html.gz`` and ``assets/portal/favicon.svg`` are synchronized
from ``portal/frontend/dist/index.html`` whenever a frontend build artifact is present,
and verifies packaged portal assets exist prior to building sdist or wheel distributions.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from hatchling.builders.hooks.plugin.interface import BuildHookInterface
except ModuleNotFoundError:  # pragma: no cover - fallback when hatchling is absent outside PEP 517 build env

    class BuildHookInterface:  # type: ignore[no-redef]
        root: str = "."


class PortalAssetsBuildHook(BuildHookInterface):
    """Synchronize or verify pre-compiled Web Portal assets during package build."""

    PLUGIN_NAME = "portal-assets"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        root = Path(self.root)
        candidate_frontend = root / "src" / "eidos" / "portal" / "frontend"
        frontend_dir = candidate_frontend if candidate_frontend.is_dir() else Path(__file__).resolve().parent.parent
        dist_index = frontend_dir / "dist" / "index.html"
        src_favicon = frontend_dir / "public" / "favicon.svg"
        build_script = frontend_dir / "scripts" / "build_assets.py"
        assets_dir = root / "assets" / "portal"
        bundle_gz = assets_dir / "bundle.html.gz"
        favicon_svg = assets_dir / "favicon.svg"

        def _sync_assets(favicon_src: Path) -> None:
            subprocess.run(
                [
                    sys.executable,
                    str(build_script),
                    "--dist",
                    str(dist_index),
                    "--favicon",
                    str(favicon_src),
                    "--assets-dir",
                    str(assets_dir),
                ],
                cwd=str(root),
                check=True,
            )

        effective_favicon = src_favicon if src_favicon.is_file() else (favicon_svg if favicon_svg.is_file() else None)
        should_sync_from_dist = (
            dist_index.is_file()
            and effective_favicon is not None
            and build_script.is_file()
            and (
                not bundle_gz.is_file()
                or not favicon_svg.is_file()
                or dist_index.stat().st_mtime >= bundle_gz.stat().st_mtime
            )
        )
        if should_sync_from_dist and effective_favicon is not None:
            _sync_assets(effective_favicon)
        elif not bundle_gz.is_file() or not favicon_svg.is_file():
            pnpm_bin = shutil.which("pnpm")
            if pnpm_bin:
                subprocess.run(
                    [pnpm_bin, "build"],
                    cwd=str(frontend_dir),
                    check=True,
                )
                post_favicon = (
                    src_favicon if src_favicon.is_file() else (favicon_svg if favicon_svg.is_file() else None)
                )
                if dist_index.is_file() and post_favicon is not None and build_script.is_file():
                    _sync_assets(post_favicon)

        if not bundle_gz.is_file() or not favicon_svg.is_file():
            raise RuntimeError(
                f"Portal bundle assets missing in {root / 'assets' / 'portal'}. "
                f"Run 'pnpm build:assets' in {frontend_dir} first."
            )
