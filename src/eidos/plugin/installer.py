"""Project-scoped installer and uninstaller for Eidos Agent Skills across AI coding harnesses."""

from __future__ import annotations

import contextlib
import enum
import hashlib
import re
import tempfile
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from eidos.core.spec.parser import split_yaml_inline_comment
from eidos.core.workspace.assets import get_plugin_reference_dir
from eidos.core.workspace.project import _safe_resolve_or_none, atomic_write_bytes, check_not_symlink
from eidos.core.workspace.safe_fs import safe_mkdir, safe_rmtree, safe_unlink, safe_write_bytes
from eidos.plugin.managed_block import (
    BlockResult,
    BlockStatus,
    _mask_fenced_code_blocks,
    content_hash,
    is_managed_block_opted_out,
    read_managed_block,
    remove_managed_block,
    upsert_managed_block,
)
from eidos.plugin.skills_lock import (
    EIDOS_SKILL_NAME,
    NATIVE_CUSTOM_SKILLS_DIRS,
    SKILLS_LOCK_FILENAME,
    _check_not_symlink,
    normalize_plugin_target,
    read_installed_skill_version,
    remove_skills_lock_entry,
    run_external_skills_add,
    run_external_skills_remove,
    upsert_skills_lock_entry,
)
from eidos.plugin.version import (
    _has_symlink_segment,
    _is_canonical_skill_symlink_path,
    get_bundled_plugin_version,
    get_installed_plugin_version,
    resolve_plugin_root,
)


class PluginInstallTarget(enum.StrEnum):
    # Every target projects the shared Eidos block into the root AGENTS.md (DEC-PLUGIN-AGENTS-MD-MANAGED-BLOCK).
    # Universal `.agents/skills` targets:
    ANTIGRAVITY = "antigravity"
    CURSOR = "cursor"
    CLINE = "cline"
    OPEN_CODE = "open-code"
    CODEX = "codex"
    COPILOT = "copilot"
    AMP = "amp"
    GEMINI_CLI = "gemini-cli"
    ZED = "zed"
    WARP = "warp"
    # Custom skill directory targets (symlinked to `.agents/skills/eidos` by default, or copied with `--copy`):
    CLAUDE = "claude"
    AIDER = "aider"
    KILOCODE = "kilocode"
    WINDSURF = "windsurf"
    ROO = "roo"
    GOOSE = "goose"
    CONTINUE = "continue"
    KIRO_CLI = "kiro-cli"
    JUNIE = "junie"
    TRAE = "trae"
    AUGMENT = "augment"
    DEVIN = "devin"
    OPENHANDS = "openhands"
    QWEN_CODE = "qwen-code"


@dataclass
class InstallResult:
    target: str
    destination: Path
    success: bool
    message: str
    created_files: list[Path] = field(default_factory=list)


@dataclass
class UninstallResult:
    target: str
    destination: Path
    success: bool
    message: str
    removed: bool = True


def locate_plugin_bundle() -> Path:
    """Find the canonical Eidos Agent Skills reference package."""
    try:
        ref_dir = get_plugin_reference_dir()
        if ref_dir.exists() and (ref_dir / "skills").is_dir():
            return ref_dir
    except OSError:
        pass

    local_assets = Path.cwd() / "assets" / "plugin_reference"
    if local_assets.exists() and (local_assets / "skills").is_dir():
        return local_assets

    raise FileNotFoundError("Could not locate Eidos plugin reference in assets or repository.")


ACTIVE_EIDOS_SKILLS: frozenset[str] = frozenset({EIDOS_SKILL_NAME})

SHARED_USER_FILES: frozenset[str] = frozenset({"AGENTS.md", "CLAUDE.md", ".aider.conf.yml", SKILLS_LOCK_FILENAME})

AGENTS_MD_FILENAME = "AGENTS.md"
AGENTS_MD_BLOCK = "agents-md"
CLAUDE_MD_FILENAME = "CLAUDE.md"
CLAUDE_IMPORT_BLOCK = "claude-import"
AGENTS_MD_TEMPLATE_REL = Path("agents-md") / "block.md"
_CLAUDE_AGENTS_IMPORT_RE = re.compile(r"^[ \t]*@(?:\./)?AGENTS\.md[ \t]*\r?$", re.M)
_CANONICAL_SKILL_REL_TARGET = Path("..") / ".." / ".agents" / "skills" / EIDOS_SKILL_NAME


