"""Shared CLI primitives: the Rich console, help-panel names, path normalization, and workspace facade (CMP-CLI-APP)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import orjson
import typer
from rich.console import Console
from rich.markup import escape

if TYPE_CHECKING:
    from eidos.cli._workspace import (
        CliWorkspace as CliWorkspace,
    )
    from eidos.cli._workspace import (
        _is_repo_named_eidos as _is_repo_named_eidos,
    )
    from eidos.cli._workspace import (
        _resolve_cli_config_roots as _resolve_cli_config_roots,
    )
    from eidos.cli._workspace import (
        _resolve_hint_file_eidos_dir as _resolve_hint_file_eidos_dir,
    )
    from eidos.cli._workspace import (
        discover_workspace_eidos_dirs as discover_workspace_eidos_dirs,
    )
    from eidos.cli._workspace import (
        ensure_single_subproject_hints as ensure_single_subproject_hints,
    )
    from eidos.cli._workspace import (
        format_rel_eidos_paths as format_rel_eidos_paths,
    )
    from eidos.cli._workspace import (
        has_eidos_markers as has_eidos_markers,
    )
    from eidos.cli._workspace import (
        load_cli_repo_config as load_cli_repo_config,
    )
    from eidos.cli._workspace import (
        load_cli_repo_config_with_sources as load_cli_repo_config_with_sources,
    )
    from eidos.cli._workspace import (
        reject_symlinked_cli_eidos_dir as reject_symlinked_cli_eidos_dir,
    )
    from eidos.cli._workspace import (
        require_cli_eidos_dir as require_cli_eidos_dir,
    )
    from eidos.cli._workspace import (
        resolve_cli_eidos_dir as resolve_cli_eidos_dir,
    )
    from eidos.cli._workspace import (
        resolve_cli_repo_root as resolve_cli_repo_root,
    )
    from eidos.cli._workspace import (
        resolve_cli_spec_target_and_dir as resolve_cli_spec_target_and_dir,
    )
    from eidos.cli._workspace import (
        resolve_cli_workspace as resolve_cli_workspace,
    )
    from eidos.cli._workspace import (
        resolve_eidos_rel_prefix as resolve_eidos_rel_prefix,
    )
    from eidos.cli._workspace import (
        resolve_git_diff_workspace_eidos_dirs as resolve_git_diff_workspace_eidos_dirs,
    )
    from eidos.cli._workspace import (
        resolve_hint_eidos_dirs as resolve_hint_eidos_dirs,
    )
    from eidos.cli._workspace import (
        resolve_uncommitted_workspace_eidos_dirs as resolve_uncommitted_workspace_eidos_dirs,
    )
    from eidos.cli._workspace import (
        route_git_diff_subproject as route_git_diff_subproject,
    )
    from eidos.cli._workspace import (
        route_git_diff_workspaces as route_git_diff_workspaces,
    )

PANEL_SETUP = "Setup & Workspace"
PANEL_GOVERNANCE = "Governance & Verification"
PANEL_SPECS = "Living Catalog & Mutations"
PANEL_KNOWLEDGE = "Knowledge Graph & AI Context"
PANEL_PORTAL = "Living Web Portal"
PANEL_PLUGINS = "Agent Ecosystem & Plugins"

console = Console()

_WORKSPACE_REEXPORTS: frozenset[str] = frozenset(
    {
        "CliWorkspace",
        "_is_repo_named_eidos",
        "_resolve_cli_config_roots",
        "_resolve_hint_file_eidos_dir",
        "discover_workspace_eidos_dirs",
        "ensure_single_subproject_hints",
        "format_rel_eidos_paths",
        "has_eidos_markers",
        "load_cli_repo_config",
        "load_cli_repo_config_with_sources",
        "reject_symlinked_cli_eidos_dir",
        "require_cli_eidos_dir",
        "resolve_cli_eidos_dir",
        "resolve_cli_repo_root",
        "resolve_cli_spec_target_and_dir",
        "resolve_cli_workspace",
        "resolve_eidos_rel_prefix",
        "resolve_git_diff_workspace_eidos_dirs",
        "resolve_hint_eidos_dirs",
        "resolve_uncommitted_workspace_eidos_dirs",
        "route_git_diff_subproject",
        "route_git_diff_workspaces",
    }
)


MAX_SAFE_CLI_INT: int = 9007199254740991
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def _sanitize_utf8_text(text: str) -> str:
    """Replace unencodable lone surrogate code points (e.g. from surrogateescape paths) with U+FFFD."""
    return _SURROGATE_RE.sub("\ufffd", text) if _SURROGATE_RE.search(text) else text


def echo_json(payload: Any) -> None:
    """Emit machine-readable UTF-8 JSON to stdout without Rich ANSI formatting."""
    try:
        rendered = orjson.dumps(
            payload,
            option=orjson.OPT_INDENT_2 | orjson.OPT_NON_STR_KEYS,
            default=str,
        ).decode("utf-8")
    except TypeError:
        rendered = _sanitize_utf8_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    typer.echo(rendered)


def fail_cli(
    message: str,
    *,
    json_output: bool = False,
    label: str = "Error",
    exit_code: int = 1,
    extra_json: dict[str, Any] | None = None,
) -> NoReturn:
    """Emit a structured JSON error or Rich markup-escaped terminal error and abort with ``typer.Exit``."""
    if json_output:
        payload: dict[str, Any] = {"error": message}
        if extra_json:
            payload.update(extra_json)
        echo_json(payload)
    else:
        console.print(
            f"[bold red]{escape(_sanitize_utf8_text(label))}:[/bold red] {escape(_sanitize_utf8_text(message))}",
            soft_wrap=True,
        )
    raise typer.Exit(code=exit_code)


def _validate_positive_cli_int(value: int, option_name: str, *, json_output: bool = False) -> None:
    """Fail closed with exit code 1 when a bounded positive CLI integer falls outside ``1..MAX_SAFE_CLI_INT``."""
    if value < 1 or value > MAX_SAFE_CLI_INT:
        fail_cli(
            f"Invalid {option_name} '{value}'. Expected an integer between 1 and {MAX_SAFE_CLI_INT}.",
            json_output=json_output,
        )


def _validate_cli_env_config(*, json_output: bool = False) -> Any:
    """Validate ambient ``EIDOS_*`` environment overrides fail-closed, returning the resolved default config."""
    from eidos.core.workspace.config import ConfigValidationError, parse_config_yaml_text

    cfg, errors, _sources = parse_config_yaml_text("")
    if errors:
        exc = ConfigValidationError(errors, config_path=None)
        fail_cli(
            str(exc),
            json_output=json_output,
            label="Configuration Error",
            extra_json={"errors": list(exc.errors)},
        )
    return cfg


def _get_current_cli_context() -> Any:
    """Return the active Typer/Click execution context, supporting both Typer 0.27+ vendored _click and click."""
    try:
        from typer._click.globals import get_current_context
    except ImportError:  # pragma: no cover - fallback for older Typer < 0.27 with standalone click
        import click  # type: ignore[import-not-found]

        get_current_context = click.get_current_context
    return get_current_context(silent=True)


def is_cli_param_explicit(param_name: str) -> bool:
    """Return True when ``param_name`` was explicitly passed on the command line."""
    ctx = _get_current_cli_context()
    if ctx is None:
        return False
    source = ctx.get_parameter_source(param_name)
    return source is not None and getattr(source, "name", None) == "COMMANDLINE"


def resolve_param_from_config(param_name: str, cli_value: Any, config_value: Any) -> Any:
    """Return ``cli_value`` if passed explicitly on the CLI (or outside Click/Typer context), else ``config_value``."""
    ctx = _get_current_cli_context()
    if ctx is None:
        return cli_value
    source = ctx.get_parameter_source(param_name)
    if source is not None and getattr(source, "name", None) == "COMMANDLINE":
        return cli_value
    return config_value


def validate_git_diff_flags(
    *,
    uncommitted: bool,
    base: str | None,
    head: str,
    allow_standalone_head: bool = False,
    json_output: bool = False,
    extra_json: dict[str, Any] | None = None,
) -> None:
    """Fail closed on conflicting ``--uncommitted`` / ``--base`` / ``--head`` or standalone ``--head`` CLI flags."""
    head_explicit = is_cli_param_explicit("head") or (head != "HEAD")
    if uncommitted and base is not None:
        fail_cli(
            "Cannot combine --uncommitted with --base; pass either --uncommitted or --base <ref>.",
            json_output=json_output,
            extra_json=extra_json,
        )
    if uncommitted and head_explicit:
        fail_cli(
            "Cannot combine --uncommitted with --head; --head only applies to commit-range diffs.",
            json_output=json_output,
            extra_json=extra_json,
        )
    if not allow_standalone_head and head_explicit and base is None:
        fail_cli(
            "--head requires --base <ref> to specify a commit range.",
            json_output=json_output,
            extra_json=extra_json,
        )


@contextlib.contextmanager
def cli_error_boundary(
    *,
    json_output: bool = False,
    label: str = "Error",
    extra_json: dict[str, Any] | None = None,
    passthrough: tuple[type[BaseException], ...] = (),
):
    """Convert storage, IO, and runtime failures into structured JSON or Rich CLI errors via ``fail_cli``."""
    import sqlite3

    try:
        yield
    except (typer.Exit, typer.Abort):
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError, OverflowError) as exc:
        if passthrough and isinstance(exc, passthrough):
            raise
        fail_cli(str(exc), json_output=json_output, label=label, extra_json=extra_json)


def prefix_project_item(rel_prefix: str, item: Any) -> Any:
    """Prefix a diagnostic item with ``[rel_prefix]`` when ``rel_prefix`` names a nested monorepo sub-project."""
    if rel_prefix in ("", "."):
        return item
    return f"[{rel_prefix}] {item}"


def prefix_project_path(rel_prefix: str, path_val: str) -> str:
    """Prefix a repo-relative file path with ``rel_prefix/`` when ``rel_prefix`` names a nested monorepo sub-project."""
    if rel_prefix in ("", "."):
        return path_val
    return f"{rel_prefix}/{path_val}"


_GLOB_MAGIC_CHARS = frozenset("*?[{")


def _strip_glob_prefix(raw: str) -> str:
    """Return the static leading directory prefix of a path or glob pattern."""
    norm = raw.strip().replace("\\", "/")
    if not any(ch in norm for ch in _GLOB_MAGIC_CHARS):
        return norm
    lead_slash = "//" if norm.startswith("//") else ("/" if norm.startswith("/") else "")
    prefix_segs: list[str] = []
    for seg in norm.split("/"):
        if not seg:
            continue
        if any(ch in seg for ch in _GLOB_MAGIC_CHARS):
            break
        prefix_segs.append(seg)
    if not prefix_segs:
        return ""
    joined = f"{lead_slash}{'/'.join(prefix_segs)}"
    if len(prefix_segs) == 1 and len(prefix_segs[0]) == 2 and prefix_segs[0][1] == ":":
        return f"{joined}/"
    return joined


def _lexical_abs_path(raw_path: Path, base_dir: Path) -> Path:
    """Normalize a path lexically against ``base_dir`` without dereferencing leaf symlinks."""
    combined = raw_path if raw_path.is_absolute() else (base_dir / raw_path)
    return Path(os.path.normpath(str(combined)))


DEFAULT_WORKSPACE_PATH_HELP: str = "Path to eidos specifications directory (defaults to ./eidos)."


def workspace_path_option(help_text: str = DEFAULT_WORKSPACE_PATH_HELP) -> Any:
    """Return a uniform Typer ``--path``/``-p`` option defaulting to ``None`` with ``readable=False``.

    Disabling Click's eager readability check ensures unreadable ``eidos/`` directories (e.g. ``chmod 000``)
    enter ``resolve_cli_workspace`` and ``cli_error_boundary`` instead of aborting with exit code 2 and empty stdout.
    """
    return typer.Option(
        None,
        "--path",
        "-p",
        help=help_text,
        readable=False,
    )


def _safe_exists(path: Path) -> bool:
    """Return ``path.exists()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.exists()
    return False


