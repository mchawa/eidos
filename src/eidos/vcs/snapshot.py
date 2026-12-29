"""Isolated Git-tree snapshot materialization and onboarding governance validation for drift checks."""

from __future__ import annotations

import contextlib
import os
import posixpath
import re
import secrets
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import extract_frontmatter
from eidos.core.workspace.project import _safe_resolve_or_none, find_symlink_ancestor, is_safe_git_ref
from eidos.vcs.diff import GitResolutionError

_OUTSIDE_SYMLINK_PLACEHOLDER = "__eidos_outside_symlink__"
_OUTSIDE_SYMLINK_FALLBACK = "__eidos_outside_symlink_target__"
_AGENTS_MD_MARKER_RE = re.compile(r"<!--[ \t]*eidos:(?:begin|end)[ \t]+agents-md(?![A-Za-z0-9_]|-[A-Za-z0-9])")
_CLAUDE_IMPORT_MARKER_RE = re.compile(r"<!--[ \t]*eidos:(?:begin|end)[ \t]+claude-import(?![A-Za-z0-9_]|-[A-Za-z0-9])")


def _is_available_symlink_placeholder(
    dest: Path,
    name: str,
    reserved_names: frozenset[str] | set[str],
) -> bool:
    """Return True if ``name`` is distinct from ``dest.name``, not reserved, and absent in ``dest.parent``."""
    if name == dest.name or name in reserved_names:
        return False
    sibling = dest.parent / name
    try:
        return not sibling.exists() and not sibling.is_symlink()
    except OSError:
        return False


def _neutralized_symlink_target(
    dest: Path,
    *,
    reserved_names: frozenset[str] | set[str] = frozenset(),
) -> str:
    """Return a guaranteed-dangling sibling placeholder name for neutralizing an unsafe symlink at ``dest``."""
    if _is_available_symlink_placeholder(dest, _OUTSIDE_SYMLINK_PLACEHOLDER, reserved_names):
        return _OUTSIDE_SYMLINK_PLACEHOLDER
    if dest.name == _OUTSIDE_SYMLINK_PLACEHOLDER and _is_available_symlink_placeholder(
        dest, _OUTSIDE_SYMLINK_FALLBACK, reserved_names
    ):
        return _OUTSIDE_SYMLINK_FALLBACK
    while True:
        candidate = f"__eidos_outside_symlink_{secrets.token_hex(6)}__"
        if _is_available_symlink_placeholder(dest, candidate, reserved_names):
            return candidate


def _symlink_needs_neutralization(sym_dest: Path, snap_res: Path, *, is_neutralized: bool) -> bool:
    """Return True if ``sym_dest`` has an ELOOP/escape target or is a non-dangling/chained neutralized symlink."""
    if not sym_dest.is_symlink():
        return False
    resolved_sym = _safe_resolve_or_none(sym_dest)
    if resolved_sym is None or not resolved_sym.is_relative_to(snap_res):
        return True
    if is_neutralized:
        try:
            raw_lnk = os.readlink(sym_dest)
            lnk_target = sym_dest.parent / raw_lnk
            return sym_dest.exists() or lnk_target.is_symlink()
        except OSError:
            return True
    return False


def _safe_extract_member(tf: tarfile.TarFile, member: tarfile.TarInfo, snap_root: Path, snap_res: Path) -> None:
    """Extract one tar member safely, replacing outside-pointing git symlinks with safe dangling placeholders."""
    try:
        tf.extract(member, path=snap_root, filter="data")
    except (tarfile.AbsoluteLinkError, tarfile.LinkOutsideDestinationError):
        if not member.issym():
            raise
        norm_name = member.name.replace("\\", "/")
        raw_parts = [seg for seg in norm_name.split("/") if seg and seg != "."]
        if not raw_parts or norm_name.startswith("/") or any(seg == ".." for seg in raw_parts):
            raise
        cur = snap_res
        for parent_seg in raw_parts[:-1]:
            cur = cur / parent_seg
            if cur.is_symlink():
                raise
            cur.mkdir(exist_ok=True)
        dest = cur / raw_parts[-1]
        try:
            os.symlink(_neutralized_symlink_target(dest), dest)
        except OSError:
            if not dest.exists() and not dest.is_symlink():
                dest.write_text(f"{_OUTSIDE_SYMLINK_PLACEHOLDER}\n", encoding="utf-8")


def _resolve_safe_snapshot_dest(rel_path: str, snap_res: Path) -> tuple[Path, list[str]] | None:
    """Resolve a relative entry path strictly inside ``snap_res`` without traversing symlinked parents."""
    norm_name = rel_path.replace("\\", "/")
    raw_parts = [seg for seg in norm_name.split("/") if seg and seg != "."]
    if not raw_parts or norm_name.startswith("/") or any(seg == ".." for seg in raw_parts):
        return None
    cur = snap_res
    for parent_seg in raw_parts[:-1]:
        cur = cur / parent_seg
        if cur.is_symlink():
            return None
        cur.mkdir(exist_ok=True)
    return cur / raw_parts[-1], raw_parts


def _materialize_snapshot_symlink(
    git_root: Path,
    blob_sha: str,
    rel_path: str,
    snap_res: Path,
    *,
    reserved_names: frozenset[str] | set[str] = frozenset(),
    neutralized_out: set[Path] | None = None,
) -> Path | None:
    """Materialize a Git mode 120000 symlink inside snap_res, replacing outside-pointing targets safely."""
    resolved = _resolve_safe_snapshot_dest(rel_path, snap_res)
    if resolved is None:
        return None
    dest, raw_parts = resolved
    if dest.exists() or dest.is_symlink():
        return None

    safe_target: str | None = None
    if blob_sha and all(ch in "0123456789abcdefABCDEF" for ch in blob_sha):
        with contextlib.suppress(OSError):
            res = subprocess.run(
                ["git", "cat-file", "blob", blob_sha],
                cwd=git_root,
                capture_output=True,
                check=False,
            )
            if res.returncode == 0 and res.stdout is not None:
                raw_target = res.stdout.decode("utf-8", errors="replace")
                if (
                    raw_target
                    and "\x00" not in raw_target
                    and not os.path.isabs(raw_target)
                    and not Path(raw_target).anchor
                    and not raw_target.startswith(("/", "\\"))
                    and not (len(raw_target) >= 2 and raw_target[0].isalpha() and raw_target[1] == ":")
                ):
                    norm_joined = posixpath.normpath(
                        posixpath.join(posixpath.dirname("/".join(raw_parts)), raw_target.replace("\\", "/"))
                    )
                    if norm_joined != ".." and not norm_joined.startswith("../"):
                        resolved_target = _safe_resolve_or_none(dest.parent / raw_target)
                        if resolved_target is not None and resolved_target.is_relative_to(snap_res):
                            safe_target = raw_target
    target = _neutralized_symlink_target(dest, reserved_names=reserved_names) if safe_target is None else safe_target
    symlink_kwargs: dict[str, Any] = {}
    if sys.platform == "win32" and safe_target is not None:
        with contextlib.suppress(OSError):
            symlink_kwargs["target_is_directory"] = (dest.parent / target).is_dir()
    try:
        os.symlink(target, dest, **symlink_kwargs)
    except OSError:
        dest.write_text(f"{_OUTSIDE_SYMLINK_PLACEHOLDER}\n", encoding="utf-8")
        return None
    if safe_target is None and neutralized_out is not None:
        neutralized_out.add(dest)
    return dest