def _compute_sha256(file_path: Path) -> str:
    """Compute hex SHA-256 digest of a file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _can_use_canonical_agents_dir(root: Path) -> bool:
    """Return True when `.agents`, `.agents/skills`, and `.agents/skills/eidos` have no symlinked segments."""
    agents_dir = root / ".agents"
    skills_dir = agents_dir / "skills"
    eidos_dir = skills_dir / EIDOS_SKILL_NAME
    return not (agents_dir.is_symlink() or skills_dir.is_symlink() or eidos_dir.is_symlink())


def _is_canonical_skill_symlink(skill_dir: Path, root: Path) -> bool:
    """Return True strictly when `skill_dir` is a symlink resolving to non-symlink `<root>/.agents/skills/eidos`."""
    return _is_canonical_skill_symlink_path(skill_dir, root, EIDOS_SKILL_NAME)


def _has_nested_skill_symlink(installed_skill_dir: Path, bundled_skill_dir: Path) -> bool:
    """Return True if ``installed_skill_dir`` or any bundled target path under it traverses a symlink."""
    if not installed_skill_dir.exists() and not installed_skill_dir.is_symlink():
        return False
    if installed_skill_dir.is_symlink() or not installed_skill_dir.is_dir():
        return True
    if not bundled_skill_dir.is_dir():
        return False
    for bundled_file in sorted(bundled_skill_dir.rglob("*")):
        if not bundled_file.is_file() or bundled_file.name.startswith("."):
            continue
        rel = bundled_file.relative_to(bundled_skill_dir)
        if _has_symlink_segment(installed_skill_dir, rel):
            return True
    return False


def _has_local_skill_modifications(installed_skill_dir: Path, bundled_skill_dir: Path) -> bool:
    """Return True if any existing file in `installed_skill_dir` differs from `bundled_skill_dir`."""
    if installed_skill_dir.is_symlink() or not installed_skill_dir.is_dir() or not bundled_skill_dir.is_dir():
        return False
    for bundled_file in sorted(bundled_skill_dir.rglob("*")):
        if not bundled_file.is_file() or bundled_file.name.startswith("."):
            continue
        rel = bundled_file.relative_to(bundled_skill_dir)
        if _has_symlink_segment(installed_skill_dir, rel):
            continue
        dest_file = installed_skill_dir / rel
        if (
            dest_file.is_file()
            and not dest_file.is_symlink()
            and _compute_sha256(dest_file) != _compute_sha256(bundled_file)
        ):
            return True
    return False


def _canonical_matches_bundle(canonical_skill_dir: Path, bundled_skill_dir: Path, bundled_version: str) -> bool:
    """Return True if `canonical_skill_dir` matches every file and version in `bundled_skill_dir`."""
    if canonical_skill_dir.is_symlink() or not canonical_skill_dir.is_dir() or not bundled_skill_dir.is_dir():
        return False
    skill_md = canonical_skill_dir / "SKILL.md"
    if skill_md.is_symlink() or read_installed_skill_version(skill_md) != bundled_version:
        return False
    for bundled_file in sorted(bundled_skill_dir.rglob("*")):
        if not bundled_file.is_file() or bundled_file.name.startswith("."):
            continue
        rel = bundled_file.relative_to(bundled_skill_dir)
        dest_file = canonical_skill_dir / rel
        if (
            _has_symlink_segment(canonical_skill_dir, rel)
            or not dest_file.is_file()
            or dest_file.is_symlink()
            or _compute_sha256(dest_file) != _compute_sha256(bundled_file)
        ):
            return False
    return True


def _copy_skills_flat(
    source_dir: Path,
    target_skills_dir: Path,
    force: bool = False,
    skipped_out: list[Path] | None = None,
) -> list[Path]:
    """Copy individual skills from source bundle into target_skills_dir/<skill-name>/."""
    source_skills = source_dir / "skills" if (source_dir / "skills").exists() else source_dir

    _check_not_symlink(target_skills_dir)

    if not source_skills.exists():
        return []

    safe_mkdir(target_skills_dir, error_cls=FileExistsError)

    created: list[Path] = []

    for item in sorted(source_skills.iterdir()):
        if item.is_dir() and not item.name.startswith("."):
            dest_skill_dir = target_skills_dir / item.name
            _check_not_symlink(dest_skill_dir, root=target_skills_dir)
            safe_mkdir(dest_skill_dir, root=target_skills_dir, error_cls=FileExistsError)
            for file_path in sorted(item.rglob("*")):
                if file_path.is_file():
                    rel = file_path.relative_to(item)
                    dest_file = dest_skill_dir / rel
                    _check_not_symlink(dest_file, root=target_skills_dir)
                    if dest_file.exists() and not force:
                        if _compute_sha256(dest_file) == _compute_sha256(file_path):
                            created.append(dest_file)
                        elif skipped_out is not None:
                            skipped_out.append(dest_file)
                        continue
                    safe_write_bytes(
                        dest_file,
                        file_path.read_bytes(),
                        root=target_skills_dir,
                        default_mode=file_path.stat().st_mode & 0o7777,
                        error_cls=FileExistsError,
                    )
                    created.append(dest_file)
    return created


def _install_linked_or_copied_skill(
    root: Path,
    source_dir: Path,
    target_skills_dir: Path,
    *,
    force: bool = False,
    copy: bool = False,
    skipped_out: list[Path] | None = None,
) -> tuple[list[Path], Path]:
    """Install Eidos skill into a custom client skills dir via canonical relative symlink or copy fallback.

    Returns ``(created_files, lock_source_skill_dir)``.
    """
    _check_not_symlink(target_skills_dir, root=root)
    dest_skill_dir = target_skills_dir / EIDOS_SKILL_NAME
    canonical_skills_dir = root / ".agents" / "skills"
    canonical_skill_dir = canonical_skills_dir / EIDOS_SKILL_NAME
    use_canonical_link = (not copy) and _can_use_canonical_agents_dir(root)

    if dest_skill_dir.is_symlink():
        if not _is_canonical_skill_symlink(dest_skill_dir, root):
            raise FileExistsError(
                f"Destination path '{dest_skill_dir}' is a symlink; refusing to write through symlink."
            )
        if copy:
            safe_unlink(dest_skill_dir, root=root, missing_ok=False, allow_symlink=True, error_cls=FileExistsError)
            if not force and canonical_skill_dir.is_dir():
                safe_mkdir(dest_skill_dir, root=root, error_cls=FileExistsError)
                for existing_file in sorted(canonical_skill_dir.rglob("*")):
                    if existing_file.is_symlink() or not existing_file.is_file():
                        continue
                    rel = existing_file.relative_to(canonical_skill_dir)
                    if _has_symlink_segment(canonical_skill_dir, rel):
                        continue
                    copied_dest = dest_skill_dir / rel
                    safe_write_bytes(
                        copied_dest,
                        existing_file.read_bytes(),
                        root=root,
                        default_mode=existing_file.stat().st_mode & 0o7777,
                        error_cls=FileExistsError,
                    )
            created = _copy_skills_flat(source_dir, target_skills_dir, force=force, skipped_out=skipped_out)
            remaining_targets, agents_authoritative = _read_agents_md_state(root)
            if (
                agents_authoritative
                and not _canonical_agents_skill_still_referenced(root, remaining_targets)
                and _can_use_canonical_agents_dir(root)
                and canonical_skill_dir.is_dir()
            ):
                with contextlib.suppress(OSError):
                    safe_rmtree(canonical_skill_dir, root=root, missing_ok=True, error_cls=ValueError)
                _prune_empty_dirs_list(root, (".agents/skills", ".agents"))
            return created, dest_skill_dir
        canonical_created = _copy_skills_flat(source_dir, canonical_skills_dir, force=force, skipped_out=skipped_out)
        return [dest_skill_dir, *canonical_created], canonical_skill_dir

    if dest_skill_dir.exists():
        if not force:
            created = _copy_skills_flat(source_dir, target_skills_dir, force=False, skipped_out=skipped_out)
            canonical_skill_md = canonical_skill_dir / "SKILL.md"
            use_canonical_lock = (
                use_canonical_link
                and canonical_skill_md.is_file()
                and not canonical_skill_md.is_symlink()
                and not _has_symlink_segment(canonical_skill_dir, Path("SKILL.md"))
            )
            lock_dir = canonical_skill_dir if use_canonical_lock else dest_skill_dir
            return created, lock_dir
        if use_canonical_link:
            canonical_created = _copy_skills_flat(source_dir, canonical_skills_dir, force=True, skipped_out=skipped_out)
            safe_rmtree(dest_skill_dir, root=root, missing_ok=True, error_cls=FileExistsError)
            try:
                dest_skill_dir.symlink_to(_CANONICAL_SKILL_REL_TARGET, target_is_directory=True)
                return [dest_skill_dir, *canonical_created], canonical_skill_dir
            except OSError:
                created = _copy_skills_flat(source_dir, target_skills_dir, force=True, skipped_out=skipped_out)
                return created, dest_skill_dir
        created = _copy_skills_flat(source_dir, target_skills_dir, force=True, skipped_out=skipped_out)
        return created, dest_skill_dir

    if use_canonical_link:
        canonical_created = _copy_skills_flat(source_dir, canonical_skills_dir, force=force, skipped_out=skipped_out)
        safe_mkdir(target_skills_dir, root=root, error_cls=FileExistsError)
        try:
            dest_skill_dir.symlink_to(_CANONICAL_SKILL_REL_TARGET, target_is_directory=True)
            return [dest_skill_dir, *canonical_created], canonical_skill_dir
        except OSError:
            created = _copy_skills_flat(source_dir, target_skills_dir, force=force, skipped_out=skipped_out)
            return created, dest_skill_dir

    created = _copy_skills_flat(source_dir, target_skills_dir, force=force, skipped_out=skipped_out)
    return created, dest_skill_dir


_TOP_READ_KEY_RE = re.compile(r"^read[ \t]*:(?P<rest>.*)$")
_LIST_ITEM_RE = re.compile(r"^(?P<indent>[ \t]*)-[ \t]*(?P<item>.*)$")
_TOP_KEY_LINE_RE = re.compile(r"^[^\s#-][^:]*:")


def _split_yaml_value_and_comment(raw: str) -> tuple[str, str]:
    """Split a single-line YAML scalar/flow value into ``(value_part, inline_comment_with_leading_ws)``."""
    val_part, comment_part = split_yaml_inline_comment(raw)
    return val_part.strip(), comment_part


def _unquote_yaml_scalar(val: str) -> str:
    """Strip matching surrounding single or double YAML quotes from a scalar token."""
    cleaned = val.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        inner = cleaned[1:-1]
        return inner.replace("''", "'") if cleaned[0] == "'" else inner
    return cleaned


def _split_yaml_flow_items(inner: str) -> list[str]:
    """Split items inside a YAML flow sequence ``[...]`` respecting scalar-start quotes and nested brackets."""
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    depth = 0
    at_scalar_start = True
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote is not None:
            buf.append(ch)
            if quote == "'" and ch == "'" and i + 1 < n and inner[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            if quote == '"' and ch == "\\" and i + 1 < n:
                buf.append(inner[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"') and at_scalar_start:
            quote = ch
            at_scalar_start = False
            buf.append(ch)
        elif ch == "[":
            depth += 1
            at_scalar_start = True
            buf.append(ch)
        elif ch == "]" and depth > 0:
            depth -= 1
            at_scalar_start = False
            buf.append(ch)
        elif ch == ",":
            if depth == 0:
                tok = "".join(buf).strip()
                if tok:
                    items.append(tok)
                buf = []
            else:
                buf.append(ch)
            at_scalar_start = True
        else:
            if not ch.isspace():
                at_scalar_start = False
            buf.append(ch)
        i += 1
    tail_tok = "".join(buf).strip()
    if tail_tok:
        items.append(tail_tok)
    return items


def _scan_yaml_flow_sequence(
    lines: list[str],
    flow_start: int,
    col_start: int,
) -> tuple[int, list[str], str, list[str], str] | None:
    """Scan a single- or multi-line YAML flow sequence starting at ``lines[flow_start][col_start] == '['``."""
    inner_chunks: list[str] = []
    open_comment = ""
    interior_comments: list[str] = []
    depth = 0
    quote: str | None = None
    at_scalar_start = True
    for cur in range(flow_start, len(lines)):
        raw_line = lines[cur].rstrip("\r\n")
        seg = raw_line[col_start:] if cur == flow_start else raw_line
        if cur > flow_start and quote is None and seg.strip().startswith("#"):
            interior_comments.append(seg)
            continue
        i = 0
        n = len(seg)
        while i < n:
            ch = seg[i]
            if quote is not None:
                inner_chunks.append(ch)
                if quote == "'" and ch == "'" and i + 1 < n and seg[i + 1] == "'":
                    inner_chunks.append("'")
                    i += 2
                    continue
                if quote == '"' and ch == "\\" and i + 1 < n:
                    inner_chunks.append(seg[i + 1])
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch == "#" and (i == 0 or seg[i - 1] in (" ", "\t")):
                comment_slice = seg[i:].rstrip()
                if cur == flow_start and not "".join(inner_chunks).strip():
                    open_comment = f" {comment_slice}"
                else:
                    lead_ws = seg[: len(seg) - len(seg.lstrip(" \t"))] if cur > flow_start else "  "
                    interior_comments.append(f"{lead_ws or '  '}{comment_slice}")
                break
            if ch in ("'", '"') and at_scalar_start:
                quote = ch
                at_scalar_start = False
                inner_chunks.append(ch)
            elif ch == "[":
                if depth > 0:
                    inner_chunks.append(ch)
                at_scalar_start = True
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    after = seg[i + 1 :]
                    after_stripped = after.strip()
                    if after_stripped and not after_stripped.startswith("#"):
                        return None
                    return cur, _split_yaml_flow_items("".join(inner_chunks)), open_comment, interior_comments, after
                inner_chunks.append(ch)
                at_scalar_start = False
            elif ch == ",":
                inner_chunks.append(ch)
                at_scalar_start = True
            else:
                if not ch.isspace():
                    at_scalar_start = False
                inner_chunks.append(ch)
            i += 1
        if depth > 0:
            inner_chunks.append(" ")
    return None


@dataclass(frozen=True)
class _AiderFlowSeq:
    start_idx: int
    end_idx: int
    indent: str
    tokens: list[str]
    open_comment: str
    interior_comments: list[str]
    trailing_comment: str


def _parse_aider_read_section(
    lines: list[str],
) -> tuple[int, str, str, list[tuple[int, str, str]], _AiderFlowSeq | None] | None:
    """Locate the top-level ``read:`` entry (scalar, block sequence, or single/multi-line flow sequence)."""
    for idx, line in enumerate(lines):
        raw_line = line.rstrip("\r\n")
        m_read = _TOP_READ_KEY_RE.match(raw_line)
        if not m_read:
            continue
        rest = m_read.group("rest")
        val_str, inline_comment = _split_yaml_value_and_comment(rest)
        if val_str.startswith("["):
            col_start = len(raw_line) - len(rest) + rest.find("[")
            scanned = _scan_yaml_flow_sequence(lines, idx, col_start)
            if scanned is not None:
                end_idx, tokens, open_comment, interior_comments, trailing = scanned
                return (
                    idx,
                    val_str,
                    inline_comment,
                    [],
                    _AiderFlowSeq(idx, end_idx, "", tokens, open_comment, interior_comments, trailing),
                )
            return idx, val_str, inline_comment, [], None
        if val_str and val_str not in ("null", "~"):
            return idx, val_str, inline_comment, [], None
        item_positions: list[tuple[int, str, str]] = []
        scan_idx = idx + 1
        while scan_idx < len(lines):
            s_line = lines[scan_idx].rstrip("\r\n")
            s_trim = s_line.strip()
            if not s_trim or s_trim.startswith("#"):
                scan_idx += 1
                continue
            if not item_positions and s_line.startswith((" ", "\t")) and s_trim.startswith("["):
                indent = s_line[: len(s_line) - len(s_line.lstrip(" \t"))]
                scanned = _scan_yaml_flow_sequence(lines, scan_idx, len(indent))
                if scanned is not None:
                    end_idx, tokens, open_comment, interior_comments, trailing = scanned
                    return (
                        idx,
                        val_str,
                        inline_comment,
                        [],
                        _AiderFlowSeq(scan_idx, end_idx, indent, tokens, open_comment, interior_comments, trailing),
                    )
                break
            m_item = _LIST_ITEM_RE.match(s_line)
            if m_item:
                item_val, _ = _split_yaml_value_and_comment(m_item.group("item"))
                item_positions.append((scan_idx, m_item.group("indent"), _unquote_yaml_scalar(item_val)))
                scan_idx += 1
                continue
            if _TOP_KEY_LINE_RE.match(s_line) or not s_line.startswith((" ", "\t")):
                break
            scan_idx += 1
        return idx, val_str, inline_comment, item_positions, None
    return None


def _render_aider_flow_replacement(
    idx: int,
    flow: _AiderFlowSeq,
    tokens: list[str],
    nl: str,
) -> tuple[int, int, list[str]]:
    """Render replacement lines ``(slice_start, slice_end_excl, new_lines)`` for an Aider flow sequence."""
    if flow.start_idx == idx and flow.end_idx == idx:
        return idx, idx + 1, [f"read: [{', '.join(tokens)}]{flow.trailing_comment}{nl}"]
    if flow.start_idx > idx and flow.end_idx == flow.start_idx:
        return flow.start_idx, flow.end_idx + 1, [f"{flow.indent}[{', '.join(tokens)}]{flow.trailing_comment}{nl}"]
    item_indent = f"{flow.indent}  " if flow.start_idx > idx else "  "
    open_line = f"{flow.indent}[{flow.open_comment}{nl}" if flow.start_idx > idx else f"read: [{flow.open_comment}{nl}"
    out = [open_line]
    for comment_line in flow.interior_comments:
        out.append(f"{comment_line}{nl}")
    for pos, tok in enumerate(tokens):
        comma = "," if pos < len(tokens) - 1 else ""
        out.append(f"{item_indent}{tok}{comma}{nl}")
    close_indent = flow.indent if flow.start_idx > idx else "  "
    out.append(f"{close_indent}]{flow.trailing_comment}{nl}")
    return flow.start_idx, flow.end_idx + 1, out


def _update_project_aider_conf(file_path: Path, conventions_path: str = AGENTS_MD_FILENAME) -> Path:
    """Ensure `conventions_path` is listed under `read:` in `.aider.conf.yml` while preserving all YAML `#` comments."""
    _check_not_symlink(file_path)
    text = file_path.read_text(encoding="utf-8") if file_path.exists() else ""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    body = text[1:] if bom else text
    nl = "\r\n" if "\r\n" in body else "\n"

    if not body.strip():
        atomic_write_bytes(
            file_path,
            f"{bom}read:{nl}  - {conventions_path}{nl}".encode(),
            root=file_path.parent,
            error_cls=FileExistsError,
        )
        return file_path

    lines = body.splitlines(keepends=True)
    parsed = _parse_aider_read_section(lines)
    if parsed is not None:
        idx, val_str, inline_comment, item_positions, flow = parsed
        if flow is not None:
            if conventions_path in [_unquote_yaml_scalar(tok) for tok in flow.tokens]:
                return file_path
            s_start, s_end, repl = _render_aider_flow_replacement(idx, flow, [*flow.tokens, conventions_path], nl)
            lines[s_start:s_end] = repl
            atomic_write_bytes(
                file_path,
                (bom + "".join(lines)).encode("utf-8"),
                root=file_path.parent,
                error_cls=FileExistsError,
            )
            return file_path

        if val_str and val_str not in ("null", "~"):
            if _unquote_yaml_scalar(val_str) == conventions_path:
                return file_path
            lines[idx : idx + 1] = [
                f"read:{inline_comment}{nl}",
                f"  - {val_str}{nl}",
                f"  - {conventions_path}{nl}",
            ]
            atomic_write_bytes(
                file_path,
                (bom + "".join(lines)).encode("utf-8"),
                root=file_path.parent,
                error_cls=FileExistsError,
            )
            return file_path

        if any(item_scalar == conventions_path for _, _, item_scalar in item_positions):
            return file_path
        if item_positions:
            last_pos, last_indent, _ = item_positions[-1]
            if not lines[last_pos].endswith(("\n", "\r\n")):
                lines[last_pos] += nl
            lines.insert(last_pos + 1, f"{last_indent}- {conventions_path}{nl}")
        else:
            lines[idx] = f"read:{inline_comment}{nl}"
            lines.insert(idx + 1, f"  - {conventions_path}{nl}")
        atomic_write_bytes(
            file_path,
            (bom + "".join(lines)).encode("utf-8"),
            root=file_path.parent,
            error_cls=FileExistsError,
        )
        return file_path

    prefix = body if body.endswith(("\n", "\r\n")) else body + nl
    atomic_write_bytes(
        file_path,
        f"{bom}{prefix}read:{nl}  - {conventions_path}{nl}".encode(),
        root=file_path.parent,
        error_cls=FileExistsError,
    )
    return file_path


def _remove_project_aider_conf(file_path: Path, conventions_path: str = AGENTS_MD_FILENAME) -> bool:
    """Remove `conventions_path` from `read:` in `.aider.conf.yml` while preserving user `#` comments and keys."""
    check_not_symlink(file_path, stop_at=file_path.parent, error_cls=FileExistsError)
    if not file_path.exists():
        return False
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError:
        return False

    bom = "\ufeff" if text.startswith("\ufeff") else ""
    body = text[1:] if bom else text
    nl = "\r\n" if "\r\n" in body else "\n"
    lines = body.splitlines(keepends=True)
    parsed = _parse_aider_read_section(lines)
    if parsed is None:
        return False

    idx, val_str, inline_comment, item_positions, flow = parsed
    if flow is not None:
        kept_tokens = [tok for tok in flow.tokens if _unquote_yaml_scalar(tok) != conventions_path]
        if len(kept_tokens) == len(flow.tokens):
            return False
        if kept_tokens:
            s_start, s_end, repl = _render_aider_flow_replacement(idx, flow, kept_tokens, nl)
            lines[s_start:s_end] = repl
        else:
            preserved_comments: list[str] = []
            if flow.start_idx > idx and inline_comment.strip():
                preserved_comments.append(f"{inline_comment.lstrip()}{nl}")
            for between_line in lines[idx + 1 : flow.start_idx]:
                if between_line.strip().startswith("#"):
                    preserved_comments.append(
                        between_line if between_line.endswith(("\n", "\r\n")) else between_line + nl
                    )
            if flow.open_comment.strip():
                preserved_comments.append(f"{flow.open_comment.lstrip()}{nl}")
            for c_line in flow.interior_comments:
                preserved_comments.append(f"{c_line.lstrip()}{nl}")
            if flow.trailing_comment.strip():
                preserved_comments.append(f"{flow.trailing_comment.lstrip()}{nl}")
            lines[idx : flow.end_idx + 1] = preserved_comments
    elif val_str and val_str not in ("null", "~"):
        if _unquote_yaml_scalar(val_str) != conventions_path:
            return False
        if inline_comment.strip():
            lines[idx] = f"{inline_comment.lstrip()}{nl}"
        else:
            del lines[idx]
    else:
        remove_indices = [pos for pos, _indent, scalar in item_positions if scalar == conventions_path]
        if not remove_indices:
            return False
        remaining_count = len(item_positions) - len(remove_indices)
        for pos in reversed(remove_indices):
            del lines[pos]
        if remaining_count == 0:
            if inline_comment.strip():
                lines[idx] = f"{inline_comment.lstrip()}{nl}"
            else:
                del lines[idx]

    new_text = "".join(lines)
    if not new_text.strip():
        safe_unlink(file_path, root=file_path.parent, missing_ok=False, error_cls=FileExistsError)
    else:
        atomic_write_bytes(
            file_path, (bom + new_text).encode("utf-8"), root=file_path.parent, error_cls=FileExistsError
        )
    return True


def _prune_empty_dirs_list(root: Path, rel_dirs: tuple[str, ...]) -> None:
    """Prune empty directories in order if they exist without traversing any symlinked segment."""
    root_res = _safe_resolve_or_none(root)
    for rel in rel_dirs:
        if _has_symlink_segment(root, rel):
            continue
        d = root / rel
        if not d.exists() or d.is_symlink() or not d.is_dir():
            continue
        d_res = _safe_resolve_or_none(d)
        if root_res is not None and (d_res is None or not d_res.is_relative_to(root_res) or d_res == root_res):
            continue
        if not any(d.iterdir()):
            with contextlib.suppress(OSError):
                d.rmdir()


def _read_agents_md_state(root: Path) -> tuple[dict[str, str], bool]:
    """Return ``(targets, authoritative)`` from root ``AGENTS.md``.

    ``authoritative`` is True strictly when root ``AGENTS.md`` is a regular file containing an active,
    unmodified ``agents-md`` managed block (neither opted out nor hand-edited), so an empty remaining
    target map proves no canonical target remains. When ``AGENTS.md`` is absent, opted out, hand-edited
    (``MODIFIED``), malformed, a symlink, or lacks the managed block, ``authoritative`` is False so
    custom-target operations never assume ``.agents/skills/eidos`` is unowned.
    """
    agents_md = root / AGENTS_MD_FILENAME
    if not agents_md.is_file() or agents_md.is_symlink():
        return {}, False
    if is_managed_block_opted_out(agents_md, AGENTS_MD_BLOCK):
        return {}, False
    try:
        block = read_managed_block(agents_md, AGENTS_MD_BLOCK)
    except (ValueError, OSError, UnicodeDecodeError):
        return {}, False
    if block is None:
        return {}, False
    authoritative = block.sha is not None and block.sha == content_hash(block.inner)
    return dict(block.targets), authoritative


def _read_agents_md_targets(root: Path) -> dict[str, str]:
    """Return the recorded `{target: skills_dir}` map from root `AGENTS.md` (empty if absent/malformed)."""
    targets, _authoritative = _read_agents_md_state(root)
    return targets


def _all_known_custom_skill_dirs() -> tuple[str, ...]:
    """Return all native custom client skills directories (e.g. `.claude/skills`, `.windsurf/skills`)."""
    return tuple(dict.fromkeys(NATIVE_CUSTOM_SKILLS_DIRS.values()))


def _canonical_agents_skill_still_referenced(root: Path, remaining_targets: dict[str, str]) -> bool:
    """Return True if any remaining Eidos target or active internal symlink still relies on `.agents/skills/eidos`."""
    if any(skills_dir == ".agents/skills" for skills_dir in remaining_targets.values()):
        return True
    for skills_rel in _all_known_custom_skill_dirs():
        if _has_symlink_segment(root, skills_rel):
            continue
        link_cand = root / skills_rel / EIDOS_SKILL_NAME
        if _is_canonical_skill_symlink(link_cand, root):
            return True
    return False


def _any_eidos_skill_installed(root: Path, remaining_targets: dict[str, str]) -> bool:
    """Return True if any Eidos skill installation remains on disk or in root `AGENTS.md`."""
    if remaining_targets:
        return True
    root_res = _safe_resolve_or_none(root)
    for skills_rel in (".agents/skills", *_all_known_custom_skill_dirs()):
        if _has_symlink_segment(root, skills_rel):
            continue
        skill_dir = root / skills_rel / EIDOS_SKILL_NAME
        if skills_rel == ".agents/skills":
            if skill_dir.is_symlink():
                continue
        elif skill_dir.is_symlink() and not _is_canonical_skill_symlink(skill_dir, root):
            continue
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            continue
        if root_res is not None:
            md_res = _safe_resolve_or_none(skill_md)
            if md_res is None or not md_res.is_relative_to(root_res):
                continue
        return True
    return False


# ---------------------------------------------------------------------------
# Canonical AGENTS.md managed block (DEC-PLUGIN-AGENTS-MD-MANAGED-BLOCK)
# ---------------------------------------------------------------------------


def _load_agents_md_template(source_dir: Path) -> str | None:
    """Load the canonical AGENTS.md block template bundled with the plugin reference (None if absent)."""
    template = source_dir / AGENTS_MD_TEMPLATE_REL
    try:
        return template.read_text(encoding="utf-8")
    except OSError:
        return None


def discover_monorepo_subproject_eidos_paths(root: Path) -> list[str]:
    """Return sorted root-relative POSIX `eidos/` paths when ``root`` is a monorepo with nested sub-projects, else []."""
    from eidos.core.workspace.project import _has_eidos_markers, discover_nested_subproject_roots

    root_res = root.resolve()
    nested = discover_nested_subproject_roots(root_res)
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


def render_agents_md_block(
    template: str,
    targets: dict[str, str],
    subprojects: list[str] | None = None,
) -> str:
    """Render the AGENTS.md block body, listing each unique recorded skill location and any monorepo sub-projects."""
    if targets:
        unique_dirs = dict.fromkeys(skills_dir for _t, skills_dir in sorted(targets.items()))
        locations = "\n".join(f"- `{skills_dir}/{EIDOS_SKILL_NAME}/SKILL.md`" for skills_dir in unique_dirs)
    else:
        locations = "- (no skill locations recorded)"
    sub_note = f" Sub-projects: {', '.join(f'`{p}`' for p in subprojects)}." if subprojects else ""
    return template.replace("{{skill_locations}}", locations).replace("{{subprojects_note}}", sub_note)


def _is_target_still_installed(root: Path, _target_name: str, skills_dir: str) -> bool:
    """Return True if the recorded skills directory still holds an installed `eidos/SKILL.md`."""
    if _has_symlink_segment(root, skills_dir):
        return False
    skill_dir = root / skills_dir / EIDOS_SKILL_NAME
    if skills_dir == ".agents/skills":
        if skill_dir.is_symlink():
            return False
    elif skill_dir.is_symlink() and not _is_canonical_skill_symlink(skill_dir, root):
        return False
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_symlink() or not skill_md.is_file():
        return False
    root_res = _safe_resolve_or_none(root)
    if root_res is not None:
        md_res = _safe_resolve_or_none(skill_md)
        if md_res is None or not md_res.is_relative_to(root_res):
            return False
    return True


def project_agents_md_block(
    root: Path,
    source_dir: Path,
    target_name: str,
    skills_dir: str,
    force: bool = False,
) -> BlockResult | None:
    """Upsert the shared 'agents-md' block into the root AGENTS.md for one install target."""
    template = _load_agents_md_template(source_dir)
    if template is None:
        return None
    agents_md = root / AGENTS_MD_FILENAME
    subprojects = discover_monorepo_subproject_eidos_paths(root)
    try:
        return upsert_managed_block(
            agents_md,
            AGENTS_MD_BLOCK,
            lambda targets: render_agents_md_block(template, dict(targets), subprojects=subprojects),
            target=target_name,
            skills_dir=skills_dir,
            keep_target=lambda t, d: _is_target_still_installed(root, t, d),
            force=force,
            root=root,
        )
    except FileExistsError as exc:  # symlinked AGENTS.md (or parent): never write through it, never abort install
        return BlockResult(BlockStatus.SKIPPED, agents_md, detail=str(exc))


def refresh_agents_md_subprojects(project_dir: Path) -> BlockResult | None:
    """Refresh an existing root AGENTS.md managed block's monorepo sub-project listing (non-destructive, force=False)."""
    from eidos.core.workspace.project import find_git_root

    root = find_git_root(project_dir.resolve())
    if root is None:
        return None
    agents_md = root / AGENTS_MD_FILENAME
    if not agents_md.is_file() or agents_md.is_symlink():
        return None
    try:
        existing = read_managed_block(agents_md, AGENTS_MD_BLOCK)
    except ValueError:
        return None
    if existing is None or not existing.targets:
        return None
    try:
        source_dir = locate_plugin_bundle()
    except FileNotFoundError:
        return None
    template = _load_agents_md_template(source_dir)
    if template is None:
        return None
    subprojects = discover_monorepo_subproject_eidos_paths(root)
    try:
        return upsert_managed_block(
            agents_md,
            AGENTS_MD_BLOCK,
            lambda targets: render_agents_md_block(template, dict(targets), subprojects=subprojects),
            keep_target=lambda t, d: _is_target_still_installed(root, t, d),
            force=False,
            root=root,
        )
    except FileExistsError:
        return None


