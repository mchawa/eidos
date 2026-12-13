"""Optional project-scoped repository configuration loader and validator (CMP-REPO-CONFIG)."""

from __future__ import annotations

import contextlib
import errno
import functools
import math
import os
import stat
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import jsonschema
from jsonschema.protocols import Validator as JsonSchemaValidator

from eidos.core.spec.parser import YamlError, resolve_local_schema_ref, safe_load_yaml
from eidos.core.workspace.assets import get_config_schema_path

CONFIG_FILENAME = "eidos.yaml"
CONFIG_SCHEMA_VERSION = 1

CHECK_SEVERITIES: tuple[str, ...] = ("error", "warn", "off")
CONTEXT_TIERS: tuple[str, ...] = ("anchor", "guardrails", "deep")
SEMANTIC_VARIANTS: tuple[str, ...] = ("quantized", "fp32", "fp16")

_BOOL_TRUE = frozenset({"1", "true", "yes", "on"})
_BOOL_FALSE = frozenset({"0", "false", "no", "off"})

CONFIG_ENV_VARS: tuple[dict[str, str], ...] = (
    {
        "env_var": "EIDOS_DRIFT_BASE_REF",
        "config_key": "drift.base_ref",
        "type": "string",
        "description": "Override drift.base_ref ahead of the default base branch fallback chain.",
    },
    {
        "env_var": "EIDOS_DRIFT_STRICT",
        "config_key": "drift.strict",
        "type": "boolean",
        "description": "Override drift.strict (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_DRIFT_WARN_ONLY",
        "config_key": "drift.warn_only",
        "type": "boolean",
        "description": "Override drift.warn_only (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_DRIFT_FAIL_ON_WARNINGS",
        "config_key": "drift.fail_on_warnings",
        "type": "boolean",
        "description": "Override drift.fail_on_warnings (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_CONTEXT_TIER",
        "config_key": "context.default_tier",
        "type": "enum(anchor | guardrails | deep)",
        "description": "Override context.default_tier for context slicing.",
    },
    {
        "env_var": "EIDOS_SEMANTIC_ENABLED",
        "config_key": "context.semantic.enabled",
        "type": "boolean",
        "description": "Override context.semantic.enabled (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_SEMANTIC_VARIANT",
        "config_key": "context.semantic.variant",
        "type": "enum(quantized | fp32 | fp16)",
        "description": "Override context.semantic.variant for local ONNX model setup.",
    },
    {
        "env_var": "EIDOS_SEMANTIC_MIRROR_URL",
        "config_key": "context.semantic.model_mirror_url",
        "type": "http(s) url",
        "description": "Override context.semantic.model_mirror_url (strictly http:// or https://).",
    },
    {
        "env_var": "EIDOS_SEMANTIC_MAX_INLINE_REFRESH",
        "config_key": "context.semantic.max_inline_refresh",
        "type": "integer (>= 0)",
        "description": "Override context.semantic.max_inline_refresh (0 disables query-time inline semantic refresh).",
    },
    {
        "env_var": "EIDOS_COCHANGE_ENABLED",
        "config_key": "context.cochange.enabled",
        "type": "boolean",
        "description": "Override context.cochange.enabled (1/true/yes/on or 0/false/no/off).",
    },
    {
        "env_var": "EIDOS_NO_UPDATE_CHECK",
        "config_key": "doctor.updates_check",
        "type": "boolean",
        "description": "When truthy, disables PyPI CLI update checks regardless of eidos/eidos.yaml or EIDOS_FORCE_UPDATE_CHECK.",
    },
    {
        "env_var": "EIDOS_FORCE_UPDATE_CHECK",
        "config_key": "doctor.updates_check",
        "type": "boolean",
        "description": "When truthy (and EIDOS_NO_UPDATE_CHECK is unset), re-enables PyPI CLI update checks over doctor.updates_check: false.",
    },
)

_ENV_VAR_NAMES: frozenset[str] = frozenset(item["env_var"] for item in CONFIG_ENV_VARS)

STARTER_CONFIG_YAML = """# Optional project-scoped Eidos engine and workflow configuration.
# Living specifications under eidos/*.adoc remain the single source of architectural truth.
# Precedence: CLI flags > EIDOS_* env vars > eidos/eidos.yaml > built-in defaults.
# Run `eidos config schema` to inspect all supported keys, constraints, and EIDOS_* env vars.
version: 1

# workspace:
#   exclude:                       # completely ignored from indexing, source ownership, tests, and drift
#     - "generated/**"
#   tests:
#     include: []                  # extra globs classified as automated tests
#     exclude: []                  # reclassified from test -> production source (use workspace.exclude to ignore helper scripts)
#   subprojects_exclude:
#     - "examples/**"

# drift:
#   base_ref: null
#   strict: false
#   warn_only: false
#   fail_on_warnings: false
#   ignore_paths: []
#   checks:
#     mermaid: error               # error | warn | off
#     import_boundaries: error     # error | warn | off
#     public_surface: error        # error | warn | off
#     contract_parity: error       # error | warn | off
#     deprecated_references: warn  # error | warn | off

# context:
#   default_tier: guardrails       # anchor | guardrails | deep
#   budgets:
#     anchor: 300
#     guardrails: 1000
#     deep: 2500
#   repo_map_max_tokens: 1500
#   semantic:
#     enabled: true
#     variant: quantized           # quantized | fp32 | fp16
#     model_mirror_url: null       # optional https:// or http:// mirror base URL
#     max_inline_refresh: 10       # max stale/missing specs refreshed inline on semantic queries (0 disables)
#   cochange:
#     enabled: true
#     window_commits: 500
#     max_files_per_commit: 30
#     half_life_days: 90

# memory:
#   commit_drift_threshold: 20
#   tier_caps:
#     anchor: [2, 0]
#     guardrails: [3, 2]
#     deep: [5, 3]
#   default_expiry_days: null

# lifecycle:
#   archive:
#     keep_recent: 15
#     include_explorations: true

# doctor:
#   updates_check: true

# portal:
#   serve:
#     host: "127.0.0.1"
#     port: 3000
#     open_browser: false
#   build:
#     out_dir: "site"
#     single_file: false
"""


class ConfigValidationError(ValueError):
    """Raised when eidos/eidos.yaml or an EIDOS_* config environment variable fails validation."""

    def __init__(self, errors: list[str] | tuple[str, ...], config_path: Path | None = None) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        self.config_path: Path | None = config_path
        prefix = (
            f"Invalid configuration in '{config_path}'" if config_path is not None else "Invalid Eidos configuration"
        )
        detail = "; ".join(self.errors) if self.errors else "unknown validation error"
        super().__init__(f"{prefix}: {detail}")


@dataclass(frozen=True)
class WorkspaceTestsConfig:
    """Test file classification glob overrides."""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"include": list(self.include), "exclude": list(self.exclude)}


@dataclass(frozen=True)
class WorkspaceConfig:
    """Repository file discovery, exclusion, test classification, and sub-project boundaries."""

    exclude: tuple[str, ...] = ()
    tests: WorkspaceTestsConfig = field(default_factory=WorkspaceTestsConfig)
    subprojects_exclude: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "exclude": list(self.exclude),
            "tests": self.tests.to_dict(),
            "subprojects_exclude": list(self.subprojects_exclude),
        }


@dataclass(frozen=True)
class DriftChecksConfig:
    """Per-check enforcement severities ('error', 'warn', or 'off')."""

    mermaid: str = "error"
    import_boundaries: str = "error"
    public_surface: str = "error"
    contract_parity: str = "error"
    deprecated_references: str = "warn"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mermaid": self.mermaid,
            "import_boundaries": self.import_boundaries,
            "public_surface": self.public_surface,
            "contract_parity": self.contract_parity,
            "deprecated_references": self.deprecated_references,
        }