def _unlink_snapshot_symlink(path: Path) -> None:
    """Remove a file or directory symlink inside a materialized snapshot, including Windows directory symlinks."""
    try:
        path.unlink(missing_ok=True)
    except (PermissionError, IsADirectoryError):
        if sys.platform == "win32":
            with contextlib.suppress(FileNotFoundError):
                os.rmdir(path)
        else:
            raise


def _run_git_bytes(git_root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Run a read-only Git command capturing raw bytes."""
    return subprocess.run(args, cwd=git_root, capture_output=True, check=False)


def _materialize_head_snapshot(
    git_root: Path,
    repo_root: Path,
    target_eidos: Path,
    eidos_rel_prefix: str,
    head_ref: str,
    *,
    fail_loudly: bool = False,
) -> tempfile.TemporaryDirectory[str] | None:
    """Materialize `--head` Git commit tree into an isolated TemporaryDirectory without export-ignore omissions."""

    def _fail(reason: str) -> None:
        if fail_loudly:
            raise GitResolutionError(f"Failed to materialize Git snapshot for '{head_ref}': {reason}")
        return None

    if not is_safe_git_ref(head_ref):
        return _fail("invalid head Git reference")
    if not repo_root.is_relative_to(git_root):
        return _fail(f"repository root '{repo_root}' is outside Git root '{git_root}'")
    sub_rel = ""
    if repo_root != git_root:
        sub_rel = str(repo_root.relative_to(git_root)).replace("\\", "/").strip("/")
        if any(ch in sub_rel for ch in ("\x00", "\r", "\n")):
            return _fail("subproject path contains control characters")
    tree_spec = f"{head_ref}:{sub_rel}" if sub_rel else f"{head_ref}^{{tree}}"

    try:
        rev_res = _run_git_bytes(git_root, ["git", "rev-parse", "--verify", "--end-of-options", tree_spec])
        rev_out = (
            rev_res.stdout.decode("utf-8", errors="surrogateescape")
            if isinstance(rev_res.stdout, bytes)
            else str(rev_res.stdout or "")
        )
        tree_sha = rev_out.strip() if rev_res.returncode == 0 else ""
        if not tree_sha or not all(ch in "0123456789abcdefABCDEF" for ch in tree_sha):
            return _fail(f"unable to resolve commit tree '{tree_spec}'")

        ls_res = _run_git_bytes(
            git_root, ["git", "-c", "core.quotePath=false", "ls-tree", "-r", "-z", "--end-of-options", tree_sha]
        )
        if ls_res.returncode != 0:
            return _fail(f"git ls-tree failed for '{tree_spec}'")
    except OSError as exc:
        return _fail(str(exc))

    ls_out = (
        ls_res.stdout.decode("utf-8", errors="surrogateescape")
        if isinstance(ls_res.stdout, bytes)
        else str(ls_res.stdout or "")
    )
    symlinks: list[tuple[str, str]] = []
    gitlinks: list[str] = []
    special_paths: list[str] = []
    for rec in ls_out.split("\0"):
        if not rec or "\t" not in rec:
            continue
        meta, entry_path = rec.split("\t", 1)
        meta_parts = meta.split()
        if len(meta_parts) >= 3:
            mode, osha = meta_parts[0], meta_parts[2]
            if mode == "120000":
                symlinks.append((osha, entry_path))
                special_paths.append(entry_path)
            elif mode == "160000":
                gitlinks.append(entry_path)
                special_paths.append(entry_path)

    tmp_dir = tempfile.TemporaryDirectory(prefix="eidos_head_")
    snap_root = Path(tmp_dir.name)
    snap_res = snap_root.resolve()
    try:
        with tempfile.TemporaryDirectory(prefix="eidos_gitidx_") as idx_tmp:
            idx_env = {
                **os.environ,
                "GIT_INDEX_FILE": str(Path(idx_tmp) / "index"),
                "GIT_LFS_SKIP_SMUDGE": "1",
            }
            cmds: list[tuple[list[str], bytes | None]] = [
                (["git", "read-tree", "--end-of-options", tree_sha], None),
            ]
            if special_paths:
                cmds.append(
                    (
                        ["git", "update-index", "--force-remove", "-z", "--stdin"],
                        "".join(f"{p}\0" for p in special_paths).encode("utf-8", errors="surrogateescape"),
                    )
                )
            checkout_cmd = [
                "git",
                "-c",
                "core.autocrlf=false",
                "-c",
                "filter.lfs.smudge=cat",
                "-c",
                "filter.lfs.required=false",
                "checkout-index",
                "-a",
                "-f",
                f"--prefix={snap_res.as_posix()}/",
            ]
            cmds.append((checkout_cmd, None))
            for cmd, stdin_payload in cmds:
                step_res = subprocess.run(
                    cmd,
                    cwd=git_root,
                    env=idx_env,
                    input=stdin_payload,
                    capture_output=True,
                    check=False,
                )
                if step_res.returncode != 0:
                    tmp_dir.cleanup()
                    step_name = next((t for t in cmd[1:] if not t.startswith("-") and "=" not in t), cmd[1])
                    return _fail(f"git snapshot step '{step_name}' failed")

        for gl_path in gitlinks:
            resolved_gl = _resolve_safe_snapshot_dest(gl_path, snap_res)
            if resolved_gl is not None and not resolved_gl[0].is_symlink():
                resolved_gl[0].mkdir(parents=True, exist_ok=True)

        reserved_by_parent: dict[Path, set[str]] = {}
        for _blob_sha, sym_path in symlinks:
            norm_sym = sym_path.replace("\\", "/")
            sym_parts = [seg for seg in norm_sym.split("/") if seg and seg != "."]
            if not sym_parts or norm_sym.startswith("/") or any(seg == ".." for seg in sym_parts):
                continue
            parent_dir = snap_res.joinpath(*sym_parts[:-1]) if len(sym_parts) > 1 else snap_res
            reserved_by_parent.setdefault(parent_dir, set()).add(sym_parts[-1])

        created_symlinks: list[Path] = []
        neutralized: set[Path] = set()
        for blob_sha, sym_path in symlinks:
            norm_sym = sym_path.replace("\\", "/")
            sym_parts = [seg for seg in norm_sym.split("/") if seg and seg != "."]
            parent_dir = snap_res.joinpath(*sym_parts[:-1]) if len(sym_parts) > 1 else snap_res
            sym_dest = _materialize_snapshot_symlink(
                git_root,
                blob_sha,
                sym_path,
                snap_res,
                reserved_names=reserved_by_parent.get(parent_dir, frozenset()),
                neutralized_out=neutralized,
            )
            if sym_dest is not None:
                created_symlinks.append(sym_dest)

        def _replace_with_neutralized_symlink(sym_dest: Path) -> bool:
            _unlink_snapshot_symlink(sym_dest)
            placeholder = _neutralized_symlink_target(
                sym_dest, reserved_names=reserved_by_parent.get(sym_dest.parent, frozenset())
            )
            try:
                os.symlink(placeholder, sym_dest)
            except OSError:
                sym_dest.write_text("__eidos_outside_symlink__\n", encoding="utf-8")
                return False
            neutralized.add(sym_dest)
            return True

        # Post-verification pass to neutralize multi-hop symlink chains, ELOOP cycles, and non-dangling placeholders.
        for _ in range(len(created_symlinks) + 1):
            to_replace = [
                sym_dest
                for sym_dest in created_symlinks
                if _symlink_needs_neutralization(sym_dest, snap_res, is_neutralized=sym_dest in neutralized)
            ]
            if not to_replace:
                break
            for sym_dest in to_replace:
                _replace_with_neutralized_symlink(sym_dest)

        # Final verification pass confirming zero surviving ELOOP cycles, escapes, or non-dangling placeholders.
        for sym_dest in created_symlinks:
            if not _symlink_needs_neutralization(sym_dest, snap_res, is_neutralized=sym_dest in neutralized):
                continue
            if _replace_with_neutralized_symlink(sym_dest) and _symlink_needs_neutralization(
                sym_dest, snap_res, is_neutralized=True
            ):
                _unlink_snapshot_symlink(sym_dest)
                sym_dest.write_text("__eidos_outside_symlink__\n", encoding="utf-8")
    except OSError as exc:
        tmp_dir.cleanup()
        return _fail(str(exc))

    if target_eidos.is_relative_to(repo_root) and not target_eidos.is_symlink():
        src_cache_db = target_eidos / ".cache" / "index.db"
        snap_eidos = snap_root / eidos_rel_prefix
        if (
            src_cache_db.is_file()
            and not src_cache_db.is_symlink()
            and snap_eidos.is_dir()
            and not snap_eidos.is_symlink()
        ):
            from eidos.core.index.graph.storage import _validate_cache_db_path

            with contextlib.suppress(OSError, ValueError, sqlite3.Error):
                validated_src_db = _validate_cache_db_path(src_cache_db, containment_root=target_eidos)
                dst_cache_dir = snap_eidos / ".cache"
                dst_cache_dir.mkdir(parents=True, exist_ok=True)
                dst_db = dst_cache_dir / "index.db"
                src_uri = f"{validated_src_db.as_uri()}?mode=ro"
                with (
                    contextlib.closing(sqlite3.connect(src_uri, uri=True)) as src_conn,
                    contextlib.closing(sqlite3.connect(dst_db)) as dst_conn,
                ):
                    src_conn.backup(dst_conn)
                    dst_conn.execute("UPDATE indexed_files SET mtime = -1.0;")
                    dst_conn.commit()
    return tmp_dir


def _head_tree_has_symlink(git_root: Path, head_ref: str, sub_prefix: str, rel_target: str) -> bool:
    """Return True if any path segment of ``rel_target`` is a Git symlink (mode 120000) in ``head_ref``."""
    if not is_safe_git_ref(head_ref):
        return False
    parts = [seg for seg in rel_target.replace("\\", "/").split("/") if seg and seg != "."]
    if not parts:
        return False
    check_paths: list[str] = []
    acc: list[str] = [sub_prefix] if sub_prefix else []
    for seg in parts:
        acc.append(seg)
        check_paths.append("/".join(acc))
    if any(any(ch in p for ch in ("\x00", "\r", "\n")) for p in check_paths):
        return False
    check_set = set(check_paths)
    try:
        res = subprocess.run(
            ["git", "-c", "core.quotePath=false", "ls-tree", "-z", "--end-of-options", head_ref, "--", *check_paths],
            cwd=git_root,
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    if res.returncode != 0 or not res.stdout:
        return False
    ls_out = (
        res.stdout.decode("utf-8", errors="surrogateescape") if isinstance(res.stdout, bytes) else str(res.stdout or "")
    )
    for record in ls_out.split("\0"):
        if not record or "\t" not in record:
            continue
        meta, path = record.split("\t", 1)
        mode = meta.split(" ", 1)[0]
        if mode == "120000" and path in check_set:
            return True
    return False


def _load_head_commit_config(
    git_root: Path,
    repo_root: Path,
    eidos_rel_prefix: str,
    head_ref: str,
) -> Any:
    """Load optional <eidos_dir>/eidos.yaml strictly from head_ref via git show (zero working-tree leakage)."""
    from eidos.core.workspace.config import CONFIG_FILENAME, parse_config_yaml_text

    if not is_safe_git_ref(head_ref):
        cfg_env_only, _errs, _sources = parse_config_yaml_text("", repo_root=None)
        return cfg_env_only

    sub_prefix = ""
    if repo_root != git_root and repo_root.is_relative_to(git_root):
        sub_prefix = str(repo_root.relative_to(git_root)).replace("\\", "/").strip("/")
    clean_eidos_rel = eidos_rel_prefix.replace("\\", "/").strip("/")
    parts = [p for p in (sub_prefix, clean_eidos_rel, CONFIG_FILENAME) if p]
    rel_config = "/".join(parts)
    if any(ch in rel_config for ch in ("\x00", "\r", "\n")):
        cfg_env_only, _errs, _sources = parse_config_yaml_text("", repo_root=None)
        return cfg_env_only
    obj_spec = f"{head_ref}:{rel_config}"
    raw_text = ""
    is_valid_blob = True
    try:
        ls_res = subprocess.run(
            ["git", "-c", "core.quotePath=false", "ls-tree", "-z", "--end-of-options", head_ref, "--", rel_config],
            cwd=git_root,
            capture_output=True,
            check=False,
        )
        if ls_res.returncode == 0:
            ls_out = (
                ls_res.stdout.decode("utf-8", errors="surrogateescape")
                if isinstance(ls_res.stdout, bytes)
                else str(ls_res.stdout or "")
            )
            records = [r for r in ls_out.split("\0") if r]
            matched_rec = next((r for r in records if r.split("\t", 1)[-1] == rel_config), "")
            if matched_rec and not matched_rec.startswith(("100644 ", "100755 ")):
                is_valid_blob = False
            elif matched_rec:
                res = subprocess.run(
                    ["git", "show", "--end-of-options", obj_spec, "--"],
                    cwd=git_root,
                    capture_output=True,
                    check=False,
                )
                if res.returncode == 0:
                    if isinstance(res.stdout, bytes):
                        try:
                            raw_text = res.stdout.decode("utf-8")
                        except UnicodeDecodeError:
                            is_valid_blob = False
                    elif isinstance(res.stdout, str):
                        raw_text = res.stdout
    except OSError:
        raw_text = ""

    if not is_valid_blob:
        cfg_env_only, _errs, _sources = parse_config_yaml_text("", repo_root=None)
        return cfg_env_only

    cfg, errs, sources = parse_config_yaml_text(raw_text, repo_root=None)
    if errs:
        return cfg
    if (
        raw_text
        and sources.get("portal.build.out_dir") == "file"
        and _head_tree_has_symlink(git_root, head_ref, sub_prefix, cfg.portal.build.out_dir)
    ):
        cfg_env_only, _e, _s = parse_config_yaml_text("", repo_root=None)
        return cfg_env_only
    return cfg


def _remap_snapshot_str(text: str, snap_root: Path | None) -> str:
    """Replace any temporary snapshot directory prefix with clean repo-relative paths."""
    if snap_root is None or not text:
        return text
    for cand in (snap_root.resolve(), snap_root):
        prefix_posix = cand.as_posix().rstrip("/")
        if prefix_posix:
            text = text.replace(f"{prefix_posix}/", "")
            text = text.replace(prefix_posix, ".")
        prefix_os = str(cand).rstrip("/\\")
        if prefix_os and prefix_os != prefix_posix:
            text = text.replace(f"{prefix_os}\\", "").replace(f"{prefix_os}/", "")
            text = text.replace(prefix_os, ".")
    return text


def _remap_validation_report(report: ValidationReport, snap_root: Path | None) -> None:
    """Normalize schema_errors, broken_references, and warnings in-place so snapshot paths report as repo-relative."""
    if snap_root is None:
        return
    remapped_errors: dict[str, list[str]] = {}
    for err_key, msgs in report.schema_errors.items():
        clean_key = _remap_snapshot_str(str(err_key), snap_root)
        clean_msgs = [_remap_snapshot_str(m, snap_root) for m in msgs]
        remapped_errors.setdefault(clean_key, []).extend(clean_msgs)
    report.schema_errors = remapped_errors
    report.broken_references = [_remap_snapshot_str(ref, snap_root) for ref in report.broken_references]
    report.warnings = [_remap_snapshot_str(warn, snap_root) for warn in report.warnings]


def _remap_boundary_records(records: list[dict[str, Any]], remap_fn: Callable[[str], str]) -> list[dict[str, Any]]:
    """Normalize snapshot paths inside boundary_violations and ratchet_shrink_candidates records."""
    remapped: list[dict[str, Any]] = []
    for rec in records:
        item = dict(rec)
        if isinstance(item.get("spec_path"), str):
            item["spec_path"] = remap_fn(item["spec_path"])
        if isinstance(item.get("evidence"), list):
            item["evidence"] = [remap_fn(str(ev)) for ev in item["evidence"]]
        remapped.append(item)
    return remapped


def _run_git_text(git_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a read-only Git command with explicit UTF-8 decoding (safe on Windows cp1252)."""
    return subprocess.run(
        args,
        cwd=git_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _resolve_range_commit_order(git_root: Path, base_ref: str, head_ref: str) -> tuple[str, dict[str, int]]:
    """Return ``(head_sha, {commit_sha: topo_index})`` for commits in ``base_ref..head_ref``."""
    if not is_safe_git_ref(base_ref) or not is_safe_git_ref(head_ref):
        return "", {}
    try:
        head_res = _run_git_text(
            git_root, ["git", "rev-parse", "--verify", "--end-of-options", f"{head_ref}^{{commit}}"]
        )
        head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""
        if not head_sha:
            return "", {}
        rev_res = _run_git_text(
            git_root, ["git", "rev-list", "--topo-order", "--reverse", "--end-of-options", f"{base_ref}..{head_sha}"]
        )
        if rev_res.returncode != 0:
            return head_sha, {}
        order = {sha.strip(): idx for idx, sha in enumerate(rev_res.stdout.splitlines()) if sha.strip()}
        return head_sha, order
    except OSError:
        return "", {}


def _is_git_ancestor(
    git_root: Path,
    older_sha: str,
    newer_sha: str,
    cache: dict[tuple[str, str], bool],
) -> bool:
    """Return True iff ``older_sha`` is a Git ancestor of (or equal to) ``newer_sha``."""
    if not older_sha or not newer_sha or not is_safe_git_ref(older_sha) or not is_safe_git_ref(newer_sha):
        return False
    if older_sha == newer_sha:
        return True
    key = (older_sha, newer_sha)
    if key in cache:
        return cache[key]
    try:
        res = _run_git_bytes(git_root, ["git", "merge-base", "--is-ancestor", "--end-of-options", older_sha, newer_sha])
        ans = res.returncode == 0
    except OSError:
        ans = False
    cache[key] = ans
    return ans


def _find_delta_apply_commit(
    git_root: Path,
    base_ref: str,
    head_sha: str,
    git_rel_path: str,
    commit_order: dict[str, int],
    *,
    delta_id: str = "",
) -> tuple[str, str] | None:
    """Find the earliest ``(commit_sha, path_at_commit)`` in ``base_ref..head_sha`` where this delta has ``status: applied``."""
    if not git_rel_path or not commit_order:
        return None

    expected_id = (
        delta_id.strip().upper() if delta_id and "/" not in delta_id and not delta_id.lower().endswith(".md") else ""
    )
    if not expected_id:
        with contextlib.suppress(OSError):
            head_blob = _run_git_bytes(git_root, ["git", "show", "--end-of-options", f"{head_sha}:{git_rel_path}"])
            if head_blob.returncode == 0 and head_blob.stdout:
                h_fm, _, _ = extract_frontmatter(head_blob.stdout.decode("utf-8", errors="replace"))
                if isinstance(h_fm, dict) and h_fm.get("id"):
                    expected_id = str(h_fm["id"]).strip().upper()

    def _parse_log_entries(stdout_text: str) -> tuple[list[tuple[str, str]], list[str]]:
        parsed: list[tuple[str, str]] = []
        extra_paths: list[str] = []
        cur_sha = ""
        for line in stdout_text.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("COMMIT:"):
                cur_sha = s[7:].strip()
            elif cur_sha and cur_sha in commit_order:
                parts = [p.strip() for p in s.split("\t") if p.strip()]
                if len(parts) >= 3 and parts[0][:1] in ("R", "C"):
                    parsed.append((cur_sha, parts[2]))
                    extra_paths.extend((parts[1], parts[2]))
                else:
                    p_hit = parts[-1] if len(parts) >= 2 else s
                    parsed.append((cur_sha, p_hit))
                    extra_paths.append(p_hit)
        return parsed, extra_paths

    entries_by_key: dict[tuple[str, str], None] = {}
    candidate_paths: list[str] = [git_rel_path]
    # 1. `--follow -m --name-status` discovers rename source paths even across merges; `--full-history -m` walks full DAG.
    log_base = ["git", "-c", "core.quotePath=false", "log"]
    log_tail = ["--format=COMMIT:%H", "--end-of-options", f"{base_ref}..{head_sha}", "--"]
    for extra_flags, paths in (
        (["--follow", "-m", "--name-status"], [git_rel_path]),
        (["--full-history", "-m", "--name-status"], candidate_paths),
    ):
        with contextlib.suppress(OSError, UnicodeError):
            res = _run_git_text(git_root, [*log_base, *extra_flags, *log_tail, *paths])
            if res.returncode == 0:
                parsed_rows, discovered = _parse_log_entries(res.stdout)
                for sha, path_at_sha in parsed_rows:
                    entries_by_key[(sha, path_at_sha)] = None
                for disc_p in discovered:
                    if disc_p not in candidate_paths:
                        candidate_paths.append(disc_p)

    entries = sorted(entries_by_key.keys(), key=lambda item: commit_order[item[0]])
    for sha, path_at_sha in entries:
        try:
            blob_res = subprocess.run(
                ["git", "show", "--end-of-options", f"{sha}:{path_at_sha}"],
                cwd=git_root,
                capture_output=True,
                check=False,
            )
            if blob_res.returncode != 0 or not blob_res.stdout:
                continue
            fm, _, _ = extract_frontmatter(blob_res.stdout.decode("utf-8", errors="replace"))
            if (
                isinstance(fm, dict)
                and str(fm.get("status") or "").strip().lower() == "applied"
                and (not expected_id or str(fm.get("id") or "").strip().upper() == expected_id)
            ):
                return sha, path_at_sha
        except OSError:
            continue
    return None


def _collect_snapshot_spec_aliases(
    snap_eidos: Path,
    snap_root: Path,
    eidos_rel_prefix: str,
) -> tuple[dict[str, str], dict[str, str]]:
    """Build ``(canon_id_map, child_to_owner)`` from a materialized apply-commit snapshot for deleted-spec matching."""
    from eidos.core.spec.models import FrontmatterModel

    canon_map: dict[str, str] = {}
    child_owner: dict[str, str] = {}
    pref_low = eidos_rel_prefix.lower().strip("/")
    if not snap_eidos.is_dir() or snap_eidos.is_symlink():
        return canon_map, child_owner
    snap_root_res = snap_root.resolve()
    for spec_md in snap_eidos.rglob("*.md"):
        if spec_md.name.lower() == "readme.md" or spec_md.name.startswith("_") or spec_md.is_symlink():
            continue
        try:
            fm, _, _ = extract_frontmatter(spec_md.read_text(encoding="utf-8"))
        except OSError:
            continue
        if not isinstance(fm, dict):
            continue
        vid = str(fm.get("id") or "").strip()
        if not vid:
            continue
        canon_map[vid.upper()] = vid
        try:
            rel = spec_md.resolve().relative_to(snap_root_res).as_posix().lower()
        except (ValueError, OSError, RuntimeError):
            rel = ""
        if rel:
            canon_map[rel] = vid
            if pref_low and rel.startswith(f"{pref_low}/"):
                canon_map[rel[len(pref_low) + 1 :]] = vid
        if str(fm.get("type") or "").strip() != "delta/mutation":
            with contextlib.suppress(ValueError, TypeError):
                mdl = FrontmatterModel.model_validate(fm)
                for inv in mdl.all_invariants():
                    if inv.id:
                        child_owner[str(inv.id).strip().upper()] = vid.upper()
                for dec in mdl.all_decisions():
                    if dec.id:
                        child_owner[str(dec.id).strip().upper()] = vid.upper()
    return canon_map, child_owner


def _canonicalize_delta_target(
    raw_target: str,
    canon_id_map: dict[str, str],
    pref_low_v: str,
    delta_rel: str = "",
    extra_canon: dict[str, str] | None = None,
) -> str:
    """Resolve a SpecDelta target (ID, repo/eidos path, or delta-relative ``../`` path) to a canonical ID or path."""
    from eidos.core.lifecycle.delta_verifier import resolve_delta_target_path

    t = str(raw_target or "").strip()
    if not t:
        return ""
    t_up = t.upper()
    if t_up in canon_id_map:
        return canon_id_map[t_up]
    if extra_canon and t_up in extra_canon:
        return extra_canon[t_up]
    resolved_rel = resolve_delta_target_path(t, delta_rel, eidos_rel_prefix=pref_low_v)
    if resolved_rel is None:
        raw_posix = t.replace("\\", "/")
        return "" if ("/" in raw_posix or raw_posix.lower().endswith(".md")) else t
    norm_t = resolved_rel.lower()
    eidos_rel = norm_t[len(pref_low_v) + 1 :] if pref_low_v and norm_t.startswith(f"{pref_low_v}/") else norm_t
    for cand in (norm_t, eidos_rel):
        if not cand:
            continue
        if cand in canon_id_map:
            return canon_id_map[cand]
        if extra_canon and cand in extra_canon:
            return extra_canon[cand]
    return eidos_rel


def _verify_delta_at_apply_commit(
    ctx: DriftEvalContext,
    *,
    apply_sha: str,
    path_at_sha: str,
    delta_id_str: str,
    df_rel: str,
    range_base: str,
    unres: list[tuple[int, Any, str]],
    decl_muts: list[dict[str, Any]],
    superseded_indices: set[int],
    target_superseded_fn: Callable[[str, str, str, dict[str, str] | None, dict[str, str] | None], bool],
    verify_fn: Callable[..., tuple[bool, str, Any]],
    commit_snap_cache: dict[str, Any],
    snap_alias_cache: dict[str, tuple[dict[str, str], dict[str, str]]],
) -> tuple[list[tuple[int, Any, str]], dict[str, str] | None, dict[str, str] | None]:
    """Materialize ``apply_sha``, resolve deleted-spec aliases, and verify superseded mutations fail-closed."""
    if ctx.git_root is None:
        return unres, None, None
    if apply_sha not in commit_snap_cache:
        commit_snap_cache[apply_sha] = _materialize_head_snapshot(
            ctx.git_root, ctx.repo_root, ctx.eidos_dir, ctx.eidos_rel_prefix, apply_sha
        )
    snap_obj = commit_snap_cache[apply_sha]
    if snap_obj is None:
        return unres, None, None
    snap_root_ac = Path(snap_obj.name)
    snap_eidos_ac = snap_root_ac / ctx.eidos_rel_prefix
    rel_in_repo = path_at_sha
    if ctx.git_sub_prefix and rel_in_repo.startswith(f"{ctx.git_sub_prefix}/"):
        rel_in_repo = rel_in_repo[len(ctx.git_sub_prefix) + 1 :]
    eff_delta_rel = rel_in_repo or df_rel
    snap_canon: dict[str, str] | None = None
    snap_child: dict[str, str] | None = None
    if len(superseded_indices) < len(unres):
        if apply_sha not in snap_alias_cache:
            snap_alias_cache[apply_sha] = _collect_snapshot_spec_aliases(
                snap_eidos_ac, snap_root_ac, ctx.eidos_rel_prefix
            )
        snap_canon, snap_child = snap_alias_cache[apply_sha]
        for m_idx, fm_item, _reason in unres:
            if m_idx not in superseded_indices and target_superseded_fn(
                str(fm_item.target), eff_delta_rel, apply_sha, snap_canon, snap_child
            ):
                superseded_indices.add(m_idx)
    if not superseded_indices:
        return unres, snap_canon, snap_child
    snap_delta_path = snap_root_ac / rel_in_repo
    lookup_ac = str(snap_delta_path) if snap_delta_path.is_file() else delta_id_str
    _ok_ac, _msg_ac, rep_ac = verify_fn(
        snap_eidos_ac,
        lookup_ac,
        git_repo_root=ctx.git_root,
        snapshot_root=snap_root_ac,
        git_sub_prefix=ctx.git_sub_prefix,
        head_ref=apply_sha,
        base_ref=range_base,
    )
    if rep_ac is None:
        return unres, snap_canon, snap_child
    snap_decl_muts: list[dict[str, Any]] = []
    if rep_ac.delta_file.is_file():
        with contextlib.suppress(OSError):
            s_fm, _, _ = extract_frontmatter(rep_ac.delta_file.read_text(encoding="utf-8"))
            if isinstance(s_fm, dict) and isinstance(s_fm.get("mutations"), list):
                snap_decl_muts = [m for m in s_fm["mutations"] if isinstance(m, dict)]
    remaining = [
        (m_idx, fm_item, reason)
        for m_idx, fm_item, reason in unres
        if not (
            m_idx in superseded_indices
            and m_idx < len(rep_ac.mutations)
            and m_idx < len(snap_decl_muts)
            and m_idx < len(decl_muts)
            and snap_decl_muts[m_idx] == decl_muts[m_idx]
            and rep_ac.mutations[m_idx].verified
        )
    ]
    return remaining, snap_canon, snap_child


def _cleanup_snapshot_tmpdir(snap_obj: Any, eidos_rel_prefix: str) -> None:
    """Evict any cached ArchitecturalIndex for ``snap_obj``, close its SQLite handle, and delete the tempdir."""
    import eidos.core.index.graph.graph_index as gi

    if snap_obj is None:
        return
    snap_root = Path(snap_obj.name)
    snap_eidos = snap_root / eidos_rel_prefix
    snap_key = _safe_resolve_or_none(snap_eidos) or snap_eidos
    with gi._INDEX_LOCK:
        snap_idx = gi._INDEX_INSTANCES.pop(snap_key, None)
        if gi._INDEX_INSTANCE is not None and (gi._INDEX_INSTANCE is snap_idx or gi._INDEX_INSTANCE.root == snap_root):
            snap_idx = snap_idx or gi._INDEX_INSTANCE
            gi._INDEX_INSTANCE = None
    if snap_idx is not None:
        snap_idx.close()
    with contextlib.suppress(OSError):
        snap_obj.cleanup()


@dataclass(frozen=True)
class DriftEvalContext:
    """Immutable evaluation context binding isolated commit-snapshot or working-tree roots for drift stages."""

    repo_root: Path
    raw_repo_root: Path
    eidos_dir: Path
    raw_eidos_dir: Path
    eval_root: Path
    eval_eidos: Path
    eval_config_root: Path
    eval_config_eidos: Path
    snap_root: Path | None
    git_root: Path | None
    git_sub_prefix: str
    eidos_rel_prefix: str
    system_spec_paths: tuple[str, str]
    base_ref: str | None
    resolved_base_ref: str | None
    resolved_merge_base: str | None
    head_ref: str
    effective_uncommitted: bool
    effective_strict: bool
    eval_config: Any
    eval_config_errors: tuple[str, ...]
    repo_config_override: Any
    workspace: Any
    eidos_symlink_or_escape: bool
    eidos_dir_error: str
    idx: Any = None
    _fetch_versions_fn: Callable[[str], tuple[str | None, str | None]] | None = None

    @property
    def is_snapshot(self) -> bool:
        """True when evaluating an isolated materialized Git commit snapshot."""
        return self.snap_root is not None

    @property
    def snap_git_root(self) -> Path | None:
        """Git repository root to pass to read-only helpers when evaluating a snapshot, else None."""
        return self.repo_root if self.snap_root is not None else None

    @property
    def snap_source_ref(self) -> str | None:
        """Git ref to pass to read-only helpers when evaluating a snapshot, else None."""
        return self.head_ref if self.snap_root is not None else None

    def remap_path(self, text: str) -> str:
        """Replace temporary snapshot directory prefixes in ``text`` with clean repo-relative paths."""
        return _remap_snapshot_str(text, self.snap_root)

    def remap_validation_report(self, report: ValidationReport) -> None:
        """Normalize snapshot paths inside a ``ValidationReport`` in place."""
        _remap_validation_report(report, self.snap_root)

    def remap_boundary_records(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Normalize snapshot paths inside boundary violation and ratchet shrink records."""
        return _remap_boundary_records(records, self.remap_path)

    def fetch_versions(self, rel_path: str) -> tuple[str | None, str | None]:
        """Fetch ``(old_content, new_content)`` for ``rel_path`` through the bound version cache."""
        if self._fetch_versions_fn is None:
            raise RuntimeError("DriftEvalContext has no version fetcher bound")
        return self._fetch_versions_fn(rel_path)

    def build_eval_workspace(self) -> Any:
        """Construct the ``WorkspaceContext`` scoped to ``eval_root`` / ``eval_eidos`` for validation."""
        from eidos.core.workspace.project import WorkspaceContext

        return WorkspaceContext(
            raw_eidos_dir=self.eval_config_eidos,
            resolved_eidos_dir=self.eval_eidos,
            raw_repo_root=self.eval_config_root,
            resolved_repo_root=self.eval_root,
            git_root=self.git_root,
            eidos_rel_prefix=self.eidos_rel_prefix,
            repo_config=self.eval_config,
            config_errors=self.eval_config_errors,
            nested_prefixes=(
                self.workspace.nested_prefixes if (self.workspace is not None and self.snap_root is None) else ()
            ),
            head_ref=self.head_ref,
            base_ref=self.resolved_base_ref or self.base_ref,
            is_symlink_or_escape=self.eidos_symlink_or_escape,
            containment_error=self.eidos_dir_error or None,
        )


def _has_eidos_onboarding(eval_root: Path) -> bool:
    """Return True if Eidos Agent Skills or root `skills-lock.json` Eidos entry exist directly in eval_root."""
    from eidos.plugin.version import has_eidos_skills_lock_entry, has_installed_eidos_skill

    return has_eidos_skills_lock_entry(eval_root) or has_installed_eidos_skill(eval_root, resolve_git_root=False)


def _validate_onboarding_governance(
    *,
    onboarding_files: list[str],
    repo_root: Path,
    eval_root: Path,
    effective_uncommitted: bool,
    fetch_versions_fn: Any,
    validation_report: ValidationReport,
) -> bool:
    """Validate modified onboarding governance artifacts (AGENTS.md, CLAUDE.md, SKILL.md)."""
    if not onboarding_files:
        return False

    from eidos.plugin.managed_block import (
        _mask_fenced_code_blocks,
        _opt_out_re,
        find_managed_block,
        read_managed_block,
    )

    def _has_opt_out(text: str | None, name: str) -> bool:
        if not text:
            return False
        return bool(_opt_out_re(name).search(_mask_fenced_code_blocks(text.removeprefix("\ufeff"))))

    onboarding_drift = False
    repo_has_onboarding = _has_eidos_onboarding(eval_root)
    norm_eval_root = Path(os.path.normpath(str(eval_root)))
    eval_root_res = _safe_resolve_or_none(eval_root) or eval_root

    for ob_raw in onboarding_files:
        ob_p = Path(ob_raw)
        if ob_p.is_absolute():
            resolved_ob = _safe_resolve_or_none(ob_p)
            try:
                ob_rel = (resolved_ob or ob_p).relative_to(repo_root).as_posix()
            except ValueError:
                ob_rel = ob_p.as_posix()
        else:
            ob_rel = ob_p.as_posix()

        old_ob, new_ob = fetch_versions_fn(ob_raw)
        disk_ob = eval_root / ob_rel
        norm_disk_ob = Path(os.path.normpath(str(disk_ob)))
        is_unsafe_ob = not norm_disk_ob.is_relative_to(norm_eval_root)
        if not is_unsafe_ob:
            with contextlib.suppress(OSError):
                is_unsafe_ob = disk_ob.is_symlink() or find_symlink_ancestor(disk_ob, repo_root=eval_root) is not None
        if is_unsafe_ob:
            validation_report.schema_errors.setdefault(ob_rel, []).append(
                f"Onboarding artifact '{ob_rel}' traverses a symbolic link or escapes repository root."
            )
            onboarding_drift = True
            continue
        disk_ob_safe_file = False
        disk_text: str | None = None
        with contextlib.suppress(OSError):
            if disk_ob.is_file():
                resolved_disk_ob = _safe_resolve_or_none(disk_ob)
                if resolved_disk_ob is not None and resolved_disk_ob.is_relative_to(eval_root_res):
                    disk_ob_safe_file = True
                    disk_text = disk_ob.read_text(encoding="utf-8", errors="replace")
        if new_ob is None and effective_uncommitted and disk_text is not None:
            new_ob = disk_text

        low_rel = ob_rel.lower()
        if low_rel == "agents.md":
            had_managed_block = bool(old_ob and "<!-- eidos:begin agents-md" in old_ob)
            eff_text = new_ob if new_ob is not None else disk_text
            has_agents_marker = bool(
                eff_text
                and (
                    "eidos:begin agents-md" in eff_text
                    or "eidos:end agents-md" in eff_text
                    or _AGENTS_MD_MARKER_RE.search(eff_text)
                )
            )
            if not (repo_has_onboarding or had_managed_block or has_agents_marker):
                continue
            if _has_opt_out(eff_text, "agents-md"):
                continue
            try:
                if disk_ob_safe_file and (new_ob is None or disk_text == new_ob):
                    block = read_managed_block(disk_ob, "agents-md")
                elif eff_text is not None:
                    block = find_managed_block(eff_text.removeprefix("\ufeff"), "agents-md")
                else:
                    block = None
            except ValueError as exc:
                validation_report.schema_errors.setdefault(ob_rel, []).append(
                    f"Root AGENTS.md managed block is malformed ({exc}). Repair the broken markers manually or add '<!-- eidos:agents-md off -->'."
                )
                onboarding_drift = True
                continue
            if (
                block is None
                and eff_text is not None
                and _AGENTS_MD_MARKER_RE.search(_mask_fenced_code_blocks(eff_text.removeprefix("\ufeff")))
            ):
                validation_report.schema_errors.setdefault(ob_rel, []).append(
                    "Root AGENTS.md managed block is malformed (incomplete or unclosed '<!-- eidos:begin/end agents-md ... -->' marker). Repair the broken markers manually or add '<!-- eidos:agents-md off -->'."
                )
                onboarding_drift = True
            elif repo_has_onboarding and (block is None or not block.inner.strip()):
                validation_report.schema_errors.setdefault(ob_rel, []).append(
                    "Root AGENTS.md is missing a valid non-empty '<!-- eidos:begin agents-md ... -->' managed block. Restore via 'eidos init --force' or add '<!-- eidos:agents-md off -->'."
                )
                onboarding_drift = True

        elif low_rel.endswith("/skill.md"):
            if not repo_has_onboarding:
                continue
            eff_skill = new_ob if new_ob is not None else (disk_text if effective_uncommitted else None)
            if eff_skill is not None:
                fm_sk, _, fm_err = extract_frontmatter(eff_skill)
                sk_name = fm_sk.get("name") if isinstance(fm_sk, dict) else None
                sk_desc = fm_sk.get("description") if isinstance(fm_sk, dict) else None
                if (
                    fm_err
                    or not isinstance(fm_sk, dict)
                    or not isinstance(sk_name, str)
                    or not sk_name.strip()
                    or not isinstance(sk_desc, str)
                    or not sk_desc.strip()
                ):
                    validation_report.schema_errors.setdefault(ob_rel, []).append(
                        "Modified Agent Skill file is missing valid YAML frontmatter ('name' and 'description')."
                    )
                    onboarding_drift = True
            else:
                from eidos.plugin.version import (
                    _EXCLUDED_SKILL_ROOT_DIRS,
                    EIDOS_SKILL_NAMES,
                    has_eidos_skills_lock_entry,
                )

                ob_parts = Path(ob_rel).parts
                is_eidos_skill = (
                    len(ob_parts) >= 4
                    and ob_parts[0].startswith(".")
                    and ob_parts[0] not in _EXCLUDED_SKILL_ROOT_DIRS
                    and ob_parts[1] == "skills"
                    and ob_parts[2] in EIDOS_SKILL_NAMES
                )
                if is_eidos_skill and has_eidos_skills_lock_entry(eval_root, skill_name=ob_parts[2]):
                    validation_report.schema_errors.setdefault(ob_rel, []).append(
                        f"Installed Eidos Agent Skill file was deleted while 'skills-lock.json' still tracks '{ob_parts[2]}'."
                    )
                    onboarding_drift = True

        elif low_rel == "claude.md":
            from eidos.plugin.version import EIDOS_SKILL_NAMES

            had_claude = bool(old_ob and "<!-- eidos:begin claude-import" in old_ob)
            claude_active = any((eval_root / ".claude" / "skills" / name).exists() for name in EIDOS_SKILL_NAMES)
            eff_claude = new_ob if new_ob is not None else disk_text
            has_claude_marker = bool(
                eff_claude
                and (
                    "eidos:begin claude-import" in eff_claude
                    or "eidos:end claude-import" in eff_claude
                    or _CLAUDE_IMPORT_MARKER_RE.search(eff_claude)
                )
            )
            if not (had_claude or claude_active or has_claude_marker):
                continue
            if _has_opt_out(eff_claude, "agents-md") or _has_opt_out(eff_claude, "claude-import"):
                continue
            try:
                c_block = (
                    read_managed_block(disk_ob, "claude-import")
                    if disk_ob_safe_file and (new_ob is None or disk_text == new_ob)
                    else (
                        find_managed_block(eff_claude.removeprefix("\ufeff"), "claude-import")
                        if eff_claude is not None
                        else None
                    )
                )
            except ValueError as exc:
                validation_report.schema_errors.setdefault(ob_rel, []).append(
                    f"Root CLAUDE.md managed block is malformed ({exc})."
                )
                onboarding_drift = True
                continue
            if (
                c_block is None
                and eff_claude is not None
                and _CLAUDE_IMPORT_MARKER_RE.search(_mask_fenced_code_blocks(eff_claude.removeprefix("\ufeff")))
            ):
                validation_report.schema_errors.setdefault(ob_rel, []).append(
                    "Root CLAUDE.md managed block is malformed (incomplete or unclosed '<!-- eidos:begin/end claude-import ... -->' marker)."
                )
                onboarding_drift = True
            elif (
                had_claude
                and claude_active
                and (c_block is None or not c_block.inner.strip())
                and "@AGENTS.md" not in (eff_claude or "")
            ):
                validation_report.schema_errors.setdefault(ob_rel, []).append(
                    "Root CLAUDE.md wiped its 'claude-import' (@AGENTS.md) managed block while Claude skills are active."
                )
                onboarding_drift = True

    return onboarding_drift