def prune_agents_md_block(
    root: Path,
    target_name: str,
    *,
    extra_remove_targets: Collection[str] | None = None,
) -> BlockResult | None:
    """Prune `target_name` from the root AGENTS.md block, removing the block (and empty AGENTS.md) when zero targets remain."""
    agents_md = root / AGENTS_MD_FILENAME
    if not agents_md.exists() or agents_md.is_symlink():
        return None
    template: str | None = None
    with contextlib.suppress(FileNotFoundError):
        template = _load_agents_md_template(locate_plugin_bundle())
    subprojects = discover_monorepo_subproject_eidos_paths(root)
    renderer = (
        (lambda targets: render_agents_md_block(template, dict(targets), subprojects=subprojects))
        if template is not None
        else None
    )
    try:
        return remove_managed_block(
            agents_md,
            AGENTS_MD_BLOCK,
            content=renderer,
            remove_target=target_name,
            remove_targets=extra_remove_targets,
            keep_target=lambda t, d: _is_target_still_installed(root, t, d),
            unlink_if_empty=True,
            root=root,
        )
    except FileExistsError as exc:
        return BlockResult(BlockStatus.SKIPPED, agents_md, detail=str(exc))


def project_claude_import_block(root: Path, force: bool = False) -> BlockResult | None:
    """Upsert a one-line '@AGENTS.md' import block into the root CLAUDE.md (skipped if the user already imports it)."""
    claude_md = root / CLAUDE_MD_FILENAME
    if claude_md.is_symlink():
        with contextlib.suppress(OSError):
            if claude_md.resolve() == (root / AGENTS_MD_FILENAME).resolve():
                return None
        return BlockResult(
            BlockStatus.SKIPPED, claude_md, detail="CLAUDE.md is a symlink; refusing to write through it"
        )
    if claude_md.is_file():
        text = claude_md.read_text(encoding="utf-8", errors="replace")
        try:
            existing_block = read_managed_block(claude_md, CLAUDE_IMPORT_BLOCK)
        except ValueError as exc:
            return BlockResult(BlockStatus.MALFORMED, claude_md, detail=str(exc))
        if existing_block is None and _CLAUDE_AGENTS_IMPORT_RE.search(_mask_fenced_code_blocks(text.lstrip("\ufeff"))):
            return None
    try:
        return upsert_managed_block(claude_md, CLAUDE_IMPORT_BLOCK, "@AGENTS.md\n", force=force, root=root)
    except FileExistsError as exc:
        return BlockResult(BlockStatus.SKIPPED, claude_md, detail=str(exc))