@dataclass(frozen=True)
class DriftConfig:
    """Drift detection and specification validation default configuration."""

    base_ref: str | None = None
    strict: bool = False
    warn_only: bool = False
    fail_on_warnings: bool = False
    ignore_paths: tuple[str, ...] = ()
    checks: DriftChecksConfig = field(default_factory=DriftChecksConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_ref": self.base_ref,
            "strict": self.strict,
            "warn_only": self.warn_only,
            "fail_on_warnings": self.fail_on_warnings,
            "ignore_paths": list(self.ignore_paths),
            "checks": self.checks.to_dict(),
        }


@dataclass(frozen=True)
class ContextBudgetsConfig:
    """Per-tier token budget ceilings for context slicing."""

    anchor: int = 300
    guardrails: int = 1000
    deep: int = 2500

    def as_dict(self) -> dict[str, int]:
        return {"anchor": self.anchor, "guardrails": self.guardrails, "deep": self.deep}

    def to_dict(self) -> dict[str, Any]:
        return self.as_dict()


@dataclass(frozen=True)
class SemanticConfig:
    """Optional local ONNX semantic indexing and retrieval configuration."""

    enabled: bool = True
    variant: str = "quantized"
    model_mirror_url: str | None = None
    max_inline_refresh: int = 10

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "variant": self.variant,
            "model_mirror_url": self.model_mirror_url,
            "max_inline_refresh": self.max_inline_refresh,
        }


@dataclass(frozen=True)
class CochangeConfig:
    """Deterministic Git co-change coupling ingestion and context hint settings."""

    enabled: bool = True
    window_commits: int = 500
    max_files_per_commit: int = 30
    half_life_days: int = 90

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "window_commits": self.window_commits,
            "max_files_per_commit": self.max_files_per_commit,
            "half_life_days": self.half_life_days,
        }


@dataclass(frozen=True)
class ContextConfig:
    """Context slicing tier, token budgets, repo-map limits, semantic, and co-change settings."""

    default_tier: str = "guardrails"
    budgets: ContextBudgetsConfig = field(default_factory=ContextBudgetsConfig)
    repo_map_max_tokens: int = 1500
    semantic: SemanticConfig = field(default_factory=SemanticConfig)
    cochange: CochangeConfig = field(default_factory=CochangeConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_tier": self.default_tier,
            "budgets": self.budgets.to_dict(),
            "repo_map_max_tokens": self.repo_map_max_tokens,
            "semantic": self.semantic.to_dict(),
            "cochange": self.cochange.to_dict(),
        }


@dataclass(frozen=True)
class MemoryTierCapsConfig:
    """Per-tier (max_anchored, max_global) team memory attachment caps."""

    anchor: tuple[int, int] = (2, 0)
    guardrails: tuple[int, int] = (3, 2)
    deep: tuple[int, int] = (5, 3)

    def as_dict(self) -> dict[str, tuple[int, int]]:
        return {"anchor": self.anchor, "guardrails": self.guardrails, "deep": self.deep}

    def to_dict(self) -> dict[str, Any]:
        return {
            "anchor": list(self.anchor),
            "guardrails": list(self.guardrails),
            "deep": list(self.deep),
        }


@dataclass(frozen=True)
class MemoryConfig:
    """Team operational memory freshness threshold, tier caps, and default TTL."""

    commit_drift_threshold: int = 20
    tier_caps: MemoryTierCapsConfig = field(default_factory=MemoryTierCapsConfig)
    default_expiry_days: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "commit_drift_threshold": self.commit_drift_threshold,
            "tier_caps": self.tier_caps.to_dict(),
            "default_expiry_days": self.default_expiry_days,
        }


@dataclass(frozen=True)
class LifecycleArchiveConfig:
    """SpecDelta and Exploration archive retention defaults."""

    keep_recent: int = 15
    include_explorations: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "keep_recent": self.keep_recent,
            "include_explorations": self.include_explorations,
        }


@dataclass(frozen=True)
class LifecycleConfig:
    """Lifecycle archival configuration."""

    archive: LifecycleArchiveConfig = field(default_factory=LifecycleArchiveConfig)

    def to_dict(self) -> dict[str, Any]:
        return {"archive": self.archive.to_dict()}


@dataclass(frozen=True)
class DoctorConfig:
    """Workspace diagnostics and PyPI CLI update-check configuration."""

    updates_check: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "updates_check": self.updates_check,
        }


@dataclass(frozen=True)
class PortalServeConfig:
    """Living Web Portal local preview server defaults."""

    host: str = "127.0.0.1"
    port: int = 3000
    open_browser: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "open_browser": self.open_browser,
        }


@dataclass(frozen=True)
class PortalBuildConfig:
    """Living Web Portal static site build defaults."""

    out_dir: str = "site"
    single_file: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "out_dir": self.out_dir,
            "single_file": self.single_file,
        }


@dataclass(frozen=True)
class PortalConfig:
    """Living Web Portal serve and build configuration."""

    serve: PortalServeConfig = field(default_factory=PortalServeConfig)
    build: PortalBuildConfig = field(default_factory=PortalBuildConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "serve": self.serve.to_dict(),
            "build": self.build.to_dict(),
        }


@dataclass(frozen=True)
class EidosConfig:
    """Typed, immutable repository configuration resolved from defaults, eidos/eidos.yaml, and EIDOS_* env vars."""

    version: int = CONFIG_SCHEMA_VERSION
    workspace: WorkspaceConfig = field(default_factory=WorkspaceConfig)
    drift: DriftConfig = field(default_factory=DriftConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)
    doctor: DoctorConfig = field(default_factory=DoctorConfig)
    portal: PortalConfig = field(default_factory=PortalConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "workspace": self.workspace.to_dict(),
            "drift": self.drift.to_dict(),
            "context": self.context.to_dict(),
            "memory": self.memory.to_dict(),
            "lifecycle": self.lifecycle.to_dict(),
            "doctor": self.doctor.to_dict(),
            "portal": self.portal.to_dict(),
        }


DEFAULT_CONFIG = EidosConfig()

_ALL_LEAF_KEYS: tuple[str, ...] = (
    "version",
    "workspace.exclude",
    "workspace.tests.include",
    "workspace.tests.exclude",
    "workspace.subprojects_exclude",
    "drift.base_ref",
    "drift.strict",
    "drift.warn_only",
    "drift.fail_on_warnings",
    "drift.ignore_paths",
    "drift.checks.mermaid",
    "drift.checks.import_boundaries",
    "drift.checks.public_surface",
    "drift.checks.contract_parity",
    "drift.checks.deprecated_references",
    "context.default_tier",
    "context.budgets.anchor",
    "context.budgets.guardrails",
    "context.budgets.deep",
    "context.repo_map_max_tokens",
    "context.semantic.enabled",
    "context.semantic.variant",
    "context.semantic.model_mirror_url",
    "context.semantic.max_inline_refresh",
    "context.cochange.enabled",
    "context.cochange.window_commits",
    "context.cochange.max_files_per_commit",
    "context.cochange.half_life_days",
    "memory.commit_drift_threshold",
    "memory.tier_caps.anchor",
    "memory.tier_caps.guardrails",
    "memory.tier_caps.deep",
    "memory.default_expiry_days",
    "lifecycle.archive.keep_recent",
    "lifecycle.archive.include_explorations",
    "doctor.updates_check",
    "portal.serve.host",
    "portal.serve.port",
    "portal.serve.open_browser",
    "portal.build.out_dir",
    "portal.build.single_file",
)


