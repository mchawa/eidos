"""Marker-delimited Eidos managed blocks inside shared, user-owned instruction files (AGENTS.md, CLAUDE.md).

Eidos owns only the text between its own named markers; every byte outside them belongs to the user::

    <!-- eidos:begin agents-md sha256:3f9a1c0b7e2d targets=aider:.aider/skills,claude:.claude/skills · managed ... -->
    ...Eidos-owned content...
    <!-- eidos:end agents-md -->

* ``sha256`` is the first 12 hex digits of the SHA-256 of the LF-normalized inner content, so hand edits inside the
  block are detectable while ``git autocrlf`` conversions are not mistaken for edits.
* Blocks are spliced into the original text, so line endings and bytes outside the markers are preserved exactly.
* ``targets=`` accumulates sorted ``<target>:<skills-dir>`` pairs so several harness installs share one block.
* ``<!-- eidos:<name> off -->`` anywhere in the file opts that block out entirely.
* Malformed markers never trigger a guess: the file is left untouched and ``malformed`` is reported.
"""

from __future__ import annotations

import contextlib
import enum
import hashlib
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from eidos.core.spec.markdown_blocks import (
    is_fence_token_closed,
    mask_commonmark_code_blocks,
    normalize_commonmark_newlines,
    parse_commonmark_tokens,
    split_commonmark_lines,
)
from eidos.core.workspace.project import atomic_write_bytes, check_not_symlink
from eidos.core.workspace.safe_fs import safe_unlink

_UTF8_BOM = b"\xef\xbb\xbf"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_TARGET_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_SKILLS_DIR_RE = re.compile(r"^[^\s,:<>]+$")
_MARKER_NOTE = "· managed by `eidos init`; edits inside this block are overwritten"


class BlockStatus(enum.StrEnum):
    CREATED = "created"
    APPENDED = "appended"
    UPDATED = "updated"
    REMOVED = "removed"
    UNCHANGED = "unchanged"
    MODIFIED = "modified"
    OPTED_OUT = "opted_out"
    MALFORMED = "malformed"
    SKIPPED = "skipped"

    @property
    def written(self) -> bool:
        """Return True when the file content reflects the latest rendered block."""
        return self in (
            BlockStatus.CREATED,
            BlockStatus.APPENDED,
            BlockStatus.UPDATED,
            BlockStatus.REMOVED,
            BlockStatus.UNCHANGED,
        )


@dataclass
class BlockResult:
    status: BlockStatus
    path: Path
    targets: dict[str, str] = field(default_factory=dict)
    detail: str = ""


@dataclass
class ParsedBlock:
    """A well-formed managed block located inside LF-normalized file text."""

    start: int
    end: int
    inner: str
    sha: str | None
    targets: dict[str, str]


def is_valid_skills_dir(skills_dir: str) -> bool:
    """Return True if a repository-relative skills directory can be recorded in a ``targets=`` marker."""
    if not skills_dir or not _SKILLS_DIR_RE.match(skills_dir):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in skills_dir):
        return False
    if "\\" in skills_dir or skills_dir.startswith("/"):
        return False
    if len(skills_dir) >= 2 and skills_dir[0].isalpha() and skills_dir[1] == ":":
        return False
    parts = [p for p in skills_dir.split("/") if p]
    return bool(parts) and all(p not in (".", "..") for p in parts)


def content_hash(inner: str) -> str:
    """Return the 12-hex-digit SHA-256 of LF-normalized block inner content."""
    normalized = inner.replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def _begin_re(name: str) -> re.Pattern[str]:
    return re.compile(
        r"^ {0,3}<!--[ \t]*eidos:begin[ \t]+"
        + re.escape(name)
        + r"(?=[ \t]|-->)(?P<attrs>(?:(?!-->)[^\r\n])*?)-->[ \t]*(?=\r?$)",
        re.M,
    )


def _end_re(name: str) -> re.Pattern[str]:
    return re.compile(r"^ {0,3}<!--[ \t]*eidos:end[ \t]+" + re.escape(name) + r"[ \t]*-->[ \t]*(?=\r?$)", re.M)


def _opt_out_re(name: str) -> re.Pattern[str]:
    return re.compile(r"^ {0,3}<!--[ \t]*eidos:" + re.escape(name) + r"[ \t]+off[ \t]*-->[ \t]*(?=\r?$)", re.M)