def remove_claude_import_block(root: Path) -> BlockResult | None:
    """Remove the Eidos '@AGENTS.md' import block from CLAUDE.md (unlinking CLAUDE.md if empty)."""
    claude_md = root / CLAUDE_MD_FILENAME
    if not claude_md.exists() or claude_md.is_symlink():
        return None
    try:
        return remove_managed_block(claude_md, CLAUDE_IMPORT_BLOCK, unlink_if_empty=True, root=root)
    except FileExistsError as exc:
        return BlockResult(BlockStatus.SKIPPED, claude_md, detail=str(exc))


def _block_warning(label: str, result: BlockResult | None) -> str:
    if result is None or result.status.written or result.status is BlockStatus.OPTED_OUT:
        return ""
    return f" Warning: {label} block not updated ({result.status.value}: {result.detail})."


# ---------------------------------------------------------------------------
# Table-Driven Target Adapter Registry (CMP-PLUGIN-INSTALLER)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TargetAdapter:
    """Declarative table-driven adapter encapsulating target-specific skills installation and uninstallation."""

    target: PluginInstallTarget | str
    name: str
    plugin_subdir: str | None = None
    skills_subdir: str | None = None
    install_destination_subdir: str | None = None
    uninstall_destination_subdir: str | None = None
    install_message: str = ""
    uninstall_removed_message: str = ""
    uninstall_clean_message: str = ""
    prune_dirs: tuple[str, ...] = ()
    post_install_hook: Callable[[Path, Path, bool], list[Path]] | None = None
    extra_uninstall_hook: Callable[[Path], bool] | None = None
    claude_import: bool = False
    use_canonical_link: bool = False
    requires_external_cli: bool = False

    def skills_dir(self) -> str | None:
        """Return the repository-relative directory where this target installs the Eidos skills."""
        if self.skills_subdir is not None:
            return self.skills_subdir
        if self.plugin_subdir is not None:
            return f"{self.plugin_subdir}/skills"
        return None

    def install(
        self,
        root: Path,
        source_dir: Path,
        force: bool = False,
        force_blocks: bool | None = None,
        *,
        copy: bool = False,
        external_used: bool = False,
    ) -> InstallResult:
        """Execute declarative installation pipeline for this target."""
        if self.requires_external_cli and not external_used:
            raise RuntimeError(
                f"Target '{self.name}' is not a built-in Eidos target and requires 'npx-skills' "
                "(uv tool install npx-skills) or Node 'npx' on PATH."
            )

        overwrite_blocks = force if force_blocks is None else force_blocks
        created: list[Path] = []
        skipped: list[Path] = []
        plugin_dir = (root / self.plugin_subdir) if self.plugin_subdir else None

        if plugin_dir is not None:
            _check_not_symlink(plugin_dir, root=root)
        if self.skills_subdir is not None:
            _check_not_symlink(root / self.skills_subdir, root=root)

        lock_skill_dir: Path | None = None
        if self.skills_subdir is not None:
            target_skills_path = root / self.skills_subdir
            if self.use_canonical_link:
                skill_files, lock_skill_dir = _install_linked_or_copied_skill(
                    root,
                    source_dir,
                    target_skills_path,
                    force=force,
                    copy=copy,
                    skipped_out=skipped,
                )
                created.extend(skill_files)
            else:
                created.extend(_copy_skills_flat(source_dir, target_skills_path, force=force, skipped_out=skipped))
                lock_skill_dir = target_skills_path / EIDOS_SKILL_NAME

        if lock_skill_dir is not None and (lock_skill_dir / "SKILL.md").is_file():
            lock_path = upsert_skills_lock_entry(root, lock_skill_dir)
            created.append(lock_path)

        if self.post_install_hook is not None:
            created.extend(self.post_install_hook(root, source_dir, force))

        message = self.install_message
        if skipped:
            message += (
                f" Warning: {len(skipped)} locally modified skill file(s) skipped; "
                f"run 'eidos plugin install {self.name} --force' to overwrite."
            )
        skills_dir = self.skills_dir()
        if skills_dir is not None:
            agents_result = project_agents_md_block(root, source_dir, self.name, skills_dir, force=overwrite_blocks)
            if agents_result is not None and agents_result.status.written:
                created.append(agents_result.path)
            message += _block_warning("AGENTS.md", agents_result)
        if self.claude_import:
            claude_result = project_claude_import_block(root, force=overwrite_blocks)
            if claude_result is not None and claude_result.status.written:
                created.append(claude_result.path)
            message += _block_warning("CLAUDE.md", claude_result)

        dest_rel = self.install_destination_subdir or self.plugin_subdir or ""
        destination = (root / dest_rel) if dest_rel else root
        return InstallResult(
            target=self.name,
            destination=destination,
            success=True,
            message=message,
            created_files=created,
        )

    def uninstall(
        self,
        root: Path,
        *,
        allow_external_cli: bool = True,
        batch_remove_targets: Collection[str] | None = None,
        removed_in_batch: bool = False,
        batch_agents_authoritative: bool = False,
        batch_removes_canonical: bool = False,
    ) -> UninstallResult:
        """Execute declarative uninstallation pipeline for this target."""
        was_removed = removed_in_batch
        _before_targets, before_authoritative = _read_agents_md_state(root)
        agents_authoritative = before_authoritative or batch_agents_authoritative

        if self.requires_external_cli and run_external_skills_remove(
            root, [self.name], allow_external_cli=allow_external_cli
        ):
            was_removed = True

        if self.extra_uninstall_hook is not None and self.extra_uninstall_hook(root):
            was_removed = True

        agents_res = prune_agents_md_block(root, self.name, extra_remove_targets=batch_remove_targets)
        agents_modified = agents_res is not None and agents_res.status is BlockStatus.MODIFIED
        if agents_res is not None and agents_res.status in (BlockStatus.REMOVED, BlockStatus.UPDATED):
            was_removed = True

        if self.claude_import:
            claude_res = remove_claude_import_block(root)
            if claude_res is not None and claude_res.status is BlockStatus.REMOVED:
                was_removed = True

        remaining_targets = _read_agents_md_targets(root)
        if agents_modified and agents_res is not None and agents_res.targets:
            removed_names = {self.name, *(batch_remove_targets or ())}
            remaining_targets = {t: d for t, d in agents_res.targets.items() if t not in removed_names}
        removed_canonical_link = False

        if self.use_canonical_link and self.skills_subdir is not None:
            dest_skill_dir = root / self.skills_subdir / EIDOS_SKILL_NAME
            has_symlink_parent = _has_symlink_segment(root, self.skills_subdir) or (
                self.plugin_subdir is not None and _has_symlink_segment(root, self.plugin_subdir)
            )
            if not has_symlink_parent:
                if dest_skill_dir.is_symlink():
                    if _is_canonical_skill_symlink(dest_skill_dir, root):
                        with contextlib.suppress(OSError):
                            safe_unlink(
                                dest_skill_dir,
                                root=root,
                                missing_ok=False,
                                allow_symlink=True,
                                error_cls=FileExistsError,
                            )
                            was_removed = True
                            removed_canonical_link = True
                elif dest_skill_dir.is_dir():
                    root_res = _safe_resolve_or_none(root)
                    dest_res = _safe_resolve_or_none(dest_skill_dir)
                    if root_res is None or (
                        dest_res is not None and dest_res.is_relative_to(root_res) and dest_res != root_res
                    ):
                        with contextlib.suppress(OSError):
                            if safe_rmtree(dest_skill_dir, root=root, missing_ok=True, error_cls=ValueError):
                                was_removed = True
            _prune_empty_dirs_list(root, self.prune_dirs)

        is_canonical_target = (not self.use_canonical_link) and (self.skills_subdir == ".agents/skills")
        can_clean_canonical = is_canonical_target or (
            removed_canonical_link and (agents_authoritative or batch_removes_canonical)
        )
        canonical_skill_dir = root / ".agents" / "skills" / EIDOS_SKILL_NAME
        if (
            can_clean_canonical
            and not _canonical_agents_skill_still_referenced(root, remaining_targets)
            and _can_use_canonical_agents_dir(root)
            and canonical_skill_dir.is_dir()
        ):
            with contextlib.suppress(OSError):
                if safe_rmtree(canonical_skill_dir, root=root, missing_ok=True, error_cls=ValueError):
                    was_removed = True
        if can_clean_canonical and not _canonical_agents_skill_still_referenced(root, remaining_targets):
            _prune_empty_dirs_list(root, (".agents/skills", ".agents"))

        if was_removed and not _any_eidos_skill_installed(root, remaining_targets) and remove_skills_lock_entry(root):
            was_removed = True

        dest_rel = self.uninstall_destination_subdir or self.plugin_subdir or self.install_destination_subdir or ""
        destination = (root / dest_rel) if dest_rel else root
        rel_str = str(destination.relative_to(root) if destination.is_relative_to(root) else destination)
        if agents_modified and not was_removed:
            return UninstallResult(
                target=self.name,
                destination=destination,
                success=False,
                message=(
                    f"Could not prune '{self.name}' from AGENTS.md: managed block was hand-edited while other targets "
                    f"remain ({agents_res.detail}). Uninstall all targets together or run 'eidos plugin install --force'."
                ),
                removed=False,
            )
        msg_template = self.uninstall_removed_message if was_removed else self.uninstall_clean_message
        msg = msg_template.format(rel=rel_str)
        if agents_modified:
            msg = (
                f"{msg} Note: AGENTS.md managed block was hand-edited while other targets remain; "
                f"'{self.name}' marker was preserved."
            )
        return UninstallResult(
            target=self.name,
            destination=destination,
            success=True,
            message=msg,
            removed=was_removed,
        )


