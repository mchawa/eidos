"""Optional project-scoped repository configuration loader and validator (CMP-REPO-CONFIG)."""

from __future__ import annotations

import contextlib
import errno
import os
import stat
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import YamlError, safe_load_yaml
from eidos.core.workspace.config_models import (
    _ALL_LEAF_KEYS as _ALL_LEAF_KEYS,
)
from eidos.core.workspace.config_models import (
    _BOOL_FALSE as _BOOL_FALSE,
)
from eidos.core.workspace.config_models import (
    _BOOL_TRUE as _BOOL_TRUE,
)
from eidos.core.workspace.config_models import (
    _ENV_VAR_NAMES as _ENV_VAR_NAMES,
)
from eidos.core.workspace.config_models import (
    CHECK_SEVERITIES as CHECK_SEVERITIES,
)
from eidos.core.workspace.config_models import (
    CONFIG_ENV_VARS as CONFIG_ENV_VARS,
)
from eidos.core.workspace.config_models import (
    CONFIG_FILENAME as CONFIG_FILENAME,
)
from eidos.core.workspace.config_models import (
    CONFIG_SCHEMA_VERSION as CONFIG_SCHEMA_VERSION,
)
from eidos.core.workspace.config_models import (
    CONTEXT_TIERS as CONTEXT_TIERS,
)
from eidos.core.workspace.config_models import (
    DEFAULT_CONFIG as DEFAULT_CONFIG,
)
from eidos.core.workspace.config_models import (
    DEFAULT_INDEX_TOKEN_ENV as DEFAULT_INDEX_TOKEN_ENV,
)
from eidos.core.workspace.config_models import (
    INDEX_ENCODINGS as INDEX_ENCODINGS,
)
from eidos.core.workspace.config_models import (
    SEMANTIC_VARIANTS as SEMANTIC_VARIANTS,
)
from eidos.core.workspace.config_models import (
    STARTER_CONFIG_YAML as STARTER_CONFIG_YAML,
)
from eidos.core.workspace.config_models import (
    CochangeConfig as CochangeConfig,
)
from eidos.core.workspace.config_models import (
    ConfigValidationError as ConfigValidationError,
)
from eidos.core.workspace.config_models import (
    ContextBudgetsConfig as ContextBudgetsConfig,
)
from eidos.core.workspace.config_models import (
    ContextConfig as ContextConfig,
)
from eidos.core.workspace.config_models import (
    ContextIndexConfig as ContextIndexConfig,
)
from eidos.core.workspace.config_models import (
    DoctorConfig as DoctorConfig,
)
from eidos.core.workspace.config_models import (
    DriftChecksConfig as DriftChecksConfig,
)
from eidos.core.workspace.config_models import (
    DriftConfig as DriftConfig,
)
from eidos.core.workspace.config_models import (
    EidosConfig as EidosConfig,
)
from eidos.core.workspace.config_models import (
    LifecycleArchiveConfig as LifecycleArchiveConfig,
)
from eidos.core.workspace.config_models import (
    LifecycleConfig as LifecycleConfig,
)
from eidos.core.workspace.config_models import (
    MemoryConfig as MemoryConfig,
)
from eidos.core.workspace.config_models import (
    MemoryTierCapsConfig as MemoryTierCapsConfig,
)
from eidos.core.workspace.config_models import (
    PortalBuildConfig as PortalBuildConfig,
)
from eidos.core.workspace.config_models import (
    PortalConfig as PortalConfig,
)
from eidos.core.workspace.config_models import (
    PortalServeConfig as PortalServeConfig,
)
from eidos.core.workspace.config_models import (
    SemanticConfig as SemanticConfig,
)
from eidos.core.workspace.config_models import (
    WorkspaceConfig as WorkspaceConfig,
)
from eidos.core.workspace.config_models import (
    WorkspaceTestsConfig as WorkspaceTestsConfig,
)
from eidos.core.workspace.config_validation import (
    _brace_expansion_exceeds_limit as _brace_expansion_exceeds_limit,
)
from eidos.core.workspace.config_validation import (
    _check_config_symlink_and_containment as _check_config_symlink_and_containment,
)
from eidos.core.workspace.config_validation import (
    _find_nearest_git_root as _find_nearest_git_root,
)
from eidos.core.workspace.config_validation import (
    _find_non_finite_floats as _find_non_finite_floats,
)
from eidos.core.workspace.config_validation import (
    _find_symlink_parent_for_config as _find_symlink_parent_for_config,
)
from eidos.core.workspace.config_validation import (
    _flatten_schema_properties as _flatten_schema_properties,
)
from eidos.core.workspace.config_validation import (
    _get_config_validator as _get_config_validator,
)
from eidos.core.workspace.config_validation import (
    _has_symlink_loop_local as _has_symlink_loop_local,
)
from eidos.core.workspace.config_validation import (
    _is_junction_entry as _is_junction_entry,
)
from eidos.core.workspace.config_validation import (
    _is_junction_path as _is_junction_path,
)
from eidos.core.workspace.config_validation import (
    _is_symlink_or_junction as _is_symlink_or_junction,
)
from eidos.core.workspace.config_validation import (
    _is_symlink_or_junction_entry as _is_symlink_or_junction_entry,
)
from eidos.core.workspace.config_validation import (
    _load_config_schema as _load_config_schema,
)
from eidos.core.workspace.config_validation import (
    _normalize_portal_out_dir as _normalize_portal_out_dir,
)
from eidos.core.workspace.config_validation import (
    _read_and_validate_config_file as _read_and_validate_config_file,
)
from eidos.core.workspace.config_validation import (
    _resolve_config_candidate_and_root as _resolve_config_candidate_and_root,
)
from eidos.core.workspace.config_validation import (
    _resolve_schema_node as _resolve_schema_node,
)
from eidos.core.workspace.config_validation import (
    _safe_has_git_marker as _safe_has_git_marker,
)
from eidos.core.workspace.config_validation import (
    _safe_resolve_path as _safe_resolve_path,
)
from eidos.core.workspace.config_validation import (
    _summarize_schema_type as _summarize_schema_type,
)
from eidos.core.workspace.config_validation import (
    _validate_drift_base_ref as _validate_drift_base_ref,
)
from eidos.core.workspace.config_validation import (
    _validate_env_var_name as _validate_env_var_name,
)
from eidos.core.workspace.config_validation import (
    _validate_mirror_url as _validate_mirror_url,
)
from eidos.core.workspace.config_validation import (
    _validate_portal_out_dir as _validate_portal_out_dir,
)
from eidos.core.workspace.config_validation import (
    _validate_yaml_drift_base_ref as _validate_yaml_drift_base_ref,
)
from eidos.core.workspace.config_validation import (
    expand_brace_globs as expand_brace_globs,
)
from eidos.core.workspace.config_validation import (
    find_config_file as find_config_file,
)
from eidos.core.workspace.config_validation import (
    get_config_schema_info as get_config_schema_info,
)
from eidos.core.workspace.config_validation import (
    has_brace_glob as has_brace_glob,
)
from eidos.core.workspace.config_validation import (
    parse_first_brace_group as parse_first_brace_group,
)
from eidos.core.workspace.config_validation import (
    validate_config_data as validate_config_data,
)
from eidos.core.workspace.config_validation import (
    validate_config_file as validate_config_file,
)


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

    def _raw_url(name: str) -> str | None:
        val = env.get(name)
        if val is None or not val.strip(" \t"):
            return None
        return val

    raw_base_ref = _raw("EIDOS_DRIFT_BASE_REF")
    if raw_base_ref is not None:
        ref_err = _validate_drift_base_ref(raw_base_ref, field_label="Environment variable 'EIDOS_DRIFT_BASE_REF'")
        if ref_err is not None:
            errors.append(ref_err)
        else:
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

    max_safe_int = 9_007_199_254_740_991
    raw_idx_url = _raw_url("EIDOS_INDEX_REMOTE_URL")
    if raw_idx_url is not None:
        url_err = _validate_mirror_url(raw_idx_url, field_label="EIDOS_INDEX_REMOTE_URL")
        if url_err is not None:
            errors.append(url_err)
        else:
            merged["context"]["index"]["remote_url"] = raw_idx_url.strip()
            sources["context.index.remote_url"] = "env"

    raw_repo_id = _raw("EIDOS_INDEX_REMOTE_REPO_ID")
    if raw_repo_id is not None:
        display_repo_id = raw_repo_id if len(raw_repo_id) <= 64 else f"{raw_repo_id[:32]}...({len(raw_repo_id)} chars)"
        if not (raw_repo_id.isascii() and raw_repo_id.isdigit()):
            errors.append(
                f"Environment variable 'EIDOS_INDEX_REMOTE_REPO_ID' has invalid value '{display_repo_id}' "
                f"(expected a positive integer between 1 and {max_safe_int})."
            )
        else:
            stripped_repo_id = raw_repo_id.lstrip("0") or "0"
            parsed_repo_id = int(stripped_repo_id) if len(stripped_repo_id) <= 16 else None
            if parsed_repo_id is None or parsed_repo_id < 1 or parsed_repo_id > max_safe_int:
                errors.append(
                    f"Environment variable 'EIDOS_INDEX_REMOTE_REPO_ID' has out-of-range value '{display_repo_id}' "
                    f"(expected a positive integer between 1 and {max_safe_int})."
                )
            else:
                merged["context"]["index"]["repo_id"] = parsed_repo_id
                sources["context.index.repo_id"] = "env"

    raw_auto_seed = _raw("EIDOS_INDEX_AUTO_SEED")
    if raw_auto_seed is not None:
        parsed_b, b_err = _parse_env_bool("EIDOS_INDEX_AUTO_SEED", raw_auto_seed)
        if b_err is not None:
            errors.append(b_err)
        else:
            merged["context"]["index"]["auto_seed"] = parsed_b
            sources["context.index.auto_seed"] = "env"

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

    raw_mirror = _raw_url("EIDOS_SEMANTIC_MIRROR_URL")
    if raw_mirror is not None:
        url_err = _validate_mirror_url(raw_mirror, field_label="EIDOS_SEMANTIC_MIRROR_URL")
        if url_err is not None:
            errors.append(url_err)
        else:
            merged["context"]["semantic"]["model_mirror_url"] = raw_mirror.strip()
            sources["context.semantic.model_mirror_url"] = "env"

    max_inline_cap = max_safe_int
    raw_max_inline = _raw("EIDOS_SEMANTIC_MAX_INLINE_REFRESH")
    if raw_max_inline is not None:
        display_val = (
            raw_max_inline if len(raw_max_inline) <= 64 else f"{raw_max_inline[:32]}...({len(raw_max_inline)} chars)"
        )
        if not (raw_max_inline.isascii() and raw_max_inline.isdigit()):
            errors.append(
                f"Environment variable 'EIDOS_SEMANTIC_MAX_INLINE_REFRESH' has invalid value '{display_val}' "
                f"(expected an integer between 0 and {max_inline_cap})."
            )
        else:
            stripped_inline = raw_max_inline.lstrip("0") or "0"
            parsed_inline = int(stripped_inline) if len(stripped_inline) <= 16 else None
            if parsed_inline is None or parsed_inline > max_inline_cap:
                errors.append(
                    f"Environment variable 'EIDOS_SEMANTIC_MAX_INLINE_REFRESH' has out-of-range value '{display_val}' "
                    f"(expected an integer between 0 and {max_inline_cap})."
                )
            else:
                merged["context"]["semantic"]["max_inline_refresh"] = parsed_inline
                sources["context.semantic.max_inline_refresh"] = "env"

    raw_rem_embed_url = _raw_url("EIDOS_SEMANTIC_REMOTE_EMBED_URL")
    if raw_rem_embed_url is not None:
        url_err = _validate_mirror_url(raw_rem_embed_url, field_label="EIDOS_SEMANTIC_REMOTE_EMBED_URL")
        if url_err is not None:
            errors.append(url_err)
        else:
            merged["context"]["semantic"]["remote_embed_url"] = raw_rem_embed_url.strip()
            sources["context.semantic.remote_embed_url"] = "env"

    raw_rem_embed_docs = _raw("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS")
    if raw_rem_embed_docs is not None:
        parsed_b, b_err = _parse_env_bool("EIDOS_SEMANTIC_REMOTE_EMBED_DOCS", raw_rem_embed_docs)
        if b_err is not None:
            errors.append(b_err)
        else:
            merged["context"]["semantic"]["remote_embed_docs"] = parsed_b
            sources["context.semantic.remote_embed_docs"] = "env"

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
    ctx_idx = ctx["index"]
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
            structural_globs=tuple(str(x).strip() for x in dr["structural_globs"]),
            checks=DriftChecksConfig(
                mermaid=str(dr_checks["mermaid"]),
                markdown_dialect=str(dr_checks["markdown_dialect"]),
                import_boundaries=str(dr_checks["import_boundaries"]),
                public_surface=str(dr_checks["public_surface"]),
                contract_parity=str(dr_checks["contract_parity"]),
                deprecated_references=str(dr_checks["deprecated_references"]),
                spec_coverage=str(dr_checks["spec_coverage"]),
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
                remote_embed_url=(
                    str(ctx_sem["remote_embed_url"]).strip() if isinstance(ctx_sem["remote_embed_url"], str) else None
                ),
                remote_embed_docs=bool(ctx_sem["remote_embed_docs"]),
            ),
            cochange=CochangeConfig(
                enabled=bool(ctx_cc["enabled"]),
                window_commits=int(ctx_cc["window_commits"]),
                max_files_per_commit=int(ctx_cc["max_files_per_commit"]),
                half_life_days=int(ctx_cc["half_life_days"]),
            ),
            index=ContextIndexConfig(
                remote_url=(str(ctx_idx["remote_url"]).strip() if isinstance(ctx_idx["remote_url"], str) else None),
                repo_id=int(ctx_idx["repo_id"]) if ctx_idx["repo_id"] is not None else None,
                token_env=str(ctx_idx["token_env"]).strip(),
                encoding=str(ctx_idx["encoding"]),
                auto_seed=bool(ctx_idx["auto_seed"]),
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
    if config_path is None and not any(eff_env.get(k, "").strip(" \t") for k in _ENV_VAR_NAMES):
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

    raw_dir = Path(eidos_dir)
    uncollapsed_dir = raw_dir if raw_dir.is_absolute() else (Path.cwd() / raw_dir)
    norm_dir = Path(os.path.normpath(str(uncollapsed_dir)))
    if (
        _is_symlink_or_junction(raw_dir)
        or _is_symlink_or_junction(uncollapsed_dir)
        or _is_symlink_or_junction(norm_dir)
    ):
        raise FileExistsError(
            f"Specifications directory '{raw_dir}' is a symbolic link; refusing to write configuration through symlink."
        )
    effective_repo_root = _find_nearest_git_root(norm_dir)
    sym_parent = _find_symlink_parent_for_config(raw_dir / CONFIG_FILENAME, repo_root=effective_repo_root)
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
    if effective_repo_root is not None:
        root_res = _safe_resolve_path(effective_repo_root)
        if root_res is not None and target_dir != root_res and not target_dir.is_relative_to(root_res):
            raise FileExistsError(
                f"Specifications directory '{raw_dir}' resolves outside repository root '{root_res}'; "
                "refusing to write configuration outside repository."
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