_split_commonmark_lines = split_commonmark_lines
_mask_fenced_code_blocks = mask_commonmark_code_blocks


def _line_no(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _parse_targets(attrs: str) -> dict[str, str]:
    m = re.search(r"(?:^|\s)targets=(\S+)", attrs)
    if not m:
        return {}
    targets: dict[str, str] = {}
    for pair in m.group(1).split(","):
        target, sep, skills_dir = pair.partition(":")
        if sep and _TARGET_RE.match(target) and is_valid_skills_dir(skills_dir):
            targets[target] = skills_dir
    return targets


def _find_managed_block_in_searchable(text: str, searchable: str, name: str) -> ParsedBlock | None:
    """Locate a well-formed block using pre-masked ``searchable`` text; raise ValueError on malformed markers."""
    begins = list(_begin_re(name).finditer(searchable))
    ends = list(_end_re(name).finditer(searchable))
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1:
        lines = sorted(_line_no(text, m.start()) for m in begins + ends)
        raise ValueError(
            f"expected exactly one begin and one end marker for '{name}', found {len(begins)} begin and "
            f"{len(ends)} end marker(s) at line(s) {lines}"
        )
    begin, end = begins[0], ends[0]
    if end.start() < begin.end():
        raise ValueError(
            f"end marker for '{name}' (line {_line_no(text, end.start())}) precedes its begin marker "
            f"(line {_line_no(text, begin.start())})"
        )
    inner_start = begin.end()
    if text.startswith("\r\n", inner_start):
        inner_start += 2
    elif text.startswith("\n", inner_start):
        inner_start += 1
    attrs = begin.group("attrs")
    sha_m = re.search(r"(?:^|\s)sha256:([0-9a-f]{12})(?=\s|$)", attrs)
    return ParsedBlock(
        start=begin.start(),
        end=end.end(),
        inner=text[inner_start : end.start()],
        sha=sha_m.group(1) if sha_m else None,
        targets=_parse_targets(attrs),
    )


def find_managed_block(text: str, name: str) -> ParsedBlock | None:
    """Locate a well-formed block in file text (LF or CRLF), ignoring fenced code blocks; raise ValueError on malformed markers."""
    return _find_managed_block_in_searchable(text, _mask_fenced_code_blocks(text), name)


def read_managed_block(path: Path, name: str) -> ParsedBlock | None:
    """Read and parse a managed block from a file (None if absent; ValueError if malformed)."""
    if not path.is_file():
        return None
    raw = path.read_bytes()
    if raw.startswith(_UTF8_BOM):
        raw = raw[len(_UTF8_BOM) :]
    return find_managed_block(raw.decode("utf-8"), name)


def is_managed_block_opted_out(path: Path, name: str) -> bool:
    """Return True if `path` contains an active `<!-- eidos:<name> off -->` opt-out marker outside fenced blocks."""
    if not path.is_file():
        return False
    try:
        raw = path.read_bytes()
        if raw.startswith(_UTF8_BOM):
            raw = raw[len(_UTF8_BOM) :]
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return bool(_opt_out_re(name).search(_mask_fenced_code_blocks(text)))


def render_managed_block(
    name: str,
    inner: str,
    targets: Mapping[str, str] | None = None,
) -> str:
    """Render a complete managed block (begin marker, inner content, end marker) without a trailing newline."""
    if not inner.endswith("\n"):
        inner += "\n"
    attrs = f"sha256:{content_hash(inner)}"
    if targets:
        attrs += " targets=" + ",".join(f"{t}:{d}" for t, d in sorted(targets.items()))
    return f"<!-- eidos:begin {name} {attrs} {_MARKER_NOTE} -->\n{inner}<!-- eidos:end {name} -->"


def _refuse_symlink(path: Path, root: Path | None) -> None:
    check_not_symlink(path, root=root, error_cls=FileExistsError)


def _atomic_write(path: Path, data: bytes, *, root: Path | None = None) -> None:
    atomic_write_bytes(
        path,
        data,
        root=root,
        error_cls=FileExistsError,
    )


def _find_unclosed_eof_fence(text: str) -> tuple[str, int, int] | None:
    """Return ``(fence_char, fence_len, start_line_1based)`` if a top-level CommonMark fence is unclosed at EOF."""
    if not text or ("```" not in text and "~~~" not in text):
        return None
    normalized = normalize_commonmark_newlines(text)
    raw_lines = normalized.split("\n")
    tokens = parse_commonmark_tokens(
        normalized,
        allow_html=True,
        enable_gfm=False,
        parse_inline=False,
        neutralize_inline_tildes=True,
    )
    for tok in tokens:
        if (
            tok.type == "fence"
            and tok.level == 0
            and tok.map is not None
            and not is_fence_token_closed(tok, raw_lines, blockquote_depth=0)
        ):
            fence_char = tok.markup[0] if tok.markup else "`"
            fence_len = len(tok.markup) if tok.markup else 3
            return (fence_char, fence_len, tok.map[0] + 1)
    return None


def upsert_managed_block(
    path: Path,
    name: str,
    content: str | Callable[[Mapping[str, str]], str],
    *,
    target: str | None = None,
    skills_dir: str | None = None,
    keep_target: Callable[[str, str], bool] | None = None,
    force: bool = False,
    root: Path | None = None,
) -> BlockResult:
    """Create or refresh the named managed block in ``path`` without touching any byte outside its markers.

    ``content`` is either static inner text or a renderer receiving the merged, sorted ``targets`` mapping.
    When ``target`` and ``skills_dir`` are given, the pair is merged into the block's ``targets=`` list;
    existing entries may be filtered through ``keep_target(target, skills_dir)``.
    ``force`` permits overwriting inner content that was edited by hand (hash mismatch).
    """
    if not _NAME_RE.match(name):
        raise ValueError(f"Invalid managed block name: {name!r}")
    if target is not None:
        if not _TARGET_RE.match(target):
            raise ValueError(f"Invalid managed block target: {target!r}")
        if skills_dir is None or not is_valid_skills_dir(skills_dir):
            raise ValueError(f"Invalid skills directory for target {target!r}: {skills_dir!r}")
    _refuse_symlink(path, root)

    raw = path.read_bytes() if path.exists() else b""
    has_bom = raw.startswith(_UTF8_BOM)
    if has_bom:
        raw = raw[len(_UTF8_BOM) :]
    text = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    searchable = _mask_fenced_code_blocks(text)

    if _opt_out_re(name).search(searchable):
        return BlockResult(BlockStatus.OPTED_OUT, path, detail=f"opt-out marker <!-- eidos:{name} off --> present")

    try:
        block = _find_managed_block_in_searchable(text, searchable, name)
    except ValueError as exc:
        return BlockResult(BlockStatus.MALFORMED, path, detail=str(exc))

    if block is None and text.strip():
        unclosed_fence = _find_unclosed_eof_fence(text)
        if unclosed_fence is not None:
            fence_char, fence_len, fence_line = unclosed_fence
            return BlockResult(
                BlockStatus.MALFORMED,
                path,
                detail=(
                    f"unclosed fenced code block ({fence_char * fence_len} at line {fence_line}) extends to EOF; "
                    "close the fence before running 'eidos init'"
                ),
            )

    targets: dict[str, str] = (
        {t: d for t, d in block.targets.items() if keep_target is None or keep_target(t, d)} if block else {}
    )
    if target is not None and skills_dir is not None:
        targets[target] = skills_dir
    targets = dict(sorted(targets.items()))
    inner = content if isinstance(content, str) else content(targets)
    rendered = render_managed_block(name, inner.replace("\r\n", "\n"), targets).replace("\n", newline)

    if block is None:
        if text.strip():
            # Keep every original byte as an untouched prefix; separate the block by one blank line.
            prefix = text if text.endswith("\n") else text + newline
            new_text = prefix + newline + rendered + newline
            status = BlockStatus.APPENDED
        else:
            new_text = rendered + newline
            status = BlockStatus.CREATED
    else:
        hand_edited = block.sha is None or block.sha != content_hash(block.inner)
        if hand_edited and not force:
            return BlockResult(
                BlockStatus.MODIFIED,
                path,
                targets=dict(block.targets),
                detail="block content was edited by hand; re-run 'eidos init --force' to overwrite",
            )
        if text[block.start : block.end] == rendered:
            return BlockResult(BlockStatus.UNCHANGED, path, targets=targets)
        new_text = text[: block.start] + rendered + text[block.end :]
        status = BlockStatus.UPDATED

    _atomic_write(path, (_UTF8_BOM if has_bom else b"") + new_text.encode("utf-8"), root=root)
    return BlockResult(status, path, targets=targets)


def remove_managed_block(
    path: Path,
    name: str,
    *,
    content: str | Callable[[Mapping[str, str]], str] | None = None,
    remove_target: str | None = None,
    remove_targets: Collection[str] | None = None,
    keep_target: Callable[[str, str], bool] | None = None,
    unlink_if_empty: bool = True,
    force: bool = False,
    root: Path | None = None,
) -> BlockResult:
    """Prune target(s) from a managed block or remove the block completely (unlinking `path` if empty)."""
    if not _NAME_RE.match(name):
        raise ValueError(f"Invalid managed block name: {name!r}")
    _refuse_symlink(path, root)
    if not path.is_file():
        return BlockResult(BlockStatus.UNCHANGED, path)

    raw = path.read_bytes()
    has_bom = raw.startswith(_UTF8_BOM)
    if has_bom:
        raw = raw[len(_UTF8_BOM) :]
    text = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    searchable = _mask_fenced_code_blocks(text)

    if _opt_out_re(name).search(searchable):
        return BlockResult(BlockStatus.OPTED_OUT, path, detail=f"opt-out marker <!-- eidos:{name} off --> present")

    try:
        block = _find_managed_block_in_searchable(text, searchable, name)
    except ValueError as exc:
        return BlockResult(BlockStatus.MALFORMED, path, detail=str(exc))

    if block is None:
        return BlockResult(BlockStatus.UNCHANGED, path)

    to_remove: set[str] = set()
    if remove_target is not None:
        to_remove.add(remove_target)
    if remove_targets is not None:
        to_remove.update(remove_targets)

    targets_to_keep: dict[str, str] | None = None
    if to_remove or keep_target is not None:
        targets = {
            t: d
            for t, d in block.targets.items()
            if (not to_remove or t not in to_remove) and (keep_target is None or keep_target(t, d))
        }
        targets = dict(sorted(targets.items()))
        if block.targets and targets == block.targets:
            return BlockResult(BlockStatus.UNCHANGED, path, targets=targets)
        if targets:
            targets_to_keep = targets

    hand_edited = block.sha is None or block.sha != content_hash(block.inner)
    if hand_edited and not force:
        return BlockResult(
            BlockStatus.MODIFIED,
            path,
            targets=dict(block.targets),
            detail="block content was edited by hand; re-run 'eidos init --force' to overwrite",
        )

    if targets_to_keep is not None:
        if content is None:
            inner = block.inner
        elif isinstance(content, str):
            inner = content
        else:
            inner = content(targets_to_keep)
        rendered = render_managed_block(name, inner.replace("\r\n", "\n"), targets_to_keep).replace("\n", newline)
        if text[block.start : block.end] == rendered:
            return BlockResult(BlockStatus.UNCHANGED, path, targets=targets_to_keep)
        new_text = text[: block.start] + rendered + text[block.end :]
        _atomic_write(path, (_UTF8_BOM if has_bom else b"") + new_text.encode("utf-8"), root=root)
        return BlockResult(BlockStatus.UPDATED, path, targets=targets_to_keep)

    before = text[: block.start]
    after = text[block.end :]
    if after.startswith("\r\n"):
        after = after[2:]
    elif after.startswith("\n"):
        after = after[1:]

    if not before.strip() and not after.strip():
        if unlink_if_empty:
            with contextlib.suppress(OSError):
                safe_unlink(path, root=root, missing_ok=True, error_cls=FileExistsError)
            return BlockResult(BlockStatus.REMOVED, path, targets={})
        new_text = ""
    elif not after:
        if before.endswith(newline + newline):
            before = before[: -len(newline)]
        new_text = before
    elif not before:
        if after.startswith(newline):
            after = after[len(newline) :]
        new_text = after
    else:
        if before.endswith(newline + newline) and after.startswith(newline):
            after = after[len(newline) :]
        new_text = before + after

    _atomic_write(path, (_UTF8_BOM if has_bom else b"") + new_text.encode("utf-8"), root=root)
    return BlockResult(BlockStatus.REMOVED, path, targets={})