def _make_agents_skills_adapter(
    target: PluginInstallTarget | str,
    name: str,
    label: str,
    *,
    requires_external_cli: bool = False,
) -> TargetAdapter:
    return TargetAdapter(
        target=target,
        name=name,
        plugin_subdir=".agents",
        skills_subdir=".agents/skills",
        install_destination_subdir=".agents/skills",
        uninstall_destination_subdir=".agents/skills",
        install_message=f"Installed the Eidos skill in .agents/skills/, synced skills-lock.json, and updated the root AGENTS.md block (read natively by {label}).",
        uninstall_removed_message="Removed Eidos skill configuration for {rel}.",
        uninstall_clean_message=f"No {label} configuration found (already removed).",
        prune_dirs=(".agents/skills", ".agents"),
        requires_external_cli=requires_external_cli,
    )


def _make_custom_skills_adapter(
    target: PluginInstallTarget | str,
    name: str,
    label: str,
    skills_rel: str,
) -> TargetAdapter:
    parent_dir = str(Path(skills_rel).parent)
    return TargetAdapter(
        target=target,
        name=name,
        plugin_subdir=parent_dir,
        skills_subdir=skills_rel,
        install_destination_subdir=skills_rel,
        uninstall_destination_subdir=skills_rel,
        install_message=f"Installed the Eidos skill in {skills_rel}/, synced skills-lock.json, and updated the root AGENTS.md block (for {label}).",
        uninstall_removed_message=f"Removed {label} skills from {skills_rel}/.",
        uninstall_clean_message=f"No {label} configuration found (already removed).",
        prune_dirs=(skills_rel, parent_dir),
        use_canonical_link=True,
    )