def _safe_is_dir(path: Path) -> bool:
    """Return ``path.is_dir()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.is_dir()
    return False


def _safe_is_file(path: Path) -> bool:
    """Return ``path.is_file()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.is_file()
    return False


def _safe_is_symlink(path: Path) -> bool:
    """Return ``path.is_symlink()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.is_symlink()
    return False


def _safe_resolve_or_none(path: Path) -> Path | None:
    """Resolve ``path`` safely, returning ``None`` on ``OSError``, ``RuntimeError``, ``ValueError``, or symlink loops."""
    from eidos.core.workspace.project import _has_symlink_loop

    with contextlib.suppress(OSError, RuntimeError, ValueError):
        if not _has_symlink_loop(path):
            return path.resolve()
    return None


def _safe_resolve(path: Path) -> Path:
    """Resolve ``path`` safely, falling back to ``path`` without raising on ``OSError``, ``RuntimeError``, or symlink loops."""
    resolved = _safe_resolve_or_none(path)
    return resolved if resolved is not None else path


def _nearest_existing_dir_depth(base_dir: Path, rel_parents: list[Path]) -> int:
    """Return the path-part depth of the deepest existing ancestor directory in ``rel_parents`` under ``base_dir``."""
    for parent in rel_parents:
        if _safe_is_dir(base_dir / parent):
            return len(parent.parts)
    return 0


def get_global_cli_path() -> Path | None:
    """Return the root-level global ``--path`` / ``-p`` option from the active Click/Typer context, if set."""
    ctx = _get_current_cli_context()
    if ctx is None:
        return None
    root_ctx = ctx.find_root()
    if isinstance(root_ctx.obj, dict):
        val = root_ctx.obj.get("global_path")
        if isinstance(val, Path):
            return val
    return None


def _is_subcommand_cli_path(target_path: Path | None, param_name: str = "path") -> bool:
    """Return True when the active subcommand explicitly received its own path parameter on the CLI."""
    ctx = _get_current_cli_context()
    if ctx is not None:
        for cand_name in dict.fromkeys((param_name, "target_path", "path")):
            if cand_name in getattr(ctx, "params", {}):
                source = ctx.get_parameter_source(cand_name)
                if source is not None:
                    return getattr(source, "name", None) == "COMMANDLINE"
    return target_path is not None and target_path != Path("eidos")


def is_explicit_cli_path(target_path: Path | None, param_name: str = "path") -> bool:
    """Return True when either the subcommand path parameter or the global root ``-p``/``--path`` was explicitly passed."""
    return _is_subcommand_cli_path(target_path, param_name=param_name) or (get_global_cli_path() is not None)


def _has_cli_glob_magic(path_str: str) -> bool:
    """Return True when ``path_str`` contains glob wildcards or a multi-option ``{a,b}`` brace group."""
    from eidos.core.workspace.project import has_brace_glob

    return any(ch in path_str for ch in "*?[") or has_brace_glob(path_str)


def _escape_glob_brackets(pattern: str) -> str:
    """Escape paired ``[...]`` segments as ``[[]...]`` so ``Path.glob`` matches literal ``[id]`` route folders."""
    return re.sub(r"\[(?=[^\]]*\])", "[[]", pattern)


def _dir_matches_glob_variants(base_dir: Path, variants: list[str], *, want_files: bool) -> bool:
    """Return True if any brace-expanded ``variant`` matches an existing file or directory under ``base_dir``."""
    from eidos.core.workspace.project import _glob_with_py312_recursive_star

    pred = _safe_is_file if want_files else _safe_is_dir
    for variant in variants:
        if not any(ch in variant for ch in ("*", "?")) and pred(base_dir / variant):
            return True
        matches = [p for p in _glob_with_py312_recursive_star(base_dir, variant) if pred(p)]
        if not matches and "[" in variant and any(ch in variant for ch in ("*", "?")):
            escaped = _escape_glob_brackets(variant)
            if escaped != variant:
                matches = [p for p in _glob_with_py312_recursive_star(base_dir, escaped) if pred(p)]
        if matches:
            return True
    return False


def normalize_cli_repo_paths(
    raw_paths: list[str],
    repo_root: Path,
    *,
    allow_cwd_glob_fallback: bool = False,
) -> list[str]:
    """Normalize CLI file paths and glob patterns relative to ``repo_root`` (POSIX style)."""
    from eidos.core.workspace.project import expand_brace_globs, normalize_repo_rel_path

    if not raw_paths:
        return []
    resolved_root = _safe_resolve_or_none(repo_root) or Path(os.path.normpath(str(repo_root)))
    cwd_resolved = _safe_resolve(Path.cwd())
    normalized: list[str] = []
    for raw_f in raw_paths:
        clean_raw = raw_f.strip()
        if not clean_raw:
            continue
        clean_posix = clean_raw.replace("\\", "/")
        p_f = Path(clean_posix)
        if not p_f.is_absolute() and not _safe_exists(resolved_root / clean_posix) and _safe_exists(cwd_resolved / p_f):
            abs_cwd_cand = _safe_resolve_or_none(cwd_resolved / p_f)
            if abs_cwd_cand is not None and abs_cwd_cand.is_relative_to(resolved_root):
                norm_early, escaped_early = normalize_repo_rel_path(
                    cwd_resolved / p_f,
                    repo_root=resolved_root,
                    reject_escaping_symlinks=True,
                    preserve_contained_symlinks=True,
                )
                if not escaped_early:
                    normalized.append(norm_early or ".")
                else:
                    normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
                continue
        if _has_cli_glob_magic(clean_raw):
            if (
                "{" in clean_posix
                and "}" in clean_posix
                and cwd_resolved != resolved_root
                and resolved_root.is_relative_to(cwd_resolved)
            ):
                rel_sub = resolved_root.relative_to(cwd_resolved).as_posix()
                cwd_pfx = f"{cwd_resolved.as_posix().rstrip('/')}/"
                case_fold = sys.platform == "win32"
                cwd_pfx_cmp = cwd_pfx.lower() if case_fold else cwd_pfx
                rel_sub_cmp = rel_sub.lower() if case_fold else rel_sub
                raw_lead = _strip_glob_prefix(clean_posix)
                raw_lead_cmp = raw_lead.lower() if case_fold else raw_lead
                if raw_lead_cmp.startswith(cwd_pfx_cmp):
                    raw_lead = raw_lead[len(cwd_pfx) :]
                static_lead = raw_lead.strip("/")
                static_lead_cmp = static_lead.lower() if case_fold else static_lead
                if not (static_lead_cmp == rel_sub_cmp or static_lead_cmp.startswith(f"{rel_sub_cmp}/")):
                    _, escaped_brace = normalize_repo_rel_path(
                        clean_posix,
                        repo_root=cwd_resolved if Path(clean_posix).is_absolute() else None,
                    )
                    if not escaped_brace:
                        brace_variants = expand_brace_globs(clean_posix)

                        def _variant_rel_to_cwd(
                            v: str,
                            _pfx: str = cwd_pfx,
                            _pfx_cmp: str = cwd_pfx_cmp,
                            _fold: bool = case_fold,
                        ) -> str:
                            t = v.replace("\\", "/")
                            t_cmp = t.lower() if _fold else t
                            if t_cmp.startswith(_pfx_cmp):
                                t = t[len(_pfx) :]
                            while t.startswith("./"):
                                t = t[2:]
                            return t

                        if len(brace_variants) > 1 and any(
                            (_variant_rel_to_cwd(v).lower() if case_fold else _variant_rel_to_cwd(v)).startswith(
                                f"{rel_sub_cmp}/"
                            )
                            for v in brace_variants
                        ):
                            for sub_norm in normalize_cli_repo_paths(
                                brace_variants,
                                resolved_root,
                                allow_cwd_glob_fallback=allow_cwd_glob_fallback,
                            ):
                                if sub_norm not in normalized:
                                    normalized.append(sub_norm)
                            continue

            clean_pat = clean_posix
            was_absolute_glob = Path(clean_pat).is_absolute()
            if was_absolute_glob:
                p_abs = Path(clean_pat)
                abs_parts = p_abs.parts
                first_abs_glob = next(
                    (i for i, part in enumerate(abs_parts) if _has_cli_glob_magic(part) or "{" in part),
                    len(abs_parts),
                )
                static_parts = abs_parts[:first_abs_glob]
                tail_parts = abs_parts[first_abs_glob:]
                if static_parts:
                    res_static = _safe_resolve_or_none(Path(*static_parts))
                    if res_static is not None and res_static.is_relative_to(resolved_root):
                        rel_static = res_static.relative_to(resolved_root).as_posix()
                        tail_str = "/".join(tail_parts)
                        if rel_static == ".":
                            clean_pat = tail_str
                        elif tail_str:
                            clean_pat = f"{rel_static}/{tail_str}"
                        else:
                            clean_pat = rel_static
                    elif res_static is not None:
                        tail_str = "/".join(tail_parts)
                        clean_pat = f"{res_static.as_posix()}/{tail_str}" if tail_str else res_static.as_posix()
            if not was_absolute_glob and not clean_pat.startswith("/"):
                norm_glob, escaped_glob = normalize_repo_rel_path(clean_pat)
                if not escaped_glob and norm_glob:
                    clean_pat = norm_glob
                else:
                    clean_pat = re.sub(r"/{2,}", "/", clean_pat)
                    while clean_pat.startswith("./"):
                        clean_pat = clean_pat[2:]
            if not clean_pat.startswith("/") and not was_absolute_glob:
                segs = [s for s in clean_pat.split("/") if s]
                first_glob = next((i for i, s in enumerate(segs) if _has_cli_glob_magic(s) or "{" in s), len(segs))
                static_head = "/".join(segs[:first_glob])
                glob_tail = "/".join(segs[first_glob:])
                if clean_pat.startswith("../") or (
                    cwd_resolved != resolved_root and resolved_root.is_relative_to(cwd_resolved)
                ):
                    resolved_head = _safe_resolve_or_none(cwd_resolved / static_head) if static_head else cwd_resolved
                    if resolved_head is not None:
                        if resolved_head == resolved_root:
                            clean_pat = glob_tail
                        elif resolved_head.is_relative_to(resolved_root):
                            rel_head = resolved_head.relative_to(resolved_root).as_posix()
                            clean_pat = f"{rel_head}/{glob_tail}" if glob_tail else rel_head
                        elif clean_pat.startswith("../") and allow_cwd_glob_fallback:
                            clean_pat = (
                                f"{resolved_head.as_posix()}/{glob_tail}" if glob_tail else resolved_head.as_posix()
                            )
                elif (
                    allow_cwd_glob_fallback
                    and cwd_resolved != resolved_root
                    and cwd_resolved.is_relative_to(resolved_root)
                ):
                    raw_parent = clean_pat.rsplit("/", 1)[0] if "/" in clean_pat else ""
                    parent_pat = (
                        raw_parent if any(not _has_cli_glob_magic(seg) for seg in raw_parent.split("/") if seg) else ""
                    )
                    pat_variants = expand_brace_globs(clean_pat)
                    parent_variants = expand_brace_globs(parent_pat) if parent_pat else []
                    root_has_match = _dir_matches_glob_variants(
                        resolved_root, pat_variants, want_files=True
                    ) or _dir_matches_glob_variants(resolved_root, parent_variants, want_files=False)
                    if not root_has_match:
                        cwd_has_match = (
                            _dir_matches_glob_variants(cwd_resolved, pat_variants, want_files=True)
                            or _dir_matches_glob_variants(cwd_resolved, parent_variants, want_files=False)
                            or (_safe_exists(cwd_resolved / clean_pat) and not _safe_exists(resolved_root / clean_pat))
                            or (
                                bool(raw_parent)
                                and not any(ch in raw_parent for ch in ("*", "?"))
                                and _safe_is_dir(cwd_resolved / raw_parent)
                                and not _safe_is_dir(resolved_root / raw_parent)
                            )
                        )
                        if cwd_has_match:
                            rel_cwd = cwd_resolved.relative_to(resolved_root).as_posix()
                            clean_pat = f"{rel_cwd}/{clean_pat}"
            normalized.append(clean_pat)
            continue

        if p_f.is_absolute():
            norm_abs, escaped_abs = normalize_repo_rel_path(
                p_f,
                repo_root=resolved_root,
                reject_escaping_symlinks=True,
                preserve_contained_symlinks=True,
            )
            if not escaped_abs:
                normalized.append(norm_abs or ".")
            else:
                normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
            continue

        abs_cand = _safe_resolve_or_none(cwd_resolved / p_f) or _lexical_abs_path(p_f, cwd_resolved)
        root_lex = _lexical_abs_path(p_f, resolved_root)
        exists_in_cwd = _safe_exists(abs_cand)
        exists_in_root = root_lex.is_relative_to(resolved_root) and _safe_exists(root_lex)

        if abs_cand.is_relative_to(resolved_root) and exists_in_cwd:
            norm_cwd_rel, escaped_cwd_rel = normalize_repo_rel_path(
                cwd_resolved / p_f,
                repo_root=resolved_root,
                reject_escaping_symlinks=True,
                preserve_contained_symlinks=True,
            )
            if not escaped_cwd_rel:
                normalized.append(norm_cwd_rel or ".")
            else:
                normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
        elif exists_in_root:
            normalized.append(root_lex.relative_to(resolved_root).as_posix())
        elif abs_cand.is_relative_to(resolved_root):
            if cwd_resolved != resolved_root and cwd_resolved.is_relative_to(resolved_root):
                is_explicit_cwd = (
                    clean_posix.startswith("../")
                    or clean_posix == ".."
                    or clean_posix.startswith("./")
                    or clean_posix == "."
                )
                norm_rel_p = Path(os.path.normpath(clean_posix))
                rel_parents = [parent for parent in norm_rel_p.parents if parent != Path(".")]
                if is_explicit_cwd or not rel_parents:
                    normalized.append(abs_cand.relative_to(resolved_root).as_posix())
                else:
                    root_depth = _nearest_existing_dir_depth(resolved_root, rel_parents)
                    cwd_depth = _nearest_existing_dir_depth(cwd_resolved, rel_parents)
                    if cwd_depth > 0 and cwd_depth >= root_depth:
                        normalized.append(abs_cand.relative_to(resolved_root).as_posix())
                    elif root_lex.is_relative_to(resolved_root):
                        normalized.append(root_lex.relative_to(resolved_root).as_posix())
                    else:
                        normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
            else:
                normalized.append(abs_cand.relative_to(resolved_root).as_posix())
        else:
            normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
    return normalized


def _looks_like_path_hint(raw: str | None) -> bool:
    """Return True if a CLI argument resembles a filesystem path rather than a bare entity ID or symbol."""
    if not raw or not raw.strip():
        return False
    val = raw.strip()
    if any(
        val.upper().startswith(verb)
        for verb in ("GET /", "POST /", "PUT /", "PATCH /", "DELETE /", "HEAD /", "OPTIONS /")
    ):
        return False
    if "/" in val or "\\" in val or val.lower().endswith(".md"):
        return True
    return _safe_exists(Path(val))


def normalize_cli_spec_target(target: str, eidos_dir: Path) -> str:
    """Strip an outer monorepo prefix from a path-shaped spec/delta/memory target so stem lookups work with or without .md."""
    raw = target.strip()
    if not raw or not _looks_like_path_hint(raw):
        return target
    resolved_eidos = _safe_resolve_or_none(eidos_dir) or Path(os.path.normpath(str(eidos_dir)))
    cwd_res = _safe_resolve(Path.cwd())
    cand = Path(raw)
    abs_cand = _lexical_abs_path(cand, cwd_res)
    if abs_cand.is_relative_to(resolved_eidos):
        return abs_cand.relative_to(resolved_eidos).as_posix()
    return target


def __getattr__(name: str) -> Any:
    if name in _WORKSPACE_REEXPORTS:
        from eidos.cli import _workspace

        return getattr(_workspace, name)
    if name == "_glob_with_py312_recursive_star":
        from eidos.core.workspace.project import _glob_with_py312_recursive_star

        return _glob_with_py312_recursive_star
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_WORKSPACE_REEXPORTS) | {"_glob_with_py312_recursive_star"})
