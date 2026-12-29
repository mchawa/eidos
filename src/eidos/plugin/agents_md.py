"""Root AGENTS.md and conditional CLAUDE.md managed-block onboarding projection (CMP-AGENT-ONBOARDING)."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

from eidos.core.workspace import assets as _ws_assets
from eidos.core.workspace.project import (
    _has_eidos_markers,
    _safe_resolve_or_none,
    discover_nested_subproject_roots,
    find_git_root,
)
from eidos.plugin.managed_block import (
    BlockResult,
    BlockStatus,
    _mask_fenced_code_blocks,
    is_managed_block_opted_out,
    read_managed_block,
    upsert_managed_block,
)
from eidos.plugin.version import resolve_plugin_root

AGENTS_MD_FILENAME = "AGENTS.md"
CLAUDE_MD_FILENAME = "CLAUDE.md"
AGENTS_MD_BLOCK = "agents-md"
CLAUDE_IMPORT_BLOCK = "claude-import"
AGENTS_MD_TEMPLATE_REL = Path("agents-md.md")

_CLAUDE_AGENTS_IMPORT_RE = re.compile(r"(?m)^ {0,3}@(?:\./)?AGENTS\.md[ \t]*$")


def locate_plugin_assets() -> Path:
    """Locate the bundled ``assets/onboarding`` directory containing ``VERSION`` and ``agents-md.md``."""
    return _ws_assets.get_onboarding_assets_dir()


def _load_agents_md_template(source_dir: Path | None = None) -> str | None:
    """Load the canonical root AGENTS.md managed-block template (None if absent or unreadable)."""
    try:
        base_dir = source_dir if source_dir is not None else locate_plugin_assets()
        return (base_dir / AGENTS_MD_TEMPLATE_REL).read_text(encoding="utf-8")
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return None


def discover_monorepo_subproject_eidos_paths(root: Path) -> list[str]:
    """Return sorted root-relative POSIX ``eidos/`` paths when ``root`` is a monorepo with nested sub-projects."""
    root_res = root.resolve()
    nested = discover_nested_subproject_roots(root_res, recursive=True)
    if not nested:
        return []
    paths: list[str] = []
    if _has_eidos_markers(root_res / "eidos"):
        paths.append("eidos")
    for sub_root in nested:
        with contextlib.suppress(ValueError):
            rel = sub_root.resolve().relative_to(root_res).as_posix().strip("/")
            if rel:
                paths.append(f"{rel}/eidos")
    return paths


def render_agents_md_block(template: str, subprojects: list[str] | None = None) -> str:
    """Render the target-free root AGENTS.md block body, embedding any discovered monorepo sub-project paths."""
    sub_note = f" Sub-projects: {', '.join(f'`{p}`' for p in subprojects)}." if subprojects else ""
    return template.replace("{{subprojects_note}}", sub_note)


def project_agents_md_block(
    root: Path,
    *,
    source_dir: Path | None = None,
    force: bool = False,
) -> BlockResult | None:
    """Upsert the canonical target-free ``agents-md`` managed block into the repository's root ``AGENTS.md``."""
    template = _load_agents_md_template(source_dir)
    if template is None:
        return None
    agents_md = root / AGENTS_MD_FILENAME
    if not agents_md.is_symlink() and agents_md.is_dir():
        return BlockResult(
            BlockStatus.SKIPPED,
            agents_md,
            detail=f"{AGENTS_MD_FILENAME} is a directory; refusing to overwrite it",
        )
    subprojects = discover_monorepo_subproject_eidos_paths(root)
    rendered = render_agents_md_block(template, subprojects=subprojects)
    try:
        return upsert_managed_block(
            agents_md,
            AGENTS_MD_BLOCK,
            rendered,
            keep_target=lambda _t, _d: False,
            force=force,
            root=root,
        )
    except FileExistsError as exc:
        return BlockResult(BlockStatus.SKIPPED, agents_md, detail=str(exc))
    except IsADirectoryError:
        return BlockResult(
            BlockStatus.SKIPPED,
            agents_md,
            detail=f"{AGENTS_MD_FILENAME} is a directory; refusing to overwrite it",
        )
    except UnicodeDecodeError as exc:
        return BlockResult(
            BlockStatus.MALFORMED,
            agents_md,
            detail=f"{AGENTS_MD_FILENAME} is not valid UTF-8 ({exc})",
        )