TARGET_ADAPTERS: dict[PluginInstallTarget, TargetAdapter] = {
    PluginInstallTarget.ANTIGRAVITY: _make_agents_skills_adapter(
        PluginInstallTarget.ANTIGRAVITY, "antigravity", "Antigravity"
    ),
    PluginInstallTarget.CURSOR: _make_agents_skills_adapter(PluginInstallTarget.CURSOR, "cursor", "Cursor"),
    PluginInstallTarget.CLAUDE: TargetAdapter(
        target=PluginInstallTarget.CLAUDE,
        name="claude",
        plugin_subdir=".claude",
        skills_subdir=".claude/skills",
        install_message="Installed the Eidos Claude Code skill in .claude/skills/, synced skills-lock.json, and imported the root AGENTS.md block from CLAUDE.md.",
        uninstall_removed_message="Removed Claude Code skills from .claude/skills/.",
        uninstall_clean_message="No Claude Code configuration found (already removed).",
        prune_dirs=(".claude/skills", ".claude"),
        claude_import=True,
        use_canonical_link=True,
    ),
    PluginInstallTarget.AIDER: TargetAdapter(
        target=PluginInstallTarget.AIDER,
        name="aider",
        plugin_subdir=".aider",
        skills_subdir=".aider/skills",
        install_destination_subdir=".aider.conf.yml",
        uninstall_destination_subdir=".aider.conf.yml",
        install_message="Installed the Eidos skill into .aider/skills/, synced skills-lock.json, updated the root AGENTS.md block, and added AGENTS.md under read: in .aider.conf.yml.",
        uninstall_removed_message="Removed .aider/skills/.",
        uninstall_clean_message="No Aider configuration found (already removed).",
        prune_dirs=(".aider/skills", ".aider"),
        post_install_hook=lambda root, _src, _force: [
            _update_project_aider_conf(root / ".aider.conf.yml", AGENTS_MD_FILENAME),
        ],
        extra_uninstall_hook=lambda root: _remove_project_aider_conf(root / ".aider.conf.yml", AGENTS_MD_FILENAME),
        use_canonical_link=True,
    ),
    PluginInstallTarget.CLINE: _make_agents_skills_adapter(PluginInstallTarget.CLINE, "cline", "Cline"),
    PluginInstallTarget.KILOCODE: _make_custom_skills_adapter(
        PluginInstallTarget.KILOCODE, "kilocode", "Kilo Code", ".kilocode/skills"
    ),
    PluginInstallTarget.OPEN_CODE: _make_agents_skills_adapter(PluginInstallTarget.OPEN_CODE, "open-code", "OpenCode"),
    PluginInstallTarget.CODEX: _make_agents_skills_adapter(PluginInstallTarget.CODEX, "codex", "OpenAI Codex"),
    PluginInstallTarget.COPILOT: _make_agents_skills_adapter(PluginInstallTarget.COPILOT, "copilot", "GitHub Copilot"),
    PluginInstallTarget.AMP: _make_agents_skills_adapter(PluginInstallTarget.AMP, "amp", "Amp"),
    PluginInstallTarget.GEMINI_CLI: _make_agents_skills_adapter(
        PluginInstallTarget.GEMINI_CLI, "gemini-cli", "Gemini CLI"
    ),
    PluginInstallTarget.ZED: _make_agents_skills_adapter(PluginInstallTarget.ZED, "zed", "Zed"),
    PluginInstallTarget.WARP: _make_agents_skills_adapter(PluginInstallTarget.WARP, "warp", "Warp"),
    PluginInstallTarget.WINDSURF: _make_custom_skills_adapter(
        PluginInstallTarget.WINDSURF, "windsurf", "Windsurf", ".windsurf/skills"
    ),
    PluginInstallTarget.ROO: _make_custom_skills_adapter(PluginInstallTarget.ROO, "roo", "Roo Code", ".roo/skills"),
    PluginInstallTarget.GOOSE: _make_custom_skills_adapter(
        PluginInstallTarget.GOOSE, "goose", "Goose", ".goose/skills"
    ),
    PluginInstallTarget.CONTINUE: _make_custom_skills_adapter(
        PluginInstallTarget.CONTINUE, "continue", "Continue", ".continue/skills"
    ),
    PluginInstallTarget.KIRO_CLI: _make_custom_skills_adapter(
        PluginInstallTarget.KIRO_CLI, "kiro-cli", "Kiro CLI", ".kiro/skills"
    ),
    PluginInstallTarget.JUNIE: _make_custom_skills_adapter(
        PluginInstallTarget.JUNIE, "junie", "Junie", ".junie/skills"
    ),
    PluginInstallTarget.TRAE: _make_custom_skills_adapter(PluginInstallTarget.TRAE, "trae", "Trae", ".trae/skills"),
    PluginInstallTarget.AUGMENT: _make_custom_skills_adapter(
        PluginInstallTarget.AUGMENT, "augment", "Augment", ".augment/skills"
    ),
    PluginInstallTarget.DEVIN: _make_custom_skills_adapter(
        PluginInstallTarget.DEVIN, "devin", "Devin", ".devin/skills"
    ),
    PluginInstallTarget.OPENHANDS: _make_custom_skills_adapter(
        PluginInstallTarget.OPENHANDS, "openhands", "OpenHands", ".openhands/skills"
    ),
    PluginInstallTarget.QWEN_CODE: _make_custom_skills_adapter(
        PluginInstallTarget.QWEN_CODE, "qwen-code", "Qwen Code", ".qwen/skills"
    ),
}