@functools.lru_cache(maxsize=1)
def _load_config_schema() -> dict[str, Any]:
    """Load the bundled closed Draft 2020-12 configuration schema from disk."""
    schema_path = get_config_schema_path()
    data = safe_load_yaml(schema_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Bundled configuration schema at '{schema_path}' is not a YAML mapping.")
    return data


@functools.lru_cache(maxsize=1)
def _get_config_validator() -> JsonSchemaValidator:
    """Return a cached Draft 2020-12 jsonschema validator for eidos/eidos.yaml."""
    schema = _load_config_schema()
    return jsonschema.Draft202012Validator(
        schema,
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    )


def _has_symlink_loop_local(path: Path) -> bool:
    """Return True if ``path`` (or an ancestor) hits an ``ELOOP`` symlink cycle across Python 3.11-3.15."""
    try:
        path.stat()
    except OSError as exc:
        return exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == 1921
    return False


def _safe_resolve_path(path: Path) -> Path | None:
    """Resolve ``path`` safely across Python 3.11-3.15, returning None on symlink loops or OS errors."""
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        if not _has_symlink_loop_local(path):
            return path.resolve()
    return None


def _ambient_stop_ancestors() -> set[Path]:
    """Return trusted ambient mount-root boundaries (``$TMPDIR``, ``cwd``, ``$PWD``, ``$HOME``) in raw, normalized, and resolved forms."""
    stops: set[Path] = set()
    cwd_p = Path.cwd()
    cwd_res = _safe_resolve_path(cwd_p)
    host_bases: list[Path] = [Path(tempfile.gettempdir()), cwd_p]
    with contextlib.suppress(OSError, RuntimeError):
        host_bases.append(Path.home())
    for base in host_bases:
        stops.add(base)
        stops.add(Path(os.path.normpath(str(base))))
        resolved_base = _safe_resolve_path(base)
        if resolved_base is not None:
            stops.add(resolved_base)
    pwd_env = os.environ.get("PWD")
    if pwd_env and cwd_res is not None:
        pwd_p = Path(pwd_env)
        if _safe_resolve_path(pwd_p) == cwd_res:
            stops.add(pwd_p)
            stops.add(Path(os.path.normpath(str(pwd_p))))
    return stops


def _is_root_mount_exemption(anc: Path) -> bool:
    """Return True only for absolute top-level OS mount symlinks (``/tmp``, ``/var``, ``/etc``)."""
    return anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc")


def _is_junction_path(p: Path) -> bool:
    """Return True if ``p`` is a Windows NTFS directory junction / mount point reparse point."""
    is_junc_fn = getattr(os.path, "isjunction", None)
    if is_junc_fn is not None:
        with contextlib.suppress(OSError):
            if is_junc_fn(p):
                return True
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_tag is not None:
        with contextlib.suppress(OSError):
            st = os.lstat(p)
            if getattr(st, "st_reparse_tag", 0) == mount_tag:
                return True
    return False


def _is_junction_entry(entry: os.DirEntry[str]) -> bool:
    """Return True if ``entry`` is a Windows NTFS directory junction without following reparse targets."""
    is_junc_fn = getattr(entry, "is_junction", None)
    if is_junc_fn is not None:
        with contextlib.suppress(OSError):
            if is_junc_fn():
                return True
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_tag is not None:
        with contextlib.suppress(OSError):
            st = entry.stat(follow_symlinks=False)
            if getattr(st, "st_reparse_tag", 0) == mount_tag:
                return True
    return False


def _is_symlink_or_junction(p: Path) -> bool:
    """Return True if ``p`` is a symbolic link or Windows NTFS directory junction."""
    with contextlib.suppress(OSError):
        if p.is_symlink():
            return True
    return _is_junction_path(p)


def _is_symlink_or_junction_entry(entry: os.DirEntry[str]) -> bool:
    """Return True if ``entry`` is a symbolic link or Windows NTFS directory junction."""
    with contextlib.suppress(OSError):
        if entry.is_symlink():
            return True
    return _is_junction_entry(entry)


def _find_symlink_parent_for_config(raw_path: Path, *, repo_root: Path | None = None) -> Path | None:
    """Return the first symlinked ancestor directory of ``raw_path`` under ``repo_root`` (or ambient/git bounds).

    Checks both the uncollapsed lexical path (after absolutizing relative paths against ``Path.cwd()``)
    and the ``os.path.normpath``-collapsed path so ``sub/symlink/../target`` traversals cannot bypass detection.
    """
    raw_p = Path(raw_path)
    uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    raw_abs = Path(os.path.normpath(str(uncollapsed)))
    stop_ancestors = _ambient_stop_ancestors()

    def _is_ambient_stop(anc: Path) -> bool:
        return anc in stop_ancestors or _is_root_mount_exemption(anc)

    def _walk_uncollapsed_from(start_dir: Path, rel_dir_parts: tuple[str, ...]) -> Path | None:
        cur = start_dir
        for part in rel_dir_parts:
            if part in ("", "."):
                continue
            if part == "..":
                cur = cur.parent
                continue
            cur = cur / part
            if _is_ambient_stop(cur):
                continue
            if _is_symlink_or_junction(cur):
                return cur
        return None

    uncollapsed_dir_parts = uncollapsed.parts[:-1]
    if repo_root is not None:
        rr = Path(repo_root)
        root_raw = Path(os.path.normpath(str(rr if rr.is_absolute() else (Path.cwd() / rr))))
        root_res = _safe_resolve_path(root_raw)
        for base_root in dict.fromkeys(p for p in (root_raw, root_res) if p is not None):
            base_parts = base_root.parts
            if len(uncollapsed_dir_parts) >= len(base_parts) and uncollapsed_dir_parts[: len(base_parts)] == base_parts:
                sym = _walk_uncollapsed_from(base_root, uncollapsed_dir_parts[len(base_parts) :])
                if sym is not None:
                    return sym
                try:
                    rel_parts = raw_abs.relative_to(base_root).parts
                except ValueError:
                    return None
                cur = base_root
                for part in rel_parts[:-1]:
                    cur = cur / part
                    if _is_symlink_or_junction(cur):
                        return cur
                return None

        stop_ancestors.add(rr)
        stop_ancestors.add(root_raw)
        if root_res is not None:
            stop_ancestors.add(root_res)

    if uncollapsed_dir_parts:
        anchor = uncollapsed.anchor
        cur = Path(anchor) if anchor else Path(".")
        start_idx = 1 if anchor else 0
        deepest_stop_idx = start_idx - 1
        deepest_stop_path = cur
        found_git_stop = False
        for idx in range(start_idx, len(uncollapsed_dir_parts)):
            part = uncollapsed_dir_parts[idx]
            if part == "..":
                break
            if part in ("", "."):
                continue
            cur = cur / part
            is_sym = _is_symlink_or_junction(cur)
            if _is_ambient_stop(cur):
                deepest_stop_idx = idx
                deepest_stop_path = cur
                found_git_stop = False
            elif not is_sym and not found_git_stop and raw_abs.is_relative_to(cur) and (cur / ".git").exists():
                deepest_stop_idx = idx
                deepest_stop_path = cur
                found_git_stop = True
        sym = _walk_uncollapsed_from(deepest_stop_path, uncollapsed_dir_parts[deepest_stop_idx + 1 :])
        if sym is not None:
            return sym

    for anc in raw_abs.parents:
        if _is_ambient_stop(anc):
            break
        if _is_symlink_or_junction(anc):
            return anc
        with contextlib.suppress(OSError):
            if (anc / ".git").exists():
                break
    return None


def _check_config_symlink_and_containment(config_path: Path, *, repo_root: Path | None = None) -> str | None:
    """Return an error message if ``config_path`` or an ancestor dir is a symlink or resolves outside ``repo_root``."""
    p = Path(config_path)
    sym_parent = _find_symlink_parent_for_config(p, repo_root=repo_root)
    if sym_parent is not None:
        return (
            f"Parent directory '{sym_parent}' of '{p}' is a symbolic link; "
            "eidos/eidos.yaml must reside inside a real directory inside the repository."
        )
    if p.is_symlink():
        if not p.exists():
            return f"Configuration file '{p}' is a broken symbolic link."
        return (
            f"Configuration file '{p}' is a symbolic link; "
            "eidos/eidos.yaml must be a regular file inside the repository."
        )
    if _has_symlink_loop_local(p):
        return f"Configuration file '{p}' traverses a symbolic link loop."
    if repo_root is not None:
        root_res = _safe_resolve_path(Path(repo_root))
        p_res = _safe_resolve_path(p)
        if root_res is not None and (p_res is None or not p_res.is_relative_to(root_res)):
            return (
                f"Configuration file '{p}' resolves outside repository root '{root_res}'; "
                "eidos/eidos.yaml must be a regular file inside the repository."
            )
    return None


def _resolve_config_candidate_and_root(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve the canonical (config_candidate_path, inferred_repo_root) strictly inside <eidos_dir>."""
    if eidos_dir is not None:
        ed = Path(eidos_dir)
        if repo_root is not None:
            rr = Path(repo_root)
            inferred_root = _safe_resolve_path(rr) or Path(os.path.normpath(str(rr)))
            raw_anchored_ed = ed if ed.is_absolute() else (rr / ed)
            if _find_symlink_parent_for_config(raw_anchored_ed / CONFIG_FILENAME, repo_root=rr) is None:
                anchored_ed = Path(os.path.normpath(str(raw_anchored_ed)))
                resolved_ed = _safe_resolve_path(anchored_ed)
                if resolved_ed is not None:
                    anchored_ed = resolved_ed
            else:
                anchored_ed = raw_anchored_ed
        else:
            raw_anchored_ed = ed if ed.is_absolute() else (Path.cwd() / ed)
            sym_parent = _find_symlink_parent_for_config(raw_anchored_ed / CONFIG_FILENAME, repo_root=None)
            if sym_parent is None:
                anchored_ed = Path(os.path.normpath(str(raw_anchored_ed)))
                resolved_ed = _safe_resolve_path(anchored_ed)
                if resolved_ed is not None:
                    anchored_ed = resolved_ed
                inferred_root = _safe_resolve_path(anchored_ed.parent) or anchored_ed.parent
            else:
                anchored_ed = raw_anchored_ed
                inferred_root = _safe_resolve_path(sym_parent.parent) or sym_parent.parent
        return anchored_ed / CONFIG_FILENAME, inferred_root
    if repo_root is not None:
        rr = Path(repo_root)
        root = _safe_resolve_path(rr) or Path(os.path.normpath(str(rr)))
        return root / "eidos" / CONFIG_FILENAME, root
    cwd = _safe_resolve_path(Path.cwd()) or Path.cwd()
    return cwd / "eidos" / CONFIG_FILENAME, cwd


def find_config_file(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
) -> Path | None:
    """Locate the optional repository configuration file strictly at ``<eidos_dir>/eidos.yaml``."""
    candidate, inferred_root = _resolve_config_candidate_and_root(eidos_dir=eidos_dir, repo_root=repo_root)
    check_root = Path(repo_root) if repo_root is not None else inferred_root
    sym_parent = _find_symlink_parent_for_config(candidate, repo_root=check_root)
    with contextlib.suppress(OSError):
        if candidate.is_symlink():
            return candidate
    if sym_parent is not None:
        if _has_symlink_loop_local(candidate):
            return candidate
        with contextlib.suppress(OSError):
            if candidate.exists() or candidate.is_symlink():
                return candidate
        norm_cand = Path(os.path.normpath(str(candidate)))
        if _has_symlink_loop_local(norm_cand):
            return candidate
        with contextlib.suppress(OSError):
            if norm_cand.exists() or norm_cand.is_symlink():
                return candidate
        return None
    with contextlib.suppress(OSError):
        if candidate.is_file():
            resolved = _safe_resolve_path(candidate)
            if resolved is None or not resolved.is_relative_to(inferred_root):
                return candidate
            return resolved
    return None


def _normalize_portal_out_dir(raw_out_dir: str) -> str:
    """Normalize a validated relative portal.build.out_dir path into canonical POSIX segments."""
    norm = raw_out_dir.strip().replace("\\", "/")
    parts = [seg for seg in norm.split("/") if seg and seg != "."]
    return "/".join(parts)


def parse_first_brace_group(pattern: str, start: int = 0) -> tuple[int, int, list[str]] | None:
    """Find the first valid ``'{a,b}'`` brace group at or after ``start``; returns ``(open_idx, close_idx, options)``."""
    n = len(pattern)
    idx = start
    while idx < n:
        if pattern[idx] == "{":
            depth = 1
            j = idx + 1
            parts: list[str] = []
            seg_start = j
            while j < n and depth > 0:
                ch = pattern[j]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        parts.append(pattern[seg_start:j])
                        break
                elif ch == "," and depth == 1:
                    parts.append(pattern[seg_start:j])
                    seg_start = j + 1
                j += 1
            if depth == 0 and len(parts) >= 2:
                return idx, j, parts
        idx += 1
    return None


def has_brace_glob(pattern: str) -> bool:
    """Return True if ``pattern`` contains at least one valid ``'{a,b}'`` brace expansion group."""
    return parse_first_brace_group(pattern, 0) is not None


def expand_brace_globs(pattern: str, max_expansions: int = 256) -> list[str]:
    """Deterministically expand ``'{a,b}'`` brace groups (iterative, deduplicated, advancing past unclosed ``{``)."""
    if parse_first_brace_group(pattern, 0) is None:
        return [pattern]
    cap = max(1, max_expansions)
    expanded: list[str] = []
    seen: set[str] = set()
    visited_states: set[str] = {pattern}
    stack: list[str] = [pattern]
    while stack and len(expanded) < cap:
        cur = stack.pop()
        group = parse_first_brace_group(cur, 0)
        if group is None:
            if cur not in seen:
                seen.add(cur)
                expanded.append(cur)
            continue
        open_idx, close_idx, options = group
        prefix = cur[:open_idx]
        suffix = cur[close_idx + 1 :]
        unique_options = list(dict.fromkeys(options))
        for opt in reversed(unique_options):
            nxt = f"{prefix}{opt}{suffix}"
            if nxt not in visited_states:
                visited_states.add(nxt)
                stack.append(nxt)
    return expanded


def _brace_expansion_exceeds_limit(pattern: str, *, limit: int = 256) -> bool:
    """Return True if expanding ``'{a,b}'`` brace groups in ``pattern`` would exceed ``limit`` patterns."""
    if parse_first_brace_group(pattern, 0) is None:
        return False
    count = 0
    stack: list[str] = [pattern]
    while stack:
        cur = stack.pop()
        group = parse_first_brace_group(cur, 0)
        if group is None:
            count += 1
            if count > limit:
                return True
            continue
        open_idx, close_idx, options = group
        prefix = cur[:open_idx]
        suffix = cur[close_idx + 1 :]
        for opt in options:
            stack.append(f"{prefix}{opt}{suffix}")
    return False


def _find_non_finite_floats(obj: Any, prefix: str = "") -> list[str]:
    """Return validation error messages for any non-finite float (.inf, -.inf, .nan) in parsed YAML."""
    errs: list[str] = []
    if isinstance(obj, float) and not math.isfinite(obj):
        loc = f"Property '{prefix}'" if prefix else "Root configuration"
        errs.append(f"{loc}: non-finite floating-point value ({obj}) is not allowed.")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            child = f"{prefix}.{k}" if prefix else str(k)
            errs.extend(_find_non_finite_floats(v, child))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            child = f"{prefix}[{idx}]" if prefix else f"[{idx}]"
            errs.extend(_find_non_finite_floats(item, child))
    return errs


def _validate_mirror_url(raw_url: str, *, field_label: str = "context.semantic.model_mirror_url") -> str | None:
    """Validate an HTTP(S) mirror URL, rejecting file://, non-HTTP schemes, control chars, invalid ports, and credentials."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        return f"Property '{field_label}': URL must not contain control characters or newlines."
    cleaned = raw_url.strip()
    if not cleaned:
        return f"Property '{field_label}': must be a non-empty http:// or https:// URL."
    if any(ch.isspace() for ch in cleaned):
        return f"Property '{field_label}': URL '{raw_url}' must not contain whitespace."
    if any(ch in cleaned for ch in ("?", "#", ";", "\\")):
        return (
            f"Property '{field_label}': URL '{raw_url}' must be a clean base URL "
            "without query string, fragment, path parameters, or backslashes."
        )
    try:
        parsed = urlparse(cleaned)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        return f"Property '{field_label}': malformed URL '{raw_url}' ({exc})."
    scheme = (parsed.scheme or "").lower()
    if "@" in (parsed.netloc or "") or parsed.username is not None or parsed.password is not None:
        return f"Property '{field_label}': must not embed credentials in URLs committed to eidos/eidos.yaml."
    if (parsed.netloc or "").endswith(":"):
        return f"Property '{field_label}': empty port specifier in URL '{raw_url}'."
    if scheme not in ("http", "https") or not hostname:
        return (
            f"Property '{field_label}': must use an 'https://' or 'http://' URL scheme with a valid host "
            f"(got '{raw_url}'; file:// and other schemes are forbidden)."
        )
    if port is not None and not (1 <= port <= 65535):
        return f"Property '{field_label}': invalid port '{port}' in URL '{raw_url}'."
    return None


def _validate_portal_out_dir(raw_out_dir: str, *, repo_root: Path | None = None) -> str | None:
    """Validate that portal.build.out_dir stays strictly contained within repo_root (no '.', '..', abs, or symlinks)."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_out_dir):
        return "Property 'portal.build.out_dir': path must not contain control characters or null bytes."
    cleaned = raw_out_dir.strip()
    if not cleaned:
        return "Property 'portal.build.out_dir': must be a non-empty repository-relative directory path."
    norm = cleaned.replace("\\", "/")
    if Path(cleaned).is_absolute() or norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        return (
            f"Property 'portal.build.out_dir': absolute path '{raw_out_dir}' is forbidden; "
            "specify a relative directory strictly inside the repository root."
        )
    raw_parts = [seg for seg in norm.split("/") if seg]
    if any(seg == ".." for seg in raw_parts):
        return (
            f"Property 'portal.build.out_dir': parent traversal '..' in '{raw_out_dir}' is forbidden; "
            "output directory must remain inside the repository root."
        )
    effective_parts = [seg for seg in raw_parts if seg != "."]
    if not effective_parts:
        return (
            f"Property 'portal.build.out_dir': '{raw_out_dir}' resolves to the repository root itself; "
            "specify a dedicated subdirectory (e.g. 'site' or 'docs/portal')."
        )
    if repo_root is not None:
        import stat as _stat

        try:
            root_res = repo_root.resolve()
            cur = root_res
            for seg in effective_parts:
                cur = cur / seg
                try:
                    st = os.lstat(cur)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                if _stat.S_ISLNK(st.st_mode):
                    return (
                        f"Property 'portal.build.out_dir': '{raw_out_dir}' traverses a symbolic link ('{seg}'), "
                        "which is forbidden to prevent repository escape."
                    )
            resolved_target = cur.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            return f"Property 'portal.build.out_dir': invalid path '{raw_out_dir}' ({exc})."
        if resolved_target == root_res or not resolved_target.is_relative_to(root_res):
            return f"Property 'portal.build.out_dir': '{raw_out_dir}' escapes the repository root '{root_res}'."
    return None


def validate_config_data(data: Any, *, repo_root: Path | None = None) -> list[str]:
    """Validate parsed eidos/eidos.yaml data against Draft 2020-12 schema and security containment rules."""
    if data is None:
        return []
    if not isinstance(data, dict):
        return ["Root configuration must be a YAML mapping (key/value object)."]

    errors: list[str] = []
    raw_version = data.get("version")
    unsupported_future_version = (
        isinstance(raw_version, (int, float))
        and not isinstance(raw_version, bool)
        and math.isfinite(raw_version)
        and raw_version > CONFIG_SCHEMA_VERSION
    )
    if unsupported_future_version:
        errors.append(
            f"Property 'version': unsupported eidos.yaml schema version {raw_version} "
            f"(this Eidos CLI supports version {CONFIG_SCHEMA_VERSION}). "
            "Upgrade Eidos ('uv tool upgrade eidos-ai' or 'pip install -U eidos-ai') to use newer configuration versions."
        )

    raw_mirror_url: str | None = None
    ctx_sec = data.get("context")
    if isinstance(ctx_sec, dict):
        sem_sec = ctx_sec.get("semantic")
        if isinstance(sem_sec, dict) and isinstance(sem_sec.get("model_mirror_url"), str):
            raw_mirror_url = sem_sec["model_mirror_url"]
    mirror_url_err = _validate_mirror_url(raw_mirror_url) if raw_mirror_url is not None else None

    validator = _get_config_validator()
    for err in sorted(validator.iter_errors(data), key=lambda e: (list(e.absolute_path), e.message)):
        path_parts = [str(p) for p in err.absolute_path]
        loc = ".".join(path_parts)
        if unsupported_future_version and loc == "version" and err.validator == "const":
            continue
        if mirror_url_err is not None and loc == "context.semantic.model_mirror_url":
            continue
        prefix = f"Property '{loc}'" if loc else "Root configuration"
        msg = err.message
        if err.validator == "additionalProperties":
            msg = (
                f"{msg}. Run 'eidos config schema' to inspect supported keys, "
                "or upgrade Eidos ('uv tool upgrade eidos-ai') if this config targets a newer release."
            )
        full_msg = f"{prefix}: {msg}"
        if full_msg not in errors:
            errors.append(full_msg)

    if mirror_url_err is not None and mirror_url_err not in errors:
        errors.append(mirror_url_err)

    portal_sec = data.get("portal")
    if isinstance(portal_sec, dict):
        build_sec = portal_sec.get("build")
        if isinstance(build_sec, dict) and isinstance(build_sec.get("out_dir"), str):
            out_err = _validate_portal_out_dir(build_sec["out_dir"], repo_root=repo_root)
            if out_err is not None and out_err not in errors:
                errors.append(out_err)

    for nf_err in _find_non_finite_floats(data):
        if nf_err not in errors:
            errors.append(nf_err)

    glob_fields: list[tuple[str, Any]] = []
    ws_sec = data.get("workspace")
    if isinstance(ws_sec, dict):
        glob_fields.append(("workspace.exclude", ws_sec.get("exclude")))
        glob_fields.append(("workspace.subprojects_exclude", ws_sec.get("subprojects_exclude")))
        ws_tests = ws_sec.get("tests")
        if isinstance(ws_tests, dict):
            glob_fields.append(("workspace.tests.include", ws_tests.get("include")))
            glob_fields.append(("workspace.tests.exclude", ws_tests.get("exclude")))
    dr_sec = data.get("drift")
    if isinstance(dr_sec, dict):
        glob_fields.append(("drift.ignore_paths", dr_sec.get("ignore_paths")))
    for field_name, raw_list in glob_fields:
        if isinstance(raw_list, list):
            for pat in raw_list:
                if isinstance(pat, str) and _brace_expansion_exceeds_limit(pat, limit=256):
                    msg = (
                        f"Property '{field_name}': glob pattern '{pat}' exceeds the maximum "
                        "brace expansion limit (256)."
                    )
                    if msg not in errors:
                        errors.append(msg)

    return errors


def _read_and_validate_config_file(
    config_path: Path,
    *,
    repo_root: Path | None = None,
    non_regular_entry: bool = False,
) -> tuple[Any, list[str]]:
    """Read, YAML-parse, and schema-validate ``config_path`` on disk without raising."""
    p = Path(config_path)
    symlink_or_containment_err = _check_config_symlink_and_containment(p, repo_root=repo_root)
    if symlink_or_containment_err is not None:
        return None, [symlink_or_containment_err]
    if non_regular_entry or not p.is_file():
        return None, [f"Configuration file '{p}' does not exist or is not a regular file."]
    try:
        raw_text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, [f"Could not read configuration file '{p}': {exc}"]
    try:
        parsed = safe_load_yaml(raw_text)
    except YamlError as exc:
        return None, [f"Invalid YAML syntax: {exc}"]

    effective_root = repo_root if repo_root is not None else (_safe_resolve_path(p.parent) or p.parent).parent
    file_errs = validate_config_data(parsed, repo_root=effective_root)
    return (None if file_errs else parsed), file_errs


def validate_config_file(config_path: Path, *, repo_root: Path | None = None) -> list[str]:
    """Validate an eidos/eidos.yaml file on disk, failing closed on syntax, schema, URL, or containment violations."""
    _parsed, errs = _read_and_validate_config_file(config_path, repo_root=repo_root)
    return errs


def _parse_env_bool(env_var: str, raw: str) -> tuple[bool | None, str | None]:
    low = raw.strip().lower()
    if low in _BOOL_TRUE:
        return True, None
    if low in _BOOL_FALSE:
        return False, None
    return (
        None,
        f"Environment variable '{env_var}' has invalid boolean value '{raw}' "
        "(expected one of: 1, true, yes, on, 0, false, no, off).",
    )


def _deep_merge_into(
    base: dict[str, Any],
    override: dict[str, Any],
    sources: dict[str, str],
    *,
    prefix: str = "",
) -> None:
    """Overlay validated YAML mapping values onto defaults dict and mark leaf provenance as 'file'."""
    for key, val in override.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(val, dict) and isinstance(base.get(key), dict):
            _deep_merge_into(base[key], val, sources, prefix=dotted)
        else:
            base[key] = val
            if dotted in sources:
                sources[dotted] = "file"


def _apply_env_overrides(
    merged: dict[str, Any],
    sources: dict[str, str],
    env: Mapping[str, str],
) -> list[str]:
    """Apply supported EIDOS_* environment variable overrides deterministically, collecting validation errors."""
    errors: list[str] = []

    def _raw(name: str) -> str | None:
        val = env.get(name)
        if val is None or not val.strip():
            return None
        return val.strip()

    raw_base_ref = _raw("EIDOS_DRIFT_BASE_REF")
    if raw_base_ref is not None:
        merged["drift"]["base_ref"] = raw_base_ref
        sources["drift.base_ref"] = "env"

    for env_name, section, key in (
        ("EIDOS_DRIFT_STRICT", "drift", "strict"),
        ("EIDOS_DRIFT_WARN_ONLY", "drift", "warn_only"),
        ("EIDOS_DRIFT_FAIL_ON_WARNINGS", "drift", "fail_on_warnings"),
    ):
        raw_val = _raw(env_name)
        if raw_val is not None:
            parsed_b, b_err = _parse_env_bool(env_name, raw_val)
            if b_err is not None:
                errors.append(b_err)
            else:
                merged[section][key] = parsed_b
                sources[f"{section}.{key}"] = "env"

    raw_tier = _raw("EIDOS_CONTEXT_TIER")
    if raw_tier is not None:
        norm_tier = raw_tier.lower()
        if norm_tier not in CONTEXT_TIERS:
            errors.append(
                f"Environment variable 'EIDOS_CONTEXT_TIER' has invalid value '{raw_tier}' "
                f"(expected one of: {', '.join(CONTEXT_TIERS)})."
            )
        else:
            merged["context"]["default_tier"] = norm_tier
            sources["context.default_tier"] = "env"

    raw_sem_en = _raw("EIDOS_SEMANTIC_ENABLED")
    if raw_sem_en is not None:
        parsed_b, b_err = _parse_env_bool("EIDOS_SEMANTIC_ENABLED", raw_sem_en)
        if b_err is not None:
            errors.append(b_err)
        else:
            merged["context"]["semantic"]["enabled"] = parsed_b
            sources["context.semantic.enabled"] = "env"

    raw_sem_var = _raw("EIDOS_SEMANTIC_VARIANT")
    if raw_sem_var is not None:
        norm_var = raw_sem_var.lower()
        if norm_var not in SEMANTIC_VARIANTS:
            errors.append(
                f"Environment variable 'EIDOS_SEMANTIC_VARIANT' has invalid value '{raw_sem_var}' "
                f"(expected one of: {', '.join(SEMANTIC_VARIANTS)})."
            )
        else:
            merged["context"]["semantic"]["variant"] = norm_var
            sources["context.semantic.variant"] = "env"

    raw_mirror = _raw("EIDOS_SEMANTIC_MIRROR_URL")
    if raw_mirror is not None:
        url_err = _validate_mirror_url(raw_mirror, field_label="EIDOS_SEMANTIC_MIRROR_URL")
        if url_err is not None:
            errors.append(url_err)
        else:
            merged["context"]["semantic"]["model_mirror_url"] = raw_mirror
            sources["context.semantic.model_mirror_url"] = "env"

    raw_max_inline = _raw("EIDOS_SEMANTIC_MAX_INLINE_REFRESH")
    if raw_max_inline is not None:
        if not (raw_max_inline.isascii() and raw_max_inline.isdigit()):
            errors.append(
                f"Environment variable 'EIDOS_SEMANTIC_MAX_INLINE_REFRESH' has invalid value '{raw_max_inline}' "
                "(expected a non-negative integer >= 0)."
            )
        else:
            merged["context"]["semantic"]["max_inline_refresh"] = int(raw_max_inline)
            sources["context.semantic.max_inline_refresh"] = "env"

    raw_cc_en = _raw("EIDOS_COCHANGE_ENABLED")
    if raw_cc_en is not None:
        parsed_b, b_err = _parse_env_bool("EIDOS_COCHANGE_ENABLED", raw_cc_en)
        if b_err is not None:
            errors.append(b_err)
        else:
            merged["context"]["cochange"]["enabled"] = parsed_b
            sources["context.cochange.enabled"] = "env"

    no_update_val: bool | None = None
    no_update_invalid = False
    raw_no_upd = _raw("EIDOS_NO_UPDATE_CHECK")
    if raw_no_upd is not None:
        parsed_b, b_err = _parse_env_bool("EIDOS_NO_UPDATE_CHECK", raw_no_upd)
        if b_err is not None:
            errors.append(b_err)
            no_update_invalid = True
            merged["doctor"]["updates_check"] = False
            sources["doctor.updates_check"] = "env"
        else:
            no_update_val = parsed_b
            if parsed_b:
                merged["doctor"]["updates_check"] = False
                sources["doctor.updates_check"] = "env"

    raw_force_upd = _raw("EIDOS_FORCE_UPDATE_CHECK")
    if raw_force_upd is not None:
        parsed_b, b_err = _parse_env_bool("EIDOS_FORCE_UPDATE_CHECK", raw_force_upd)
        if b_err is not None:
            errors.append(b_err)
        elif parsed_b and not no_update_val and not no_update_invalid:
            merged["doctor"]["updates_check"] = True
            sources["doctor.updates_check"] = "env"

    return errors


def _build_config_from_dict(merged: dict[str, Any]) -> EidosConfig:
    """Materialize an immutable EidosConfig dataclass tree from a validated merged mapping."""
    ws = merged["workspace"]
    ws_tests = ws["tests"]
    dr = merged["drift"]
    dr_checks = dr["checks"]
    ctx = merged["context"]
    ctx_budgets = ctx["budgets"]
    ctx_sem = ctx["semantic"]
    ctx_cc = ctx["cochange"]
    mem = merged["memory"]
    mem_caps = mem["tier_caps"]
    lc_arch = merged["lifecycle"]["archive"]
    doc_cfg = merged["doctor"]
    pt_serve = merged["portal"]["serve"]
    pt_build = merged["portal"]["build"]

    def _pair(raw_pair: list[int] | tuple[int, int]) -> tuple[int, int]:
        return (int(raw_pair[0]), int(raw_pair[1]))

    return EidosConfig(
        version=int(merged["version"]),
        workspace=WorkspaceConfig(
            exclude=tuple(str(x).strip() for x in ws["exclude"]),
            tests=WorkspaceTestsConfig(
                include=tuple(str(x).strip() for x in ws_tests["include"]),
                exclude=tuple(str(x).strip() for x in ws_tests["exclude"]),
            ),
            subprojects_exclude=tuple(str(x).strip() for x in ws["subprojects_exclude"]),
        ),
        drift=DriftConfig(
            base_ref=str(dr["base_ref"]).strip() if isinstance(dr["base_ref"], str) else None,
            strict=bool(dr["strict"]),
            warn_only=bool(dr["warn_only"]),
            fail_on_warnings=bool(dr["fail_on_warnings"]),
            ignore_paths=tuple(str(x).strip() for x in dr["ignore_paths"]),
            checks=DriftChecksConfig(
                mermaid=str(dr_checks["mermaid"]),
                import_boundaries=str(dr_checks["import_boundaries"]),
                public_surface=str(dr_checks["public_surface"]),
                contract_parity=str(dr_checks["contract_parity"]),
                deprecated_references=str(dr_checks["deprecated_references"]),
            ),
        ),
        context=ContextConfig(
            default_tier=str(ctx["default_tier"]),
            budgets=ContextBudgetsConfig(
                anchor=int(ctx_budgets["anchor"]),
                guardrails=int(ctx_budgets["guardrails"]),
                deep=int(ctx_budgets["deep"]),
            ),
            repo_map_max_tokens=int(ctx["repo_map_max_tokens"]),
            semantic=SemanticConfig(
                enabled=bool(ctx_sem["enabled"]),
                variant=str(ctx_sem["variant"]),
                model_mirror_url=(
                    str(ctx_sem["model_mirror_url"]).strip() if isinstance(ctx_sem["model_mirror_url"], str) else None
                ),
                max_inline_refresh=int(ctx_sem["max_inline_refresh"]),
            ),
            cochange=CochangeConfig(
                enabled=bool(ctx_cc["enabled"]),
                window_commits=int(ctx_cc["window_commits"]),
                max_files_per_commit=int(ctx_cc["max_files_per_commit"]),
                half_life_days=int(ctx_cc["half_life_days"]),
            ),
        ),
        memory=MemoryConfig(
            commit_drift_threshold=int(mem["commit_drift_threshold"]),
            tier_caps=MemoryTierCapsConfig(
                anchor=_pair(mem_caps["anchor"]),
                guardrails=_pair(mem_caps["guardrails"]),
                deep=_pair(mem_caps["deep"]),
            ),
            default_expiry_days=int(mem["default_expiry_days"]) if mem["default_expiry_days"] is not None else None,
        ),
        lifecycle=LifecycleConfig(
            archive=LifecycleArchiveConfig(
                keep_recent=int(lc_arch["keep_recent"]),
                include_explorations=bool(lc_arch["include_explorations"]),
            ),
        ),
        doctor=DoctorConfig(
            updates_check=bool(doc_cfg["updates_check"]),
        ),
        portal=PortalConfig(
            serve=PortalServeConfig(
                host=str(pt_serve["host"]).strip(),
                port=int(pt_serve["port"]),
                open_browser=bool(pt_serve["open_browser"]),
            ),
            build=PortalBuildConfig(
                out_dir=_normalize_portal_out_dir(str(pt_build["out_dir"])) or "site",
                single_file=bool(pt_build["single_file"]),
            ),
        ),
    )


def parse_config_yaml_text(
    raw_text: str,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[EidosConfig, list[str], dict[str, str]]:
    """Parse, validate, and resolve eidos.yaml text + EIDOS_* env overrides without raising."""
    eff_env = os.environ if env is None else env
    merged = DEFAULT_CONFIG.to_dict()
    sources: dict[str, str] = dict.fromkeys(_ALL_LEAF_KEYS, "default")
    errors: list[str] = []

    try:
        parsed = safe_load_yaml(raw_text)
    except YamlError as exc:
        errors.append(f"Invalid YAML syntax: {exc}")
        parsed = None

    if not errors:
        file_errs = validate_config_data(parsed, repo_root=repo_root)
        if file_errs:
            errors.extend(file_errs)
        elif isinstance(parsed, dict):
            _deep_merge_into(merged, parsed, sources)

    env_errs = _apply_env_overrides(merged, sources, eff_env)
    errors.extend(env_errs)
    return _build_config_from_dict(merged), errors, sources


def _resolve_repo_config_internal(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[EidosConfig, Path | None, dict[str, str], list[str]]:
    """Core non-raising config resolver returning (config, config_path, sources, errors)."""
    eff_env = os.environ if env is None else env
    candidate, inferred_root = _resolve_config_candidate_and_root(eidos_dir=eidos_dir, repo_root=repo_root)
    check_root = Path(repo_root) if repo_root is not None else inferred_root
    sym_parent = _find_symlink_parent_for_config(candidate, repo_root=check_root)
    config_path: Path | None = None
    non_regular_entry = False
    cand_is_symlink = False
    cand_is_file = False
    cand_exists = False
    with contextlib.suppress(OSError):
        cand_is_symlink = candidate.is_symlink()
    with contextlib.suppress(OSError):
        cand_is_file = candidate.is_file()
    with contextlib.suppress(OSError):
        cand_exists = candidate.exists()

    norm_cand_present = False
    if sym_parent is not None:
        norm_cand = Path(os.path.normpath(str(candidate)))
        norm_cand_present = _has_symlink_loop_local(norm_cand)
        if not norm_cand_present:
            with contextlib.suppress(OSError):
                norm_cand_present = norm_cand.exists() or norm_cand.is_symlink()

    if cand_is_symlink or (
        sym_parent is not None
        and (cand_is_file or cand_exists or norm_cand_present or _has_symlink_loop_local(candidate))
    ):
        config_path = candidate
    elif cand_is_file:
        resolved_cand = _safe_resolve_path(candidate)
        if resolved_cand is None or not resolved_cand.is_relative_to(inferred_root):
            config_path = candidate
        else:
            config_path = resolved_cand
    elif cand_exists:
        config_path = _safe_resolve_path(candidate) or candidate
        non_regular_entry = True
    elif _has_symlink_loop_local(candidate):
        config_path = candidate

    # Zero-config fast path: no file and no relevant EIDOS_* env vars set
    if config_path is None and not any(eff_env.get(k, "").strip() for k in _ENV_VAR_NAMES):
        return DEFAULT_CONFIG, None, dict.fromkeys(_ALL_LEAF_KEYS, "default"), []

    merged = DEFAULT_CONFIG.to_dict()
    sources: dict[str, str] = dict.fromkeys(_ALL_LEAF_KEYS, "default")
    errors: list[str] = []

    if config_path is not None:
        parsed, file_errs = _read_and_validate_config_file(
            config_path,
            repo_root=check_root,
            non_regular_entry=non_regular_entry,
        )
        if file_errs:
            errors.extend(file_errs)
        elif isinstance(parsed, dict):
            _deep_merge_into(merged, parsed, sources)

    env_errs = _apply_env_overrides(merged, sources, eff_env)
    errors.extend(env_errs)
    return _build_config_from_dict(merged), config_path, sources, errors


def load_repo_config_with_errors(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[EidosConfig, list[str]]:
    """Load optional <eidos_dir>/eidos.yaml + EIDOS_* env vars without raising, returning (config, errors)."""
    cfg, _path, _sources, errors = _resolve_repo_config_internal(
        eidos_dir=eidos_dir,
        repo_root=repo_root,
        env=env,
    )
    return cfg, errors


def load_repo_config_with_sources(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[EidosConfig, Path | None, dict[str, str]]:
    """Load optional <eidos_dir>/eidos.yaml + EIDOS_* env vars with per-key provenance, raising on errors."""
    cfg, config_path, sources, errors = _resolve_repo_config_internal(
        eidos_dir=eidos_dir,
        repo_root=repo_root,
        env=env,
    )
    if errors:
        raise ConfigValidationError(errors, config_path=config_path)
    return cfg, config_path, sources


def load_repo_config(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> EidosConfig:
    """Load and validate optional <eidos_dir>/eidos.yaml + EIDOS_* env overrides, failing closed on errors."""
    cfg, _config_path, _sources = load_repo_config_with_sources(
        eidos_dir=eidos_dir,
        repo_root=repo_root,
        env=env,
    )
    return cfg


def init_config_file(eidos_dir: Path, *, force: bool = False) -> Path:
    """Scaffold a commented, schema-validated starter <eidos_dir>/eidos.yaml file."""
    import tempfile

    raw_dir = Path(eidos_dir)
    if _is_symlink_or_junction(raw_dir):
        raise FileExistsError(
            f"Specifications directory '{raw_dir}' is a symbolic link; refusing to write configuration through symlink."
        )
    sym_parent = _find_symlink_parent_for_config(raw_dir / CONFIG_FILENAME)
    if sym_parent is not None:
        raise FileExistsError(
            f"Parent directory '{sym_parent}' of '{raw_dir}' is a symbolic link; "
            "refusing to write configuration through symlink."
        )

    target_dir = _safe_resolve_path(raw_dir)
    if target_dir is None:
        raise FileExistsError(
            f"Specifications directory '{raw_dir}' traverses a symbolic link loop; "
            "refusing to write configuration through symlink."
        )
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Specifications directory '{target_dir}' does not exist. Run 'eidos init' first.")
    target_file = target_dir / CONFIG_FILENAME
    if target_file.is_dir() and not _is_symlink_or_junction(target_file):
        raise IsADirectoryError(
            f"Configuration path '{target_file}' is a directory; remove it before running 'eidos config init'."
        )
    if not force and _is_symlink_or_junction(target_file):
        raise FileExistsError(f"Configuration file already exists at '{target_file}'. Pass --force to overwrite.")
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    if not force:
        try:
            fd = os.open(str(target_file), open_flags, 0o666)
        except FileExistsError as exc:
            raise FileExistsError(
                f"Configuration file already exists at '{target_file}'. Pass --force to overwrite."
            ) from exc
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EEXIST):
                raise FileExistsError(
                    f"Configuration file already exists at '{target_file}'. Pass --force to overwrite."
                ) from exc
            raise
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(STARTER_CONFIG_YAML)
    else:
        existing_mode = (
            (target_file.stat().st_mode & 0o7777)
            if (not _is_symlink_or_junction(target_file) and target_file.is_file())
            else None
        )
        create_mode = 0o600 if existing_mode is not None else 0o666
        with tempfile.TemporaryDirectory(dir=target_dir, prefix=".eidos-config-tmp-") as tmp_dir:
            tmp_path = Path(tmp_dir) / CONFIG_FILENAME
            fd = os.open(str(tmp_path), open_flags, create_mode)
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_f:
                tmp_f.write(STARTER_CONFIG_YAML)
            if sys.platform == "win32":
                try:
                    os.replace(tmp_path, target_file)
                except PermissionError:
                    if _is_symlink_or_junction(target_file):
                        raise
                    with contextlib.suppress(OSError):
                        st_t = os.lstat(target_file)
                        if not stat.S_ISLNK(st_t.st_mode) and not _is_junction_path(target_file):
                            os.chmod(target_file, stat.S_IMODE(st_t.st_mode) | stat.S_IWUSR)
                    os.replace(tmp_path, target_file)
                if existing_mode is not None:
                    with contextlib.suppress(OSError):
                        os.chmod(target_file, existing_mode)
            else:
                if existing_mode is not None:
                    os.chmod(tmp_path, existing_mode)
                os.replace(tmp_path, target_file)
    errs = validate_config_file(target_file, repo_root=target_dir.parent)
    if errs:  # pragma: no cover - defensive self-check on bundled starter template
        raise ConfigValidationError(errs, config_path=target_file)
    return target_file


_resolve_schema_node = resolve_local_schema_ref


def _summarize_schema_type(node: dict[str, Any], defs: dict[str, Any]) -> str:
    resolved = _resolve_schema_node(node, defs)
    if "const" in resolved:
        return f"integer = {resolved['const']}"
    if "enum" in resolved:
        return f"enum({' | '.join(str(v) for v in resolved['enum'])})"
    if "anyOf" in resolved:
        parts = [_summarize_schema_type(branch, defs) for branch in resolved["anyOf"] if isinstance(branch, dict)]
        return " | ".join(parts)
    typ = resolved.get("type")
    if isinstance(typ, list):
        return " | ".join(str(t) for t in typ)
    if typ == "array":
        if "prefixItems" in resolved:
            return "[integer >= 0, integer >= 0]"
        items = resolved.get("items")
        if isinstance(items, dict):
            return f"array<{_summarize_schema_type(items, defs)}>"
        return "array"
    if typ == "integer":
        if resolved.get("minimum") == 1 and "maximum" not in resolved:
            return "integer (>= 1)"
        if "minimum" in resolved and "maximum" in resolved:
            return f"integer ({resolved['minimum']}..{resolved['maximum']})"
        if "minimum" in resolved:
            return f"integer (>= {resolved['minimum']})"
    if typ == "number" and "exclusiveMinimum" in resolved:
        return f"number (> {resolved['exclusiveMinimum']})"
    return str(typ or "any")


def _flatten_schema_properties(
    props: dict[str, Any],
    defs: dict[str, Any],
    env_by_key: dict[str, list[str]],
    *,
    prefix: str = "",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key, raw_node in props.items():
        if not isinstance(raw_node, dict):
            continue
        node = _resolve_schema_node(raw_node, defs)
        dotted = f"{prefix}.{key}" if prefix else key
        sub_props = node.get("properties")
        if node.get("type") == "object" and isinstance(sub_props, dict):
            rows.extend(_flatten_schema_properties(sub_props, defs, env_by_key, prefix=dotted))
            continue
        row: dict[str, Any] = {
            "key": dotted,
            "type": _summarize_schema_type(node, defs),
            "default": node.get("default"),
            "description": str(node.get("description") or "").strip(),
        }
        if "enum" in node:
            row["enum"] = list(node["enum"])
        if dotted in env_by_key:
            row["env_vars"] = list(env_by_key[dotted])
        rows.append(row)
    return rows


def get_config_schema_info() -> dict[str, Any]:
    """Return offline schema metadata, section/key constraints, defaults, and EIDOS_* env var mappings."""
    schema = _load_config_schema()
    raw_defs = schema.get("$defs")
    defs = raw_defs if isinstance(raw_defs, dict) else {}
    raw_props = schema.get("properties")
    props = raw_props if isinstance(raw_props, dict) else {}

    env_by_key: dict[str, list[str]] = {}
    for item in CONFIG_ENV_VARS:
        env_by_key.setdefault(item["config_key"], []).append(item["env_var"])

    sections: list[dict[str, Any]] = []
    all_keys: list[dict[str, Any]] = []
    for sec_name, sec_node in props.items():
        if not isinstance(sec_node, dict):
            continue
        resolved = _resolve_schema_node(sec_node, defs)
        if resolved.get("type") == "object" and isinstance(resolved.get("properties"), dict):
            sec_keys = _flatten_schema_properties(resolved["properties"], defs, env_by_key, prefix=sec_name)
            sections.append(
                {
                    "name": sec_name,
                    "description": str(resolved.get("description") or "").strip(),
                    "keys": sec_keys,
                }
            )
            all_keys.extend(sec_keys)
        else:
            top_item = {
                "key": sec_name,
                "type": _summarize_schema_type(resolved, defs),
                "default": resolved.get("default"),
                "description": str(resolved.get("description") or "").strip(),
            }
            all_keys.append(top_item)

    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "filename": CONFIG_FILENAME,
        "canonical_path": f"eidos/{CONFIG_FILENAME}",
        "schema_path": "assets/schemas/config/eidos-config.v1.schema.yaml",
        "additional_properties": False,
        "precedence": ["CLI flags", "EIDOS_* env vars", "eidos/eidos.yaml", "built-in defaults"],
        "sections": sections,
        "keys": all_keys,
        "env_vars": [dict(item) for item in CONFIG_ENV_VARS],
        "starter_yaml": STARTER_CONFIG_YAML,
        "schema": schema,
    }