def should_project_claude_import(root: Path) -> bool:
    """Return True strictly when the repository already uses Claude Code (``CLAUDE.md`` or ``.claude/`` present)."""
    return (root / CLAUDE_MD_FILENAME).exists() or (root / ".claude").is_dir()


def project_claude_import_block(root: Path, *, force: bool = False) -> BlockResult | None:
    """Upsert a one-line ``@AGENTS.md`` import block into root ``CLAUDE.md`` (skipped if already imported)."""
    claude_md = root / CLAUDE_MD_FILENAME
    if claude_md.is_symlink():
        resolved_claude = _safe_resolve_or_none(claude_md)
        resolved_agents = _safe_resolve_or_none(root / AGENTS_MD_FILENAME)
        if resolved_claude is not None and resolved_agents is not None and resolved_claude == resolved_agents:
            return None
        return BlockResult(
            BlockStatus.SKIPPED,
            claude_md,
            detail="CLAUDE.md is a symlink; refusing to write through it",
        )
    if claude_md.is_dir():
        return BlockResult(
            BlockStatus.SKIPPED,
            claude_md,
            detail=f"{CLAUDE_MD_FILENAME} is a directory; refusing to overwrite it",
        )
    if claude_md.is_file():
        if is_managed_block_opted_out(claude_md, CLAUDE_IMPORT_BLOCK):
            return BlockResult(
                BlockStatus.OPTED_OUT,
                claude_md,
                detail=f"opted out via <!-- eidos:{CLAUDE_IMPORT_BLOCK} off -->",
            )
        text = claude_md.read_text(encoding="utf-8", errors="replace")
        try:
            existing_block = read_managed_block(claude_md, CLAUDE_IMPORT_BLOCK)
        except UnicodeDecodeError as exc:
            return BlockResult(
                BlockStatus.MALFORMED,
                claude_md,
                detail=f"{CLAUDE_MD_FILENAME} is not valid UTF-8 ({exc})",
            )
        except ValueError as exc:
            return BlockResult(BlockStatus.MALFORMED, claude_md, detail=str(exc))
        if existing_block is None and _CLAUDE_AGENTS_IMPORT_RE.search(_mask_fenced_code_blocks(text.lstrip("\ufeff"))):
            return None
    try:
        return upsert_managed_block(
            claude_md,
            CLAUDE_IMPORT_BLOCK,
            "@AGENTS.md\n",
            keep_target=lambda _t, _d: False,
            force=force,
            root=root,
        )
    except FileExistsError as exc:
        return BlockResult(BlockStatus.SKIPPED, claude_md, detail=str(exc))
    except IsADirectoryError:
        return BlockResult(
            BlockStatus.SKIPPED,
            claude_md,
            detail=f"{CLAUDE_MD_FILENAME} is a directory; refusing to overwrite it",
        )
    except UnicodeDecodeError as exc:
        return BlockResult(
            BlockStatus.MALFORMED,
            claude_md,
            detail=f"{CLAUDE_MD_FILENAME} is not valid UTF-8 ({exc})",
        )


def refresh_agents_md_subprojects(project_dir: Path) -> BlockResult | None:
    """Non-destructively refresh an existing root ``AGENTS.md`` managed block's monorepo sub-project listing."""
    root = find_git_root(project_dir.resolve())
    if root is None:
        return None
    agents_md = root / AGENTS_MD_FILENAME
    if not agents_md.is_file() or agents_md.is_symlink():
        return None
    try:
        existing = read_managed_block(agents_md, AGENTS_MD_BLOCK)
    except (ValueError, OSError):
        return None
    if existing is None:
        return None
    template = _load_agents_md_template()
    if template is None:
        return None
    subprojects = discover_monorepo_subproject_eidos_paths(root)
    rendered = render_agents_md_block(template, subprojects=subprojects)
    try:
        return upsert_managed_block(
            agents_md,
            AGENTS_MD_BLOCK,
            rendered,
            keep_target=lambda _t, _d: False,
            force=False,
            root=root,
        )
    except (FileExistsError, OSError):
        return None


__all__ = [
    "AGENTS_MD_BLOCK",
    "AGENTS_MD_FILENAME",
    "AGENTS_MD_TEMPLATE_REL",
    "CLAUDE_IMPORT_BLOCK",
    "CLAUDE_MD_FILENAME",
    "discover_monorepo_subproject_eidos_paths",
    "locate_plugin_assets",
    "project_agents_md_block",
    "project_claude_import_block",
    "refresh_agents_md_subprojects",
    "render_agents_md_block",
    "resolve_plugin_root",
    "should_project_claude_import",
]