_BUILTIN_ADAPTERS_BY_NAME: dict[str, TargetAdapter] = {adapter.name: adapter for adapter in TARGET_ADAPTERS.values()}


def list_supported_targets() -> list[dict[str, object]]:
    """Return metadata for all natively supported Eidos plugin targets."""
    rows: list[dict[str, object]] = []
    for adapter in TARGET_ADAPTERS.values():
        bridges = [AGENTS_MD_FILENAME]
        if adapter.claude_import:
            bridges.append(CLAUDE_MD_FILENAME)
        if adapter.name == PluginInstallTarget.AIDER.value:
            bridges.append(".aider.conf.yml")
        rows.append(
            {
                "target": adapter.name,
                "skills_dir": adapter.skills_dir(),
                "layout": "symlink" if adapter.use_canonical_link else "canonical",
                "bridges": bridges,
            }
        )
    return rows


def _get_adapter_for_target(target_slug: str) -> TargetAdapter:
    """Resolve a native Eidos TargetAdapter or an external skills.sh adapter (requiring npx-skills/npx)."""
    slug = normalize_plugin_target(target_slug)
    builtin = _BUILTIN_ADAPTERS_BY_NAME.get(slug)
    if builtin is not None:
        return builtin
    return _make_agents_skills_adapter(slug, slug, slug, requires_external_cli=True)


_resolve_plugin_project_root = resolve_plugin_root


def _validate_plugin_project_dir_not_symlink(project_dir: Path | None) -> None:
    """Refuse symlinked ``project_dir`` or symlinked ancestors up to repo/cwd/home/temp/OS roots."""
    if project_dir is None:
        return
    raw_dir = Path(project_dir)
    if raw_dir.is_symlink():
        raise FileExistsError(f"Project directory '{raw_dir}' is a symlink; refusing to operate through symlink.")
    raw_abs = raw_dir if raw_dir.is_absolute() else (Path.cwd() / raw_dir)
    stop_ancestors: set[Path] = set()
    for base in (Path(tempfile.gettempdir()), Path.cwd(), Path.home()):
        stop_ancestors.add(base)
        with contextlib.suppress(OSError):
            stop_ancestors.add(base.resolve())
    for anc in raw_abs.parents:
        if anc in stop_ancestors or anc.absolute() in stop_ancestors:
            break
        if anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc"):
            break
        if anc.is_symlink():
            raise FileExistsError(
                f"Parent directory '{anc}' of '{raw_dir}' is a symlink; refusing to operate through symlink."
            )
        if (anc / ".git").exists():
            break


def _raise_batch_errors(errors: list[tuple[str, Exception]]) -> None:
    """Raise a consolidated error summary after processing all batch targets."""
    if not errors:
        return
    summary = "; ".join(f"{name}: {exc}" for name, exc in errors)
    if any(isinstance(exc, FileExistsError) for _, exc in errors):
        raise FileExistsError(summary)
    raise RuntimeError(summary)


def _normalize_install_targets(
    target: PluginInstallTarget | str | Sequence[PluginInstallTarget | str],
) -> tuple[list[str], bool]:
    """Normalize a single target or target sequence into deduplicated concrete target slugs and batch_mode flag."""
    if isinstance(target, (PluginInstallTarget, str)):
        slug = normalize_plugin_target(target.value if isinstance(target, PluginInstallTarget) else target)
        return [slug], False

    expanded = [
        normalize_plugin_target(raw_t.value if isinstance(raw_t, PluginInstallTarget) else str(raw_t))
        for raw_t in target
    ]
    deduped = list(dict.fromkeys(expanded))
    return deduped, (len(deduped) > 1)


def _reconcile_skill_dir_with_bundle(source_dir: Path, target_skills_dir: Path, bundled_skill_dir: Path) -> None:
    """Reconcile an externally populated skill directory with ``bundled_skill_dir``, pruning any stale upstream files."""
    dest_skill_dir = target_skills_dir / EIDOS_SKILL_NAME
    if dest_skill_dir.is_dir() and not dest_skill_dir.is_symlink() and bundled_skill_dir.is_dir():
        bundled_rels = {
            p.relative_to(bundled_skill_dir)
            for p in bundled_skill_dir.rglob("*")
            if p.is_file() and not p.name.startswith(".")
        }
        for existing_file in sorted(dest_skill_dir.rglob("*"), reverse=True):
            if existing_file.is_symlink():
                with contextlib.suppress(OSError):
                    safe_unlink(
                        existing_file,
                        root=dest_skill_dir,
                        missing_ok=True,
                        allow_symlink=True,
                        error_cls=FileExistsError,
                    )
            elif existing_file.is_file():
                rel = existing_file.relative_to(dest_skill_dir)
                if rel not in bundled_rels:
                    with contextlib.suppress(OSError):
                        safe_unlink(existing_file, root=dest_skill_dir, missing_ok=True, error_cls=FileExistsError)
        for existing_dir in sorted((d for d in dest_skill_dir.rglob("*") if d.is_dir()), reverse=True):
            if not any(existing_dir.iterdir()):
                with contextlib.suppress(OSError):
                    existing_dir.rmdir()
    _copy_skills_flat(source_dir, target_skills_dir, force=True)


def _maybe_run_external_skills_install(
    root: Path,
    source_dir: Path,
    targets_to_run: Sequence[str],
    *,
    force: bool,
    copy: bool,
    allow_external_cli: bool,
) -> bool:
    """Delegate skill fetching to `npx-skills`/`npx skills` once per batch when safe, reconciling version parity."""
    if not allow_external_cli:
        return False
    if not _can_use_canonical_agents_dir(root) or (root / SKILLS_LOCK_FILENAME).is_symlink():
        return False

    canonical_skill_dir = root / ".agents" / "skills" / EIDOS_SKILL_NAME
    bundled_skill_dir = source_dir / "skills" / EIDOS_SKILL_NAME
    if _has_nested_skill_symlink(canonical_skill_dir, bundled_skill_dir):
        return False
    if not force and _has_local_skill_modifications(canonical_skill_dir, bundled_skill_dir):
        return False

    custom_target_skills_dirs: list[Path] = []
    for slug in targets_to_run:
        adapter = _get_adapter_for_target(slug)
        try:
            if adapter.plugin_subdir is not None:
                _check_not_symlink(root / adapter.plugin_subdir, root=root)
            if adapter.skills_subdir is not None:
                t_skills_dir = root / adapter.skills_subdir
                _check_not_symlink(t_skills_dir, root=root)
                if adapter.skills_subdir != ".agents/skills":
                    dest_skill_dir = t_skills_dir / EIDOS_SKILL_NAME
                    if dest_skill_dir.is_symlink() and not _is_canonical_skill_symlink(dest_skill_dir, root):
                        return False
                    if not dest_skill_dir.is_symlink() and _has_nested_skill_symlink(dest_skill_dir, bundled_skill_dir):
                        return False
                    if (
                        not force
                        and not dest_skill_dir.is_symlink()
                        and _has_local_skill_modifications(dest_skill_dir, bundled_skill_dir)
                    ):
                        return False
                    if t_skills_dir not in custom_target_skills_dirs:
                        custom_target_skills_dirs.append(t_skills_dir)
        except FileExistsError:
            return False

    used = run_external_skills_add(
        root,
        targets_to_run,
        copy=copy,
        allow_external_cli=allow_external_cli,
    )
    if not used:
        return False

    bundled_ver = get_bundled_plugin_version(bundle_dir=source_dir)
    if not _canonical_matches_bundle(canonical_skill_dir, bundled_skill_dir, bundled_ver):
        _reconcile_skill_dir_with_bundle(source_dir, root / ".agents" / "skills", bundled_skill_dir)
        upsert_skills_lock_entry(root, canonical_skill_dir)

    if copy or custom_target_skills_dirs:
        for t_skills_dir in custom_target_skills_dirs:
            dest_skill_dir = t_skills_dir / EIDOS_SKILL_NAME
            if (
                dest_skill_dir.is_dir()
                and not dest_skill_dir.is_symlink()
                and not _canonical_matches_bundle(dest_skill_dir, bundled_skill_dir, bundled_ver)
            ):
                _reconcile_skill_dir_with_bundle(source_dir, t_skills_dir, bundled_skill_dir)
    return True


def _run_install_targets_batch(
    target: PluginInstallTarget | str | Sequence[PluginInstallTarget | str],
    project_dir: Path | None,
    *,
    force: bool,
    force_blocks: bool | None,
    copy: bool,
    allow_external_cli: bool,
) -> list[InstallResult]:
    """Shared multi-target execution loop for ``install_plugin`` and ``update_plugin``."""
    _validate_plugin_project_dir_not_symlink(project_dir)
    source_dir = locate_plugin_bundle()
    root = _resolve_plugin_project_root(project_dir)
    overwrite_blocks = force if force_blocks is None else force_blocks
    targets_to_run, batch_mode = _normalize_install_targets(target)
    results: list[InstallResult] = []
    errors: list[tuple[str, Exception]] = []

    external_used = _maybe_run_external_skills_install(
        root,
        source_dir,
        targets_to_run,
        force=force,
        copy=copy,
        allow_external_cli=allow_external_cli,
    )

    for slug in targets_to_run:
        adapter = _get_adapter_for_target(slug)
        if not batch_mode:
            results.append(
                adapter.install(
                    root,
                    source_dir,
                    force,
                    force_blocks=overwrite_blocks,
                    copy=copy,
                    external_used=external_used,
                )
            )
            continue
        try:
            results.append(
                adapter.install(
                    root,
                    source_dir,
                    force,
                    force_blocks=overwrite_blocks,
                    copy=copy,
                    external_used=external_used,
                )
            )
        except Exception as exc:
            errors.append((adapter.name, exc))

    _raise_batch_errors(errors)
    return results


def install_plugin(
    target: PluginInstallTarget | str | Sequence[PluginInstallTarget | str],
    project_dir: Path | None = None,
    force: bool = False,
    force_blocks: bool | None = None,
    *,
    copy: bool = False,
    allow_external_cli: bool = True,
) -> list[InstallResult]:
    """Install Eidos Agent Skills and root AGENTS.md strictly inside project scope (at the enclosing Git root)."""
    return _run_install_targets_batch(
        target,
        project_dir,
        force=force,
        force_blocks=force_blocks,
        copy=copy,
        allow_external_cli=allow_external_cli,
    )


def uninstall_plugin(
    target: PluginInstallTarget | str | Sequence[PluginInstallTarget | str],
    project_dir: Path | None = None,
    *,
    allow_external_cli: bool = True,
) -> list[UninstallResult]:
    """Uninstall / remove Eidos Agent Skills strictly from project scope (at the enclosing Git root)."""
    _validate_plugin_project_dir_not_symlink(project_dir)
    root = _resolve_plugin_project_root(project_dir)
    results: list[UninstallResult] = []
    targets_to_run, batch_mode = _normalize_install_targets(target)
    errors: list[tuple[str, Exception]] = []

    adapters = [_get_adapter_for_target(slug) for slug in targets_to_run]
    batch_remove_names = {a.name for a in adapters}
    initial_agents_targets, initial_agents_authoritative = _read_agents_md_state(root)
    batch_removes_canonical = any((not a.use_canonical_link) and a.skills_subdir == ".agents/skills" for a in adapters)
    removed_agents_targets: set[str] = set()

    for adapter in adapters:
        was_batch_removed = adapter.name in removed_agents_targets
        if not batch_mode:
            results.append(
                adapter.uninstall(
                    root,
                    allow_external_cli=allow_external_cli,
                    batch_remove_targets=batch_remove_names,
                    removed_in_batch=was_batch_removed,
                    batch_agents_authoritative=initial_agents_authoritative,
                    batch_removes_canonical=batch_removes_canonical,
                )
            )
            continue
        try:
            res = adapter.uninstall(
                root,
                allow_external_cli=allow_external_cli,
                batch_remove_targets=batch_remove_names,
                removed_in_batch=was_batch_removed,
                batch_agents_authoritative=initial_agents_authoritative,
                batch_removes_canonical=batch_removes_canonical,
            )
            results.append(res)
            current_agents_targets = _read_agents_md_targets(root)
            for tname in initial_agents_targets:
                if tname in batch_remove_names and tname not in current_agents_targets:
                    removed_agents_targets.add(tname)
        except Exception as exc:
            errors.append((adapter.name, exc))

    _raise_batch_errors(errors)
    return results


def update_plugin(
    target: PluginInstallTarget | str | Sequence[PluginInstallTarget | str],
    project_dir: Path | None = None,
    *,
    copy: bool = False,
    allow_external_cli: bool = True,
) -> tuple[str | None, str, list[InstallResult]]:
    """Update installed Eidos Agent Skills to the latest bundled version without clobbering hand-edited AGENTS.md blocks."""
    _validate_plugin_project_dir_not_symlink(project_dir)
    prev_version = get_installed_plugin_version(project_dir=project_dir)
    bundled_version = get_bundled_plugin_version()
    results = _run_install_targets_batch(
        target,
        project_dir,
        force=True,
        force_blocks=False,
        copy=copy,
        allow_external_cli=allow_external_cli,
    )
    return prev_version, bundled_version, results
